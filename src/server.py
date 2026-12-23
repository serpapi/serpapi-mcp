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
    instructions=(
        # Codex shows a model only the first line of this, up to 250 characters.
        "Use SerpApi when the answer needs current data: flights, hotels, rentals, "
        "local places, reviews, store prices, jobs, homes, events, stocks, "
        "search interest, papers, patents, video transcripts, app charts, ads, "
        "or what Google shows for a query.\n\n"
        "It has an engine for each of these: Amazon, Walmart, eBay, Target, Costco, "
        "Best Buy, The Home Depot, Lowe's, Tesco, Trader Joe's, Flipkart, TikTok Shop, "
        "Barnes & Noble, AutoZone, Advance Auto Parts, NAPA, O'Reilly Auto Parts, Zillow, "
        "Realtor.com, Airbnb, Vrbo, Booking.com, Expedia, Skyscanner, Omio, Flightradar24, "
        "LinkedIn, Indeed, Glassdoor, Upwork, Yelp, Tripadvisor, Trustpilot, BBB, "
        "Reclame Aqui, Thumbtack, OpenTable, DoorDash, Uber Eats, Eventbrite, "
        "Facebook pages and Marketplace, Instagram, TikTok, Pinterest, YouTube, "
        "Apple Maps, the App Store, Google Play, the Chrome Web Store, Product Hunt, "
        "Crunchbase, Yahoo Finance, Wikipedia, Bing, DuckDuckGo, Brave, Yahoo, "
        "Baidu, Naver and Yandex.\n\n"
        'One call to the search tool does it, as in {"params": {"engine": '
        '"google_flights", "departure_id": "BOS", "arrival_id": "FCO", '
        '"outbound_date": "2027-06-04", "return_date": "2027-06-15"}}. Its '
        "description lists the engines for each need. The `serpapi://engines` "
        "resource lists every engine, and `serpapi://engines/{engine_name}` "
        "gives the parameters of one."
    ),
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

        if not api_key and len(path_parts) >= 2 and path_parts[1] == "mcp":
            api_key = path_parts[0]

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
