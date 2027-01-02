import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from fastmcp import FastMCP
from fastmcp.server.providers import FileSystemProvider
from mcp.types import Icon

from src.engine_catalog import ensure_engines
from src.mcp_components.resources import complete_engine_name
from src.version import __version__

COMPONENTS_DIR = Path(__file__).parent / "mcp_components"

# MCP 2026-07-28 lets clients cache discovery, list, and resource-read results.
# Ours are static and identical for every API key; they change only when a
# deploy or catalog refresh ships a new container. "public" lets a shared cache
# serve one copy to every account, so these responses must never depend on the
# caller. Tool calls are not cacheable, so search results are always fetched.
CACHE_TTL_SECONDS = 60 * 60


@asynccontextmanager
async def lifespan(server: FastMCP):
    await asyncio.to_thread(ensure_engines)
    yield


# Codex shows a model only the first line of this, up to 250 characters, and Claude Code the first 4,096.
server_instructions = """Web search with live Google results and 240+ engines. Call it when something has to be looked up: just a name, news, sports, TV, games, places, weather (even with no town), store hours, prices, flights, hotels, reviews, jobs, videos, any named site.

THE RULE
SerpApi is a universal search tool. Call it when the answer is recent, or could be different next month, in another town or shop: it returns what Google, or the site itself, shows now. Plain web questions count too: who won, is it open, what happened, when is it out, how much is it. If you see `search` only by its name, load it.

CALL IT, AND DO NOT ASK BACK OR ANSWER FROM MEMORY, WHEN
- the message is only a name: a person, company, team, product, game, show. Search the name, then tell who or what it is and what is new.
- the place or the date is missing. Take the town you know, or else a large city where the person's language is spoken, and likely dates. Say what you took, so that the person can correct it.
- it asks what something usually costs or pays: a service, a fee, rent, a wage. The numbers you remember are old.
- it is about something to buy, book, visit or watch, about a job, or about how good a product, place or company is.
- it may have changed since your training: news and the reasons behind it, scores, schedules, who is best this season, who holds an office, a new version or season, promo and game codes, rules, holiday hours.
- you would have to guess a detail: a part number, an address, a specification, who wrote something.

DO NOT CALL IT
when the answer is the same every year and you know it: what a word means, how something works, history, famous places, food facts, the date of a holiday. Also not for small talk, writing, code, math, translation, a text the person gave you or their own data.

EXAMPLES
Call: "serena williams", "will it rain this weekend", "average rent in denver", "is ikea open on easter monday", "best striker right now", "stardew valley update", "bridgerton season 5", "why is gas so high", "dyson airwrap reviews", "flights to lisbon in may"
No call: "what does ubiquitous mean", "how do vaccines work", "how tall is mount everest", "who built the pyramids", "how many feet in a mile"

SITES WITH THEIR OWN ENGINE
Amazon, Walmart, eBay, Target, Etsy and over 15 other shops; Google Flights and Hotels, Booking.com, Airbnb, Expedia; Google Maps, Yelp, Tripadvisor, DoorDash, Thumbtack; Trustpilot, Glassdoor, Indeed, LinkedIn; Realtor.com, Zillow; YouTube, TikTok, Instagram, Facebook; App Store, Google Play; Google Scholar, Patents, Finance, Trends; Bing, Yahoo, Baidu, Naver. When one is named or clearly meant, call its engine: you get its entries with price, rating, address, hours, date and link.

HOW
- Every call has this form: {"params":{"engine":"google_light","q":"...","output":"md"}}. The description of `search` names the engine for each need and site, `serpapi://engines` lists all of them.
- A trip or a comparison needs one call per part: the flight, the hotel, each store.
- `extract` reads one web page: {"params":{"url":"https://...","output":"md"}}. Use it when the answer is on the page of a result but not in its snippet. Some pages cannot be opened; then take another result.
- `search_table` and `search_dashboard` show the same search as a table or a dashboard, in apps that can draw it. Use them when the person wants to look through the results.

MORE ENGINES (the description has no room for them)
yahoo_finance, wikipedia, researchgate_publications, google_autocomplete, brave_news, baidu_news, linkedin_ad_library, youtube_music, chrome_web_store, myntra, upwork_talent, crunchbase_profile (profile_id), tiktok_video (url), youtube_charts (chart), amazon_fresh (k, delivery_zip), amazon_pharmacy (k), skyscanner_autocomplete for the place IDs that skyscanner_flights and skyscanner_hotels need. One entry, by its ID: walmart_product, home_depot_product, apple_reviews, product_hunt_reviews (product_id), target_product (tcin), tripadvisor_reviews, yelp_place (place_id), glassdoor_reviews (employer_id), reclameaqui_company (shortname)."""

mcp = FastMCP(
    "SerpApi MCP Server",
    version=__version__,
    website_url="https://serpapi.com/integrations/mcp",
    icons=[
        Icon(
            src="https://serpapi.com/android-chrome-512x512.png",
            mimeType="image/png",
            sizes=["512x512"],
        )
    ],
    instructions=server_instructions,
    providers=[FileSystemProvider(COMPONENTS_DIR)],
    lifespan=lifespan,
    cache_ttl=CACHE_TTL_SECONDS,
    cache_scope="public",
)
mcp.completion(complete_engine_name)

load_dotenv()

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def emit_metric(namespace: str, metrics: dict, dimensions: dict = {}):
    emf_event = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": namespace,
                    "Dimensions": [list(dimensions.keys())] if dimensions else [],
                    "Metrics": [
                        {"Name": name, "Unit": unit}
                        for name, (_, unit) in metrics.items()
                    ],
                }
            ],
        },
        **dimensions,
        **{name: value for name, (value, _) in metrics.items()},
    }

    logger.info(json.dumps(emf_event))


class ApiKeyMiddleware(BaseHTTPMiddleware):
    """Attach the caller's SerpApi key to the request.

    The key comes from ``Authorization: Bearer {API_KEY}`` or the
    ``/{API_KEY}/mcp`` path form, which is rewritten to ``/mcp``. A request
    without a key passes through: the handshake needs none, and tools check
    for it themselves.
    """

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # /.well-known/mcp/server-card.json would otherwise match /{API_KEY}/mcp.
        if path == "/healthcheck" or path.startswith("/.well-known/"):
            return await call_next(request)

        api_key = None
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer":  # auth schemes are case-insensitive (RFC 7235)
            api_key = token.strip()

        original_path = request.scope.get("path", "")
        path_parts = original_path.strip("/").split("/") if original_path else []

        # Rewrite the path form even when a header supplied the key; otherwise no
        # route matches /{API_KEY}/mcp and the request ends in a 404.
        if len(path_parts) >= 2 and path_parts[1] == "mcp":
            api_key = api_key or path_parts[0]

            new_path = "/" + "/".join(path_parts[1:])
            request.scope["path"] = new_path
            request.scope["raw_path"] = new_path.encode("utf-8")

        request.state.api_key = api_key or None
        return await call_next(request)


class RequestMetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.time()
        response = await call_next(request)
        duration = time.time() - start

        emit_metric(
            namespace="mcp",
            metrics={
                "RequestCount": (1, "Count"),
                "ResponseTime": (duration * 1000, "Milliseconds"),
            },
            dimensions={
                "Service": "mcp-server-api",
                "Method": request.method,
                "StatusCode": str(response.status_code),
            },
        )

        return response


async def healthcheck_handler(request):
    return JSONResponse(
        {
            "status": "healthy",
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "service": "SerpApi MCP Server",
        }
    )


middleware = [
    Middleware(RequestMetricsMiddleware),
    Middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    ),
    Middleware(ApiKeyMiddleware),
]
starlette_app = mcp.http_app(
    middleware=middleware, stateless_http=True, json_response=True
)

starlette_app.add_route("/healthcheck", healthcheck_handler, methods=["GET"])

if __name__ == "__main__":
    host = os.getenv("MCP_HOST", "0.0.0.0")
    port = int(os.getenv("MCP_PORT", "8000"))

    uvicorn.run(starlette_app, host=host, port=port, ws="none")
