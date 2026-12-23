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
search_tool_description = """Use this when the answer needs current data: a price, a list, a rating, a ranking, a number. Pick the engine for the need; params holds "engine" and that engine's parameters. Put "output": "md" in params for Markdown, about half the size of JSON or less.

Engines by need, with their parameters:
- flights: google_flights (departure_id, arrival_id, outbound_date, return_date; one way: type 2); where to fly on a budget: google_travel_explore, google_flights_deals (departure_id); flight status: flightradar24 (flight_number)
- hotels: google_hotels (q, check_in_date, check_out_date), booking (same); rentals: airbnb (same), vrbo
- places: google_maps (q with the place in it), google_local (q, location), yelp (find_desc, find_loc), tripadvisor (q); directions: google_maps_directions (start_addr, end_addr)
- reviews: google_maps_reviews (data_id, from google_maps), trustpilot_reviews (company_id, from trustpilot q), glassdoor_reviews (employer_id, from glassdoor_companies q)
- products: google_shopping (q), amazon (k), walmart (query), ebay (_nkw), facebook_marketplace (q, location)
- jobs: google_jobs (q, location), linkedin_jobs (q, location), indeed_jobs (q)
- homes: zillow (map_bounds "north,east,south,west", status_type sale or rent, beds, price "min,max"), realtor (q)
- events: google_events (q with the city in it)
- money: google_finance (q such as "AAPL:NASDAQ", window)
- search interest: google_trends (q, geo, date such as "today 12-m")
- research: google_scholar (q, as_ylo), google_patents (q, assignee)
- video: youtube (search_query), youtube_video_transcript (v, the id in the address)
- pictures: google_lens (url: what it shows, who uses it), google_images (q)
- apps: apple_app_store (term), google_play (q), apple_top_charts (country)
- ads: google_ads_transparency_center (text), meta_ad_library (q)
- profiles, by profile_id: instagram_profile, facebook_profile, linkedin_profile
- what Google shows: google (q, gl, hl: the whole page, weather and scores too), google_light (q: web results, fast, the default), google_ai_mode (q), google_autocomplete (q), google_news (q)
- other search engines: bing, duckduckgo, yahoo (p), baidu, naver (query), yandex (text)
- a site with its own engine, query in q: advance_auto_parts, autozone, napa, oreilly_auto_parts, best_buy, costco, home_depot, target, tesco, trader_joes, flipkart, tiktok_shop, barnes_and_noble, uber_eats, bing_maps, bbb, reclameaqui, expedia_hotels, upwork_jobs, glassdoor_jobs, product_hunt, chrome_web_store, google_forums, google_books, google_short_videos, youtube_music, tiktok_discover, pinterest, linkedin_ad_library, yahoo_finance, bing_copilot, brave_ai_mode, duck_ai, wikipedia
- with other names: lowes (search_term), apple_maps (query, location), eventbrite (q, location), thumbtack (q, zip_code), doordash (q, address), google_local_services (q, data_cid), amazon_autocomplete (k), amazon_pharmacy (k), amazon_fresh (k, delivery_zip), expedia_flights (as google_flights), instagram_popular (keyword), youtube_charts (chart), google_trends_trending_now (geo)
- by id, from a search or the page's address: yelp_reviews and tripadvisor_reviews (place_id), open_table_reviews (rid), crunchbase_profile (profile_id), youtube_channel (channel_id), google_sports (kgmid, sp, type, tab), omio (departure_id, arrival_id, outbound_date); skyscanner_flights, skyscanner_hotels and skyscanner_car_rental take ids from skyscanner_autocomplete (q)
More than 230 in all: serpapi://engines lists them, serpapi://engines/<engine> gives the parameters of one.

Notes:
- location, where an engine has it: "Austin, Texas, United States". Dates: YYYY-MM-DD.
- To continue a search, repeat it with the token from the answer: departure_token or booking_token (flights), property_token (hotels), sp (next YouTube page). sp also works alone, for filters and feeds.
- mode "compact" leaves the metadata out of a JSON answer.

Example: {"params": {"engine": "google_hotels", "q": "hotels in Rome", "check_in_date": "2027-06-04", "check_out_date": "2027-06-07", "output": "md"}}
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
            - output: Response format; omit for JSON or set to "md" for Markdown

        mode: Response mode (default: "complete")
            - "complete": Returns the full response
            - "compact": Removes metadata fields from JSON responses; Markdown is unchanged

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
            return prepared
        if isinstance(prepared, ToolResult):
            return _text_result(prepared.content[0].text, is_error=prepared.is_error)
        params = prepared
        response = await asyncio.to_thread(fetch_search_response, params)
        if isinstance(response, str):
            if output == "md":
                return _text_result(content=response)
            return _text_result(
                content="Error: SerpApi returned text when JSON output was requested.",
                is_error=True,
            )

        data = response.as_dict()
        # Successful searches with no results can also contain an error message.
        status = data.get("search_metadata", {}).get("status")
        if data.get("error") and status != "Success":
            return _text_result(content=f"Error: {data['error']}", is_error=True)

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
    # The SDK returns raw text for non-JSON responses, including Markdown.
    return serpapi.search(search_params)


def fetch_search_data(params: dict[str, Any] | None) -> dict[str, Any]:
    """Return structured JSON data for MCP Apps, regardless of text output params."""
    json_params = {**(params or {}), "output": "json"}
    return fetch_search_response(json_params).as_dict()
