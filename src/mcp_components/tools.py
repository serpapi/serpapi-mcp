import json
import os
from typing import Any
import asyncio

import serpapi
from fastmcp import Context
from fastmcp.server.dependencies import get_http_request
from fastmcp.tools import ToolResult, tool
from mcp.types import InputRequiredResult, ToolAnnotations
from serpapi.models import SerpResults

from src.search_input import prepare_search_input


SEARCH_TIMEOUT_SECONDS = 100
EXTRACT_TIMEOUT_SECONDS = 130

_SERVER_ERROR = (
    "SerpApi encountered a server error. Contact support@serpapi.com for assistance."
)
# https://serpapi.com/api-status-and-error-codes
_SERPAPI_HTTP_FALLBACKS = {
    400: "SerpApi could not process the request. Check for missing required parameters.",
    401: "No valid SerpApi API key was provided.",
    403: "This account does not have permission to make the request. It may have been deleted.",
    404: "The requested resource does not exist.",
    410: "The search expired and was deleted from the archive.",
    429: "The hourly throughput limit was exceeded or the account has run out of searches.",
    500: _SERVER_ERROR,
    503: _SERVER_ERROR,
}


def extract_error_response(exception) -> str:
    """
    Helper function to extract meaningful error information from nested exceptions.

    Traverses exception.args[0] chain until it finds a valid .response object,
    then attempts to extract JSON from response.json(). Falls back to str(e).

    Args:
        exception: The exception to process

    Returns:
        str: Formatted error message with response data if available
    """
    current = exception
    max_depth = 10
    depth = 0

    while depth < max_depth:
        if hasattr(current, "response") and current.response is not None:
            try:
                response_data = current.response.json()
                return json.dumps(response_data, indent=2)
            except (ValueError, AttributeError, TypeError):
                try:
                    return current.response.text
                except (AttributeError, TypeError):
                    pass

        if hasattr(current, "args") and current.args and len(current.args) > 0:
            current = current.args[0]
            depth += 1
        else:
            break

    # Fallback
    return str(exception)


def map_search_error(exception: Exception) -> str:
    """Map a SerpApi/transport exception to a user-facing 'Error: ...' string.

    Shared by the text `search` tool and the App tools so all entry points
    surface identical messages for the same upstream failure.
    """
    if isinstance(exception, serpapi.exceptions.TimeoutError):
        return "Error: Could not reach SerpApi: the request timed out."
    if isinstance(exception, serpapi.exceptions.HTTPError):
        # str(exception) holds the request URL, query and API key included.
        status = exception.status_code
        if status == -1:
            return "Error: Could not reach SerpApi."
        detail = exception.error.strip() if isinstance(exception.error, str) else None
        message = detail or _SERPAPI_HTTP_FALLBACKS.get(status)
        prefix = f"Error: SerpApi HTTP {status}"
        return f"{prefix}: {message}" if message else f"{prefix}."
    return f"Error: {extract_error_response(exception)}"


def _text_result(content: str, *, is_error: bool = False) -> ToolResult:
    """Preserve the response wrapper produced by the original string-returning tool."""
    return ToolResult(
        content=content,
        structured_content={"result": content},
        is_error=is_error,
    )


# Claude Code shows a model only the first 4,096 characters of a description.
search_tool_description = """SerpApi is a universal search tool: live results from Google and 240+ engines. Call it when something has to be looked up, when the message is only a name, and for anything on a named site. Not for what never changes (meanings, history, calendar), writing, code or math.

FORM OF EVERY CALL
{"params":{"engine":"google_light","q":"minimum wage Ireland 2027","output":"md"}}
The search text goes in q, unless the list shows other parameters in brackets. Copy them exactly: a wrong one is silently ignored. Keep "output":"md"; JSON can be huge.

WHICH ENGINE: go to the line of the need. Take its first engine or, if a site or app is named, that site's own, not google_light with site:
- fact, name, sports, TV, game, weather, holiday hours, cost of a service, keyword ranking: google_light, bing, duckduckgo, yahoo (p), yandex (text), baidu, naver (query)
- news: google_news_light, bing_news
- product, price: google_shopping_light, amazon (k), walmart (query), ebay (_nkw), lowes (search_term), target, best_buy, home_depot, costco, etsy, tesco, trader_joes, barnes_and_noble, flipkart, mercado_libre, tiktok_shop, autozone, napa, oreilly_auto_parts, advance_auto_parts, facebook_marketplace (q, location)
- restaurant, store, doctor, sight, phone, hours: google_maps (town in q), yelp (find_desc, find_loc), tripadvisor, doordash (q, address), uber_eats (q, location), thumbtack (q, zip_code), apple_maps (query, location), baidu_maps, naver_maps (query)
- hotel, vacation rental: google_hotels, booking, airbnb, vrbo, expedia_hotels, all with q, check_in_date, check_out_date
- flight: google_flights, "departure_id":"CDG","arrival_id":"JFK","outbound_date":"2027-09-10","return_date":"2027-09-17"; one way: "type":2, no return_date; nonstop: "stops":1. Flights back: add departure_token. Cheapest day: google_flights_calendar. Where to go: google_travel_explore. Live position: flightradar24 (flight_number)
- route: google_maps_directions (start_addr, end_addr; train or bus: "travel_mode":3).
- company, can I trust it: trustpilot, bbb, reclameaqui, glassdoor_companies, product_hunt
- job: google_jobs, indeed_jobs (q, l), linkedin_jobs (q, location), glassdoor_jobs (q, location), upwork_jobs
- US home: realtor (q = town, budget: "price":",400000"), zillow_property (address)
- event: google_events, eventbrite (q, location)
- stock, currency, crypto: google_finance, q "NVDA:NASDAQ", "EUR-USD", "BTC-USD"
- paper: google_scholar; researcher: google_scholar_author (author_id from it). Patent: google_patents. Book: google_books
- video: youtube (search_query), tiktok_profile_videos (username). What a video says: youtube_video_transcript (v = ID in its link)
- social media: instagram_profile, facebook_profile, linkedin_profile (all: profile_id = name in the link), pinterest
- opinions, Reddit: google_forums
- app: apple_app_store (term), apple_top_charts (country), google_play
- image: google_images_light. What a picture shows: google_lens (url)
- popularity: google_trends, q "padel,pickleball". Trending now: google_trends_trending_now (geo)
- AI answers: google_ai_mode, google_gemini, bing_copilot
- company ads: google_ads_transparency_center (text), meta_ad_library
- AI Overview, showtimes: google (only these; it can return 70,000 characters)

RULES
- Filter, do not page through long lists: max_price for shopping, flights, hotels and many shops, delivery_zip for amazon, target, best_buy, costco, home_depot, zip_code for lowes. All parameters: serpapi://engines/<engine>
- Reviews, menu or details of one entry: a second call with its ID (in the entry or link): google_maps_reviews, yelp_reviews (place_id), trustpilot_reviews (company_id = web address), doordash_store (store_id), amazon_product (asin). No ID shown? Repeat the first call without output.
- Not found? Open the best link with `extract`, try other words or another engine: serpapi://engines lists all.
- For France add "gl":"fr","hl":"fr", for travel "currency":"EUR"; likewise for other countries. Search in the local language.
- No place or date given? Do not ask, take likely ones and say so.
"""


@tool(
    description=search_tool_description,
    output_schema={
        "type": "object",
        "properties": {"result": {"type": "string"}},
        "required": ["result"],
        "x-fastmcp-wrap-result": True,
    },
    annotations=ToolAnnotations(
        title="SerpApi search",
        readOnlyHint=True,  # search is read-only; no state mutation
        destructiveHint=False,  # nothing deleted or modified
        idempotentHint=False,  # SERP can change between calls; cache is 1h
        openWorldHint=True,  # talks to external search engines
    ),
)
async def search(
    params: dict[str, Any] | None = None,
    mode: str = "complete",
    ctx: Context | None = None,
) -> ToolResult | InputRequiredResult:
    """Universal search tool supporting all SerpApi engines and result types.

    Args:
        params: Dictionary of SerpApi engine-specific parameters. Common parameters include:
            - q: Search query (required for most engines)
            - engine: Search engine to use (default: "google_light")
            - location: Geographic location filter
            - output: "md" for Markdown, about half the size of JSON (default: JSON)
            - next_page_token, start, page or sp: The next page; copy it from the "Next page" link at the end of the answer (JSON: serpapi_pagination)

        mode: Response mode (default: "complete")
            - "complete": Returns the full response
            - "compact": Removes metadata and next-page tokens from JSON responses; Markdown is unchanged

    Returns:
        A wrapped response string, a wrapped tool error, or a search input request.
    """

    # Validate mode parameter
    if mode not in ["complete", "compact"]:
        return _text_result(
            content="Error: Invalid mode. Must be 'complete' or 'compact'",
            is_error=True,
        )

    output = (params or {}).get("output", "json")
    if output not in ("json", "md"):
        return _text_result(
            content="Error: Invalid output. Use either 'md' or 'json' for the output parameter.",
            is_error=True,
        )

    try:
        prepared = prepare_search_input(params or {}, ctx)
        if isinstance(prepared, InputRequiredResult):
            resolve_api_key()
            return prepared
        if isinstance(prepared, ToolResult):
            return _text_result(prepared.content[0].text, is_error=prepared.is_error)
        params = prepared
        response = await asyncio.to_thread(fetch_search_response, params)
        if isinstance(response, str) and output == "md":
            return _text_result(content=response)

        data = _json_data(response)

        # Apply mode-specific filtering
        if mode == "compact":
            # Remove specified fields for compact mode
            fields_to_remove = [
                "search_metadata",
                "search_parameters",
                "search_information",
                "pagination",
                "serpapi_pagination",
            ]
            for field in fields_to_remove:
                data.pop(field, None)

        return _text_result(content=json.dumps(data, indent=2, ensure_ascii=False))

    except RuntimeError as e:
        return _text_result(content=str(e), is_error=True)
    except Exception as e:
        return _text_result(content=map_search_error(e), is_error=True)


extract_tool_description = """Extract content from a public http(s) URL, discover site URLs, or crawl pages.

API options go in params: url is required; params.mode is scrape (default), map, or crawl. See serpapi://engines/extract for all options.

Top-level mode controls the response:
- complete (default): full JSON.
- compact: native Markdown by default.

params.output selects the format and overrides either default:
- "md": return native Markdown unchanged in either response mode.
- "json": return JSON, with filtering determined by the response mode.

Compact JSON removes metadata. For scrape responses containing markdown, it also keeps only markdown and any error field. include_markdown=false or an explicit json_restrictor skips this extra filtering. Map/crawl and responses without markdown keep their remaining fields. Use complete with output="json" for full JSON.

Crawl max_pages defaults to 10 (maximum 100). Each successfully extracted, uncached page consumes one credit.

Examples:
Full scrape JSON: {"params":{"url":"https://example.com"},"mode":"complete"}
Scrape Markdown: {"params":{"url":"https://example.com"},"mode":"compact"}
Map URLs as JSON: {"params":{"url":"https://example.com","mode":"map"},"mode":"complete"}
Crawl pages as Markdown: {"params":{"url":"https://example.com","mode":"crawl","max_pages":2},"mode":"compact"}
"""


@tool(
    description=extract_tool_description,
    output_schema={
        "type": "object",
        "properties": {"result": {"type": "string"}},
        "required": ["result"],
        "x-fastmcp-wrap-result": True,
    },
    annotations=ToolAnnotations(
        title="SerpApi extract",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
async def extract(
    params: dict[str, Any] | None = None,
    mode: str = "complete",
    ctx: Context | None = None,
) -> ToolResult | InputRequiredResult:
    """Extract page content with the SerpApi Extract API."""
    params = {**(params or {}), "engine": "extract"}
    if mode == "compact":
        params.setdefault("output", "md")
    result = await search(params=params, mode=mode, ctx=ctx)
    if (
        mode == "compact"
        and params.get("mode", "scrape") == "scrape"
        and params.get("output", "json") == "json"
        and str(params.get("include_markdown", True)).lower() != "false"
        and "json_restrictor" not in params
        and isinstance(result, ToolResult)
        and not result.is_error
    ):
        try:
            data = json.loads(result.content[0].text)
        except json.JSONDecodeError:
            # Guided input cancellation returns a plain-text message.
            return result
        if "markdown" in data:
            return _text_result(
                content=json.dumps(
                    {key: data[key] for key in ("markdown", "error") if key in data},
                    indent=2,
                    ensure_ascii=False,
                )
            )
    return result


def resolve_api_key() -> str:
    """Return the caller's SerpApi key, or raise naming the fix.

    Over HTTP the key is the one ``ApiKeyMiddleware`` attached to the request.
    Stdio hosts (the Claude Desktop bundle) have no request and use
    ``SERPAPI_API_KEY`` instead; the hosted server never does.
    """
    try:
        request = get_http_request()
    except RuntimeError:  # no HTTP request: running over stdio
        api_key = os.getenv("SERPAPI_API_KEY")
        hint = "Set the SERPAPI_API_KEY environment variable."
    else:
        api_key = getattr(getattr(request, "state", None), "api_key", None)
        hint = (
            "Use path format /{API_KEY}/mcp or Authorization: Bearer {API_KEY} header."
        )
    if not api_key:
        raise RuntimeError(f"Error: Missing API key. {hint}")
    return api_key


def fetch_search_response(params: dict[str, Any] | None) -> SerpResults | str:
    """Run a SerpApi search using the caller's API key. Raises on failure."""
    api_key = resolve_api_key()

    # api_key set last so caller params can never override the trusted key.
    search_params = {
        "engine": "google_light",
        **(params or {}),
        "api_key": api_key,
    }
    # Extract's params["timeout"] is a separate page fetch limit in milliseconds.
    timeout = (
        EXTRACT_TIMEOUT_SECONDS
        if search_params["engine"] == "extract"
        else SEARCH_TIMEOUT_SECONDS
    )
    # The SDK returns raw text for non-JSON responses, including Markdown.
    return serpapi.search(search_params, timeout=timeout)


def _json_data(response: SerpResults | str) -> dict[str, Any]:
    """Return the data of a JSON response. Raises RuntimeError if the search failed."""
    if isinstance(response, str):
        raise RuntimeError(
            "Error: SerpApi returned text when JSON output was requested."
        )

    data = response.as_dict()
    # Successful searches with no results can also contain an error message.
    status = data.get("search_metadata", {}).get("status")
    if data.get("error") and status != "Success":
        raise RuntimeError(f"Error: {data['error']}")
    return data


def fetch_search_data(params: dict[str, Any] | None) -> dict[str, Any]:
    """Return structured JSON data for MCP Apps, regardless of text output params."""
    json_params = {**(params or {}), "output": "json"}
    restrictor = json_params.get("json_restrictor")
    if isinstance(restrictor, str) and restrictor.strip():
        # Keep failure details and status together. Prefix so a trailing comma stays valid.
        json_params["json_restrictor"] = f"search_metadata.status,error,{restrictor}"
    return _json_data(fetch_search_response(json_params))
