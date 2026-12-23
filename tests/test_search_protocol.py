"""Exercise search results, guided input, and completion through real MCP clients."""

import json
from contextlib import AsyncExitStack

import httpx2
import asyncio
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError
from mcp.types import ResourceTemplateReference
from serpapi.models import SerpResults
from starlette.middleware import Middleware

import src.mcp_components.tools as tools
import src.engine_catalog as engine_catalog
from tests.catalog_support import write_catalog
from src.server import ApiKeyMiddleware, mcp


FLIGHT_PARAMS = {
    "engine": "google_flights",
    "type": 2,
    "departure_id": "LHR",
    "arrival_id": "NRT",
    "outbound_date": "2030-10-01",
}
HOTEL_PARAMS = {
    "engine": "google_hotels",
    "q": "Bali resorts",
    "check_in_date": "2030-10-01",
    "check_out_date": "2030-10-08",
}
GOOGLE_MULTI_CITY = '[{"departure_id":"CDG","arrival_id":"NRT","date":"2030-10-01"},{"departure_id":"NRT","arrival_id":"LAX","date":"2030-10-05"}]'
NAVER_MULTI_CITY = '[{"departure_id":"ICN","arrival_id":"NRT","date":"2030-10-01"},{"departure_id":"NRT","arrival_id":"HKG","date":"2030-10-05"}]'


@pytest.fixture
def upstream(monkeypatch):
    calls = []
    monkeypatch.setenv("SERPAPI_API_KEY", "TEST_KEY")

    def search(params):
        calls.append(dict(params))
        return SerpResults({"best_flights": [{"price": 400}]}, client=None)

    monkeypatch.setattr(tools.serpapi, "search", search)
    return calls


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    "engine,payload",
    [
        ("google_light", {"organic_results": [{"title": "Coffee"}]}),
        ("google_jobs", {"jobs_results": [{"title": "Engineer"}]}),
    ],
)
async def test_json_results_preserve_the_string_wrapper_and_text(
    monkeypatch, upstream, mode, engine, payload
):
    monkeypatch.setattr(
        tools.serpapi, "search", lambda params: SerpResults(payload, client=None)
    )
    async with Client(mcp, mode=mode) as client:
        result = await client.call_tool_mcp(
            "search", {"params": {"engine": engine, "q": "x"}}
        )
    assert not result.is_error
    assert result.structured_content == {"result": result.content[0].text}
    assert json.loads(result.structured_content["result"]) == payload


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("output", ["json", "md"])
async def test_search_matches_original_string_tool_contract(
    monkeypatch, upstream, mode, output
):
    payload = {"organic_results": [{"title": "Café"}], "result": {"nested": True}}
    text = (
        json.dumps(payload, indent=2, ensure_ascii=False)
        if output == "json"
        else "## Café\n\n- Coffee\n"
    )
    monkeypatch.setattr(
        tools.serpapi,
        "search",
        lambda params: SerpResults(payload, client=None) if output == "json" else text,
    )
    reference = FastMCP("Response compatibility")

    @reference.tool
    async def previous_search() -> str:
        return text

    reference.add_tool(await mcp.get_tool("search"))
    async with Client(reference, mode=mode) as client:
        schemas = {tool.name: tool.output_schema for tool in await client.list_tools()}
        original = await client.call_tool_mcp("previous_search", {})
        args = {"params": {"q": "coffee", "output": output}}
        actual = await client.call_tool_mcp("search", args)
        parsed = await client.call_tool("search", args)
    assert schemas["search"] == schemas["previous_search"]
    assert actual.model_dump(exclude={"meta"}) == original.model_dump(exclude={"meta"})
    assert actual.meta == (
        {key: value for key, value in (original.meta or {}).items() if key != "fastmcp"}
        or None
    )
    assert parsed.data == text
    assert parsed.structured_content == {"result": text}


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_markdown_and_compact_json_preserve_the_string_wrapper(
    monkeypatch, upstream, mode
):
    markdown = "## Results\n\n- Coffee\n"
    payload = {"search_metadata": {"id": "1"}, "organic_results": [{"title": "Coffee"}]}

    def search(params):
        return (
            markdown
            if params.get("output") == "md"
            else SerpResults(payload, client=None)
        )

    monkeypatch.setattr(tools.serpapi, "search", search)
    async with Client(mcp, mode=mode) as client:
        text = await client.call_tool_mcp(
            "search", {"params": {"q": "x", "output": "md"}, "mode": "compact"}
        )
        data = await client.call_tool_mcp(
            "search", {"params": {"q": "x"}, "mode": "compact"}
        )
    assert not text.is_error and not data.is_error
    assert text.content[0].text == markdown
    assert text.structured_content == {"result": markdown}
    assert data.structured_content == {"result": data.content[0].text}
    assert json.loads(data.structured_content["result"]) == {
        "organic_results": [{"title": "Coffee"}]
    }


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("response_mode", ["complete", "compact"])
async def test_successful_empty_search_is_a_normal_result(
    monkeypatch, upstream, mode, response_mode
):
    message = "Google Light hasn't returned any results for this query."
    payload = {
        "search_metadata": {"status": "Success"},
        "search_information": {"organic_results_state": "Fully empty"},
        "error": message,
    }
    monkeypatch.setattr(
        tools.serpapi, "search", lambda params: SerpResults(payload, client=None)
    )
    async with Client(mcp, mode=mode) as client:
        result = await client.call_tool(
            "search", {"params": {"q": "no matching results"}, "mode": response_mode}
        )
    assert not result.is_error
    assert result.structured_content == {"result": result.content[0].text}
    expected = payload if response_mode == "complete" else {"error": message}
    assert json.loads(result.data) == expected


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("metadata", [{}, {"search_metadata": {"status": "Error"}}])
async def test_validation_and_api_errors_set_the_tool_error_flag(
    monkeypatch, upstream, mode, metadata
):
    async with Client(mcp, mode=mode) as client:
        invalid = await client.call_tool_mcp("search", {"mode": "bogus"})
        assert invalid.is_error and not upstream
        assert "Invalid mode" in invalid.content[0].text
        assert invalid.structured_content == {"result": invalid.content[0].text}
        with pytest.raises(ToolError, match="Invalid mode"):
            await client.call_tool("search", {"mode": "bogus"})
        monkeypatch.setattr(
            tools.serpapi,
            "search",
            lambda params: SerpResults(
                {**metadata, "error": "Search failed"}, client=None
            ),
        )
        failed = await client.call_tool_mcp("search", {"params": {"q": "x"}})
        with pytest.raises(ToolError, match="Search failed"):
            await client.call_tool("search", {"params": {"q": "x"}})
    assert failed.is_error
    assert failed.content[0].text == "Error: Search failed"
    assert failed.structured_content == {"result": "Error: Search failed"}


# A blank or null type means SerpApi's default, a round trip.
@pytest.mark.parametrize("flight_type", [1, "2", "", None])
async def test_guided_flights_only_collect_missing_fields(upstream, flight_type):
    round_trip = flight_type in (1, "", None)
    seen = []
    original = {
        "engine": "google_flights",
        "type": flight_type,
        "arrival_id": "NRT",
        "currency": "GBP",
    }

    async def answer(message, response_type, params, context):
        seen.append(params.requested_schema["required"])
        assert not upstream
        return ElicitResult(
            action="accept",
            content={
                "departure_id": "LHR",
                "outbound_date": "2030-10-01",
                "return_date": "2030-10-08",
                "arrival_id": "SFO",
                "api_key": "UNTRUSTED",
                "engine": "google",
                "output": "md",
            },
        )

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp("search", {"params": original})
    expected_fields = ["departure_id", "outbound_date"] + (
        ["return_date"] if round_trip else []
    )
    assert seen == [expected_fields]
    assert not result.is_error
    assert result.structured_content == {"result": result.content[0].text}
    assert json.loads(result.structured_content["result"]) == {
        "best_flights": [{"price": 400}]
    }
    assert len(upstream) == 1
    assert upstream[0]["arrival_id"] == "NRT"
    assert upstream[0]["engine"] == "google_flights"
    assert upstream[0]["api_key"] == "TEST_KEY"
    assert upstream[0]["currency"] == "GBP"
    assert ("return_date" in upstream[0]) == round_trip
    assert "output" not in upstream[0]
    assert "departure_id" not in original


@pytest.mark.parametrize("action", ["decline", "cancel"])
@pytest.mark.parametrize(
    "engine", ["google_flights", "google_hotels", "google_maps_directions", "youtube"]
)
async def test_cancelled_search_input_never_searches(upstream, action, engine):
    async def answer(*args):
        return ElicitResult(action=action)

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp("search", {"params": {"engine": engine}})
    assert not result.is_error
    assert "cancelled" in result.content[0].text
    assert result.structured_content == {"result": result.content[0].text}
    assert not upstream


@pytest.mark.parametrize(
    "answer_data,fragment",
    [
        ({}, "Missing Google Flights parameters"),
        ({"outbound_date": "2030-02-30"}, "valid date"),
        ({"outbound_date": 20301001}, "must be a string"),
        ({"outbound_date": "20301001"}, "YYYY-MM-DD"),
    ],
)
async def test_invalid_flight_answers_never_search(upstream, answer_data, fragment):
    original = {k: v for k, v in FLIGHT_PARAMS.items() if k != "outbound_date"}

    async def answer(*args):
        return ElicitResult(action="accept", content=answer_data)

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp("search", {"params": original})
    assert result.is_error
    assert fragment in result.content[0].text
    assert result.structured_content == {"result": result.content[0].text}
    assert not upstream


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    "complete_params,missing_name",
    [
        (FLIGHT_PARAMS, "departure_id"),
        (HOTEL_PARAMS, "check_in_date"),
        ({"engine": "youtube", "search_query": "coffee"}, "search_query"),
        ({"engine": "google_maps", "q": "coffee"}, "q"),
    ],
)
async def test_clients_without_guided_input_receive_actionable_errors(
    upstream, mode, complete_params, missing_name
):
    async def should_not_ask(*args):
        raise AssertionError(
            "Legacy clients should receive the missing-parameter error"
        )

    async with Client(
        mcp, mode=mode, elicitation_handler=should_not_ask if mode == "legacy" else None
    ) as client:
        result = await client.call_tool_mcp(
            "search", {"params": {"engine": complete_params["engine"]}}
        )
        complete = await client.call_tool_mcp("search", {"params": complete_params})
    assert result.is_error
    assert (
        missing_name in result.content[0].text and "Ask for" in result.content[0].text
    )
    assert not complete.is_error
    assert len(upstream) == 1


@pytest.mark.parametrize(
    "params",
    [
        FLIGHT_PARAMS,
        {
            **FLIGHT_PARAMS,
            "departure_id": "LHR,LGW,/m/04jpl",
            "arrival_id": "/g/11b6bp8ckd",
        },
        # Departure and booking tokens come with the search they came from.
        {**FLIGHT_PARAMS, "booking_token": "booking"},
        {
            **FLIGHT_PARAMS,
            "type": 1,
            "return_date": "2030-10-08",
            "departure_token": "departure",
        },
        {"engine": "google_flights", "selected_flights_json": '{"outbound":[]}'},
        {"engine": "google_flights", "type": 3, "multi_city_json": GOOGLE_MULTI_CITY},
        {
            "engine": "google_flights",
            "type": 3,
            "multi_city_json": GOOGLE_MULTI_CITY,
            "departure_token": "departure",
        },
        {
            "engine": "google_flights",
            "type": 3,
            "multi_city_json": GOOGLE_MULTI_CITY,
            "booking_token": "booking",
        },
        # A stray multi_city_json doesn't stop a search that has its route.
        {**FLIGHT_PARAMS, "multi_city_json": GOOGLE_MULTI_CITY},
        {
            "engine": "expedia_flights",
            "type": 2,
            "departure_id": "JFK",
            "arrival_id": "LAX",
            "outbound_date": "2030-10-01",
        },
        {
            "engine": "expedia_flights",
            "departure_id": "JFK",
            "arrival_id": "LAX",
            "outbound_date": "2030-10-01",
            "return_date": "2030-10-08",
            "departure_token": "departure",
        },
        # Expedia has no multi-city type, so SerpApi reports type 3 itself.
        {"engine": "expedia_flights", "type": 3},
        {
            "engine": "naver_flights",
            "type": "2",
            "departure_id": "ICN",
            "arrival_id": "NRT",
            "outbound_date": "2030-10-01",
        },
        {
            "engine": "naver_flights",
            "type": "2",
            "departure_id": "ICN",
            "arrival_id": "NRT",
            "outbound_date": "2030-10-01",
            "session_token": "session",
            "page": 2,
        },
        {"engine": "naver_flights", "type": "3", "multi_city_json": NAVER_MULTI_CITY},
        # A page token that comes with its search goes through.
        {
            "engine": "facebook_marketplace",
            "q": "sofa",
            "location": "Austin, Texas, United States",
            "next_page_token": "token",
        },
        {"engine": "glassdoor_jobs", "q": "engineer", "next_page_token": "token"},
        {
            "engine": "google_ads_transparency_center",
            "advertiser_id": "AR1782807465",
            "next_page_token": "token",
        },
        {"engine": "google_maps_reviews", "place_id": "place", "next_page_token": "t"},
        {"engine": "linkedin_ad_library", "payer": "Microsoft", "next_page_token": "t"},
        {"engine": "meta_ad_library", "page_id": "15087023444", "next_page_token": "t"},
        {
            "engine": "google_play_product",
            "product_id": "com.example.app",
            "store": "apps",
            "all_reviews": "true",
            "next_page_token": "token",
        },
        # SerpApi rejects period with either date, and says so itself.
        {
            "engine": "linkedin_ad_library",
            "period": "last_30_days",
            "start_date": "2026-11-01",
        },
        {
            "engine": "linkedin_ad_library",
            "period": "last_30_days",
            "end_date": "2026-12-01",
        },
        {"engine": "google_light", "q": "coffee"},
        HOTEL_PARAMS,
        {**HOTEL_PARAMS, "property_token": "property"},
        {
            "engine": "google_hotels",
            "property_token": "property",
            "check_in_date": "2030-10-01",
            "check_out_date": "2030-10-08",
        },
        {
            "engine": "google_maps_directions",
            "start_coords": "30.19,-97.66",
            "end_data_id": "place",
        },
        {"engine": "amazon", "node": "6563140011"},
        {"engine": "ebay", "category_id": "1"},
        {"engine": "walmart", "cat_id": "1"},
        {"engine": "google_scholar", "cites": "123"},
        {"engine": "google_scholar", "cluster": "123"},
        {"engine": "google_shopping", "shoprs": "filter"},
        {"engine": "google_shopping_light", "shoprs": "filter1||filter2"},
        {"engine": "google_trends", "cat": 47},
        {"engine": "google_trends", "cat": 47, "data_type": "  "},
        {"engine": "google_trends", "cat": "319"},
        {"engine": "google_trends", "cat": 0, "data_type": "RELATED_QUERIES"},
        {"engine": "google_trends", "cat": "0", "data_type": "RELATED_TOPICS"},
        {"engine": "youtube", "sp": "EgJAAQ%253D%253D"},
        {"engine": "youtube", "sp": "EgJAAQ=="},
        {"engine": "youtube", "sp": "opaque+page/token=="},
        {"engine": "youtube", "search_query": "espresso", "sp": "opaque+page/token=="},
        {
            "engine": "google_scholar_author",
            "view_op": "view_citation",
            "citation_id": "LSsXyncAAAAJ:9yKSN-GCB0IC",
        },
        {"engine": "google_images", "tbs": "rimg:CXB4QJia8PBLYVOqCTJxfnnl4AIA"},
        {"engine": "google_images", "tbs": "isz:l,rimg:CXB4QJia8PBLYVOqCTJxfnnl4AIA"},
        {"engine": "google", "tbm": "isch", "tbs": "rimg:abc,isz:l"},
        {"engine": "google", "udm": 2, "tbs": "rimg:abc"},
        {"engine": "google", "udm": "2", "tbs": "rimg:abc"},
        {"engine": "yandex_images", "url": "https://example.com/image.jpg"},
        {"engine": "google_lens", "url": "https://example.com/image.jpg"},
        {"engine": "google_lens", "image_id": "image"},
        {
            "engine": "google_play_product",
            "product_id": "com.example.app",
            "store": "apps",
        },
        {"engine": "google_trends_trending_now"},
        {"engine": "google_maps", "q": "coffee"},
        {"engine": "google_maps", "q": "coffee", "type": None},
        {"engine": "google_maps", "q": "coffee", "type": ""},
        {"engine": "google_maps", "q": "coffee", "type": "  "},
        {"engine": "google_maps", "data": "!4m5!3m4!1s0xabc:0xdef!8m2!3d40.7!4d-74.0"},
        {"engine": "google_maps", "type": "  ", "data": "!1s0xABC%3A0xDEF"},
        {"engine": "google_maps", "type": "place", "data": "!1s0xABC%3A0xDEF"},
        {"engine": "google_maps", "place_id": "place"},
        {"engine": "google_maps", "data_cid": "123"},
        {"engine": "bing_maps", "place_id": "place"},
        {"engine": "bing_reverse_image", "image_url": "https://example.com/image.jpg"},
        {"engine": "bing_reverse_image", "image_id": "image"},
        {"engine": "youtube_music", "next_page_token": "token"},
        {"engine": "youtube_music", "next_page_token": "a+b/==", "filter": "songs"},
        {"engine": "google_news"},
        {"engine": "future_engine", "future_parameter": "value"},
    ],
)
async def test_complete_and_alternate_searches_do_not_prompt(upstream, params):
    async def should_not_ask(*args):
        raise AssertionError("This search should not request input")

    async with Client(mcp, elicitation_handler=should_not_ask) as client:
        result = await client.call_tool_mcp("search", {"params": params})
    assert not result.is_error
    assert upstream == [{**params, "api_key": "TEST_KEY"}]


# SerpApi rejects these searches without one field of a group the catalog
# doesn't flag as required.
@pytest.mark.parametrize(
    "engine,missing,alternative",
    [
        ("airbnb", "q", {"map_bounds": "30.5,-97.5,30.1,-98.0"}),
        (
            "amazon_fresh",
            "k, delivery_zip",
            {"node": "16318981", "delivery_zip": "10001"},
        ),
        ("apple_maps", "query, location", {"query": "coffee", "center": "30.3,-97.7"}),
        ("costco", "q", {"category": "coffee-espresso-makers"}),
        ("ebay_product", "product_id", {"catalog_id": "4062765319"}),
        ("eventbrite", "location", {"online": True}),
        ("eventbrite", "location", {"online": "true"}),
        ("eventbrite", "location", {"online": "yes"}),
        ("eventbrite", "location", {"online": "1"}),
        ("eventbrite", "location", {"online": "t"}),
        ("eventbrite", "location", {"online": "y"}),
        ("eventbrite", "location", {"online": "On"}),
        ("expedia_hotels", "q", {"region_id": "2734"}),
        (
            "facebook_marketplace",
            "q, location",
            {"category": "electronics", "location": "Austin, Texas, United States"},
        ),
        (
            "facebook_marketplace",
            "q, location",
            {"q": "sofa", "lat": 30.2672, "lon": -97.7431},
        ),
        ("flipkart", "q", {"category_id": "tyy,4io"}),
        ("glassdoor_jobs", "q", {"location": "Texas"}),
        ("glassdoor_jobs", "q", {"employer_id": "9079"}),
        ("google_about_this_result", "q", {"req_token": "token"}),
        ("google_ads_transparency_center", "text", {"advertiser_id": "AR1782807465"}),
        ("google_maps_reviews", "data_id", {"place_id": "place"}),
        ("google_patents", "q", {"before": "priority:20221231"}),
        ("google_patents", "q", {"after": "priority:20200101"}),
        ("google_patents", "q", {"inventor": "Doe"}),
        ("google_patents", "q", {"assignee": "Google"}),
        ("google_patents", "q", {"country": "US"}),
        ("google_patents", "q", {"language": "ENGLISH"}),
        ("google_patents", "q", {"status": "GRANT"}),
        ("google_patents", "q", {"type": "PATENT"}),
        ("google_patents", "q", {"litigation": "YES"}),
        ("google_product", "product_id", {"page_token": "token"}),
        ("home_depot_product", "product_id", {"store_sku": "1001"}),
        ("linkedin_ad_library", "q", {"advertiser": "Microsoft"}),
        ("linkedin_ad_library", "q", {"payer": "Microsoft"}),
        ("linkedin_ad_library", "q", {"country": "US"}),
        ("linkedin_ad_library", "q", {"period": "last_30_days"}),
        ("linkedin_ad_library", "q", {"included_targeting": "job"}),
        ("linkedin_ad_library", "q", {"excluded_targeting": "job"}),
        (
            "linkedin_ad_library",
            "q",
            {"start_date": "2026-11-01", "end_date": "2026-12-01"},
        ),
        (
            "linkedin_ad_library",
            "q",
            {"impressions_min": 1000, "impressions_max": 10000},
        ),
        ("meta_ad_library", "q", {"page_id": "15087023444"}),
        ("naver_ai_overview", "query", {"page_token": "token"}),
        ("vrbo", "q", {"region_id": "6906"}),
        ("youtube_channel", "channel_id", {"next_page_token": "token"}),
        ("youtube_video", "v", {"next_page_token": "token"}),
        ("zillow", "region_id", {"map_bounds": "30.5,-97.5,30.1,-98.0"}),
        ("zillow_property", "address", {"zpid": "32035196"}),
        ("zillow_property", "address", {"lot_id": "1001414417"}),
    ],
)
async def test_any_field_of_a_required_group_completes_the_search(
    upstream, engine, missing, alternative
):
    async with Client(mcp) as client:
        empty = await client.call_tool_mcp("search", {"params": {"engine": engine}})
        result = await client.call_tool_mcp(
            "search", {"params": {"engine": engine, **alternative}}
        )
    assert empty.is_error
    assert f"parameters: {missing}." in empty.content[0].text
    assert not result.is_error
    assert upstream == [{"engine": engine, **alternative, "api_key": "TEST_KEY"}]


@pytest.mark.parametrize(
    "params,missing",
    [
        ({"engine": "google_trends", "cat": "0"}, "q"),
        ({"engine": "google_trends", "cat": 0, "data_type": "  "}, "q"),
        ({"engine": "google_trends", "cat": 47, "data_type": " TIMESERIES "}, "q"),
        ({"engine": "google_trends", "cat": 47, "data_type": []}, "q"),
        ({"engine": "google_trends", "cat": True}, "q"),
        ({"engine": "google_trends", "cat": "047"}, "q"),
        ({"engine": "google_trends", "cat": 47, "data_type": "GEO_MAP_0"}, "q"),
        ({"engine": "google_trends", "data_type": "RELATED_QUERIES"}, "q"),
        ({"engine": "google_shopping_light", "shoprs": "  "}, "q"),
        ({"engine": "youtube", "sp": "  "}, "search_query"),
        ({"engine": "bing_reverse_image", "image_id": "  "}, "image_url"),
        (
            {"engine": "google_scholar_author", "citation_id": "author:paper"},
            "author_id",
        ),
        ({"engine": "google_scholar_author", "citation_id": 123}, "author_id"),
        (
            {
                "engine": "google_scholar_author",
                "view_op": "view_citation",
                "citation_id": " ",
            },
            "author_id",
        ),
        ({"engine": "google_images", "tbs": "qdr:d"}, "q"),
        ({"engine": "google_images", "tbs": "rimg:"}, "q"),
        ({"engine": "google_maps", "data": "!3d40.7!4d-74.0"}, "q"),
        ({"engine": "google_maps", "data": "!1s0x123"}, "q"),
        (
            {"engine": "google_maps", "type": "search", "data": "!1s0xABC%3A0xDEF"},
            "q",
        ),
        ({"engine": "google_maps", "type": None}, "type"),
        ({"engine": "google_maps", "type": [], "q": "coffee"}, "type"),
        ({"engine": "google", "tbs": "rimg:abc"}, "q"),
        ({"engine": "google", "udm": 2.0, "tbs": "rimg:abc"}, "q"),
        ({"engine": "google", "tbm": "isch", "udm": "web", "tbs": "rimg:abc"}, "q"),
    ],
)
async def test_unrelated_or_empty_filters_still_require_input(
    upstream, params, missing
):
    async with Client(mcp) as client:
        result = await client.call_tool_mcp("search", {"params": params})
    assert result.is_error
    assert f"parameters: {missing}." in result.content[0].text
    assert not upstream


@pytest.mark.parametrize(
    "params,token_name,required_name",
    [
        (
            {
                "engine": "google_hotels",
                "property_token": False,
                "check_in_date": "2030-10-01",
                "check_out_date": "2030-10-08",
            },
            "property_token",
            "q",
        ),
        (
            {"engine": "youtube_music", "next_page_token": {"value": "token"}},
            "next_page_token",
            "q",
        ),
        (
            {
                "engine": "google_scholar_author",
                "view_op": "view_citation",
                "citation_id": 123,
            },
            "citation_id",
            "author_id",
        ),
        ({"engine": "google_shopping", "shoprs": False}, "shoprs", "q"),
        ({"engine": "google_shopping_light", "shoprs": False}, "shoprs", "q"),
        ({"engine": "youtube", "sp": False}, "sp", "search_query"),
    ],
)
async def test_only_replacement_tokens_are_type_checked(
    upstream, params, token_name, required_name
):
    async with Client(mcp) as client:
        result = await client.call_tool_mcp("search", {"params": params})
        assert result.is_error
        assert f"{token_name} must be a string" in result.content[0].text
        assert not upstream

        with_required = {**params, required_name: "example"}
        result = await client.call_tool_mcp("search", {"params": with_required})
    assert not result.is_error
    assert upstream == [{**with_required, "api_key": "TEST_KEY"}]


@pytest.mark.parametrize("empty_token", [[], {}])
async def test_empty_music_tokens_still_require_q(upstream, empty_token):
    async with Client(mcp) as client:
        result = await client.call_tool_mcp(
            "search",
            {"params": {"engine": "youtube_music", "next_page_token": empty_token}},
        )
    assert result.is_error
    assert "parameters: q." in result.content[0].text
    assert not upstream


@pytest.mark.parametrize(
    "params,fragment",
    [
        ({**FLIGHT_PARAMS, "type": 1, "return_date": "2030-09-01"}, "on or after"),
        ({**FLIGHT_PARAMS, "departure_id": "London"}, "airport codes"),
        # A token doesn't switch the checks off.
        (
            {
                **FLIGHT_PARAMS,
                "type": 1,
                "return_date": "2030-09-01",
                "departure_token": "token",
            },
            "on or after",
        ),
        (
            {**FLIGHT_PARAMS, "departure_id": "London", "booking_token": "token"},
            "airport codes",
        ),
        (
            {**FLIGHT_PARAMS, "outbound_date": "2030-02-30", "booking_token": "token"},
            "valid date",
        ),
    ],
)
async def test_invalid_supplied_flight_fields_never_search(upstream, params, fragment):
    async with Client(mcp) as client:
        result = await client.call_tool_mcp("search", {"params": params})
    assert result.is_error and fragment in result.content[0].text
    assert not upstream


TOKEN_ERROR = (
    "Error: {} continues an earlier search, so send it with all of that search's "
    "parameters. Missing: {}."
)
MULTI_CITY_ERROR = (
    "Error: type 3 (multi-city) needs multi_city_json: a JSON array of flights, each "
    "with departure_id, arrival_id and date. See serpapi://engines/{}."
)
TYPE_3_ERROR = (
    "Error: multi_city_json is only used with type 3 (multi-city). Send type 3, or "
    "send {}."
)
ROUND_TRIP = "departure_id, arrival_id, outbound_date, return_date"
ONE_WAY = "departure_id, arrival_id, outbound_date"


# The model already has these values, or only it can write them, so it gets an
# error to correct and no form asks a person.
@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    "params,error",
    [
        (
            {"engine": "google_flights", "departure_token": "token"},
            TOKEN_ERROR.format("departure_token", ROUND_TRIP),
        ),
        (
            {"engine": "google_flights", "type": 2, "booking_token": "token"},
            TOKEN_ERROR.format("booking_token", ONE_WAY),
        ),
        (
            {
                "engine": "google_flights",
                "type": 2,
                "departure_id": "LHR",
                "arrival_id": "NRT",
                "booking_token": "token",
            },
            TOKEN_ERROR.format("booking_token", "outbound_date"),
        ),
        (
            {"engine": "expedia_flights", "departure_token": "token"},
            TOKEN_ERROR.format("departure_token", ROUND_TRIP),
        ),
        (
            {"engine": "naver_flights", "session_token": "token", "page": 2},
            TOKEN_ERROR.format("session_token", ROUND_TRIP),
        ),
        (
            {"engine": "facebook_marketplace", "next_page_token": "token"},
            TOKEN_ERROR.format("next_page_token", "q, location"),
        ),
        (
            {
                "engine": "facebook_marketplace",
                "q": "sofa",
                "lat": 30.27,
                "next_page_token": "token",
            },
            TOKEN_ERROR.format("next_page_token", "lon"),
        ),
        (
            {"engine": "glassdoor_jobs", "next_page_token": "token"},
            TOKEN_ERROR.format("next_page_token", "q"),
        ),
        (
            {"engine": "google_ads_transparency_center", "next_page_token": "token"},
            TOKEN_ERROR.format("next_page_token", "text"),
        ),
        (
            {"engine": "google_maps_reviews", "next_page_token": "token"},
            TOKEN_ERROR.format("next_page_token", "data_id"),
        ),
        (
            {"engine": "linkedin_ad_library", "next_page_token": "token"},
            TOKEN_ERROR.format("next_page_token", "q"),
        ),
        (
            {"engine": "meta_ad_library", "next_page_token": "token"},
            TOKEN_ERROR.format("next_page_token", "q"),
        ),
        (
            {
                "engine": "google_play_product",
                "product_id": "com.example.app",
                "next_page_token": "token",
            },
            TOKEN_ERROR.format("next_page_token", "store"),
        ),
        # A multi-city search describes its flights in multi_city_json, even when
        # it also has a token.
        (
            {"engine": "google_flights", "type": 3},
            MULTI_CITY_ERROR.format("google_flights"),
        ),
        (
            {"engine": "google_flights", "type": 3, "departure_token": "token"},
            MULTI_CITY_ERROR.format("google_flights"),
        ),
        (
            {"engine": "google_flights", "type": 3, "booking_token": "token"},
            MULTI_CITY_ERROR.format("google_flights"),
        ),
        (
            {"engine": "naver_flights", "type": "3"},
            MULTI_CITY_ERROR.format("naver_flights"),
        ),
        # Without type 3, multi_city_json doesn't replace the route.
        (
            {"engine": "google_flights", "multi_city_json": GOOGLE_MULTI_CITY},
            TYPE_3_ERROR.format(ROUND_TRIP),
        ),
        (
            {
                "engine": "google_flights",
                "multi_city_json": GOOGLE_MULTI_CITY,
                "departure_token": "token",
            },
            TYPE_3_ERROR.format(ROUND_TRIP),
        ),
        (
            {
                "engine": "naver_flights",
                "type": 2,
                "multi_city_json": NAVER_MULTI_CITY,
            },
            TYPE_3_ERROR.format(ONE_WAY),
        ),
    ],
)
async def test_searches_only_the_model_can_complete_never_show_a_form(
    upstream, mode, params, error
):
    prompts = []

    async def answer(message, response_type, params, context):
        prompts.append(params.requested_schema)
        return ElicitResult(action="cancel")

    async with Client(mcp, mode=mode, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp("search", {"params": params})
    assert result.is_error
    assert result.content[0].text == error
    assert not prompts and not upstream


@pytest.mark.parametrize(
    "original,answers",
    [
        (
            {
                "engine": "google_hotels",
                "q": "Bali resorts",
                "adults": 4,
                "children": 0,
                "currency": "GBP",
            },
            {"check_in_date": "2030-10-01", "check_out_date": "2030-10-08"},
        ),
        (
            {
                "engine": "google_hotels",
                "property_token": "property",
                "check_in_date": "2030-10-01",
            },
            {"check_out_date": "2030-10-08"},
        ),
        (
            {
                "engine": "google_hotels",
                "check_in_date": "2030-10-01",
                "check_out_date": "2030-10-08",
            },
            {"q": "Bali resorts"},
        ),
        (
            {
                "engine": "google_maps_directions",
                "start_coords": "30.19,-97.66",
                "travel_mode": 0,
            },
            {"end_addr": "Austin city hall"},
        ),
        (
            {"engine": "google_maps_directions", "end_data_id": "place"},
            {"start_addr": "Austin airport"},
        ),
        (
            {"engine": "google_maps_directions"},
            {"start_addr": "Austin airport", "end_addr": "Austin city hall"},
        ),
        ({"engine": "youtube"}, {"search_query": "coffee"}),
        ({"engine": "youtube_music", "next_page_token": "  "}, {"q": "coffee"}),
        ({"engine": "amazon"}, {"k": "coffee"}),
        ({"engine": "amazon_fresh", "node": "16318981"}, {"delivery_zip": "10001"}),
        (
            {"engine": "apple_maps", "query": "coffee"},
            {"location": "Austin, Texas, United States"},
        ),
        (
            {"engine": "google_play_product", "product_id": "com.example.app"},
            {"store": "apps"},
        ),
        (
            {"engine": "eventbrite", "q": "jazz", "online": False},
            {"location": "Austin, Texas, United States"},
        ),
        # SerpApi doesn't read a padded value as true.
        (
            {"engine": "eventbrite", "online": " true "},
            {"location": "Austin, Texas, United States"},
        ),
        (
            {"engine": "facebook_marketplace"},
            {"q": "sofa", "location": "Austin, Texas, United States"},
        ),
        (
            {"engine": "facebook_marketplace", "category": "electronics", "lat": 30.27},
            {"lon": -97.74},
        ),
        (
            {
                "engine": "facebook_marketplace",
                "category": "electronics",
                "lon": -97.74,
            },
            {"lat": 30.27},
        ),
        # Longitude 0 is a value, not a blank.
        ({"engine": "facebook_marketplace", "q": "sofa", "lon": 0}, {"lat": 51.48}),
        # Sorting doesn't stand in for q.
        ({"engine": "google_patents", "sort": "new"}, {"q": "coffee"}),
        # LinkedIn's filter pairs work only as a whole, so half a pair asks for
        # the other half, even alongside q.
        (
            {"engine": "linkedin_ad_library", "end_date": "2026-12-01"},
            {"start_date": "2026-11-01"},
        ),
        (
            {"engine": "linkedin_ad_library", "start_date": "2026-11-01"},
            {"end_date": "2026-12-01"},
        ),
        (
            {
                "engine": "linkedin_ad_library",
                "q": "coffee",
                "start_date": "2026-11-01",
            },
            {"end_date": "2026-12-01"},
        ),
        (
            {"engine": "linkedin_ad_library", "impressions_min": 1000},
            {"impressions_max": 10000},
        ),
        (
            {"engine": "linkedin_ad_library", "impressions_max": 10000},
            {"impressions_min": 1000},
        ),
        # A period replaces the date pair only, and a blank period replaces nothing.
        (
            {
                "engine": "linkedin_ad_library",
                "period": "last_30_days",
                "impressions_min": 1000,
            },
            {"impressions_max": 10000},
        ),
        (
            {"engine": "linkedin_ad_library", "period": "", "end_date": "2026-12-01"},
            {"start_date": "2026-11-01"},
        ),
        # A blank zpid doesn't stand in for the address.
        (
            {"engine": "zillow_property", "zpid": ""},
            {"address": "160-11 24th Ave, Flushing, NY 11357"},
        ),
        (
            {
                "engine": "expedia_flights",
                "departure_id": "JFK",
                "arrival_id": "LAX",
                "outbound_date": "2030-10-01",
            },
            {"return_date": "2030-10-08"},
        ),
        # A blank or null type means SerpApi's default, a round trip.
        (
            {"engine": "expedia_flights", "type": ""},
            {
                "departure_id": "JFK",
                "arrival_id": "LAX",
                "outbound_date": "2030-10-01",
                "return_date": "2030-10-08",
            },
        ),
        (
            {"engine": "expedia_flights", "type": None},
            {
                "departure_id": "JFK",
                "arrival_id": "LAX",
                "outbound_date": "2030-10-01",
                "return_date": "2030-10-08",
            },
        ),
        (
            {"engine": "naver_flights"},
            {
                "departure_id": "ICN",
                "arrival_id": "NRT",
                "outbound_date": "2030-10-01",
                "return_date": "2030-10-08",
            },
        ),
        (
            {"engine": "naver_flights", "type": ""},
            {
                "departure_id": "ICN",
                "arrival_id": "NRT",
                "outbound_date": "2030-10-01",
                "return_date": "2030-10-08",
            },
        ),
        (
            {"engine": "naver_flights", "type": 2, "arrival_id": "NRT"},
            {"departure_id": "ICN", "outbound_date": "2030-10-01"},
        ),
        # A blank token or flight list is not there, so the person is asked.
        (
            {
                "engine": "google_flights",
                "type": 2,
                "departure_id": "LHR",
                "arrival_id": "NRT",
                "departure_token": " ",
                "multi_city_json": "",
            },
            {"outbound_date": "2030-10-01"},
        ),
        ({"engine": "meta_ad_library", "next_page_token": ""}, {"q": "nike"}),
        ({"engine": "yelp", "find_desc": "coffee"}, {"find_loc": "Austin, TX"}),
        ({"engine": "google_sports", "kgmid": "/m/123"}, {"sp": "ft", "type": "team"}),
        ({"engine": "google_maps"}, {"q": "coffee"}),
        ({"engine": "google_maps", "type": "search"}, {"q": "coffee"}),
        (
            {"engine": "google_maps", "type": "search", "data": "!1s0xabc:0xdef"},
            {"q": "coffee"},
        ),
        ({"engine": "google_maps", "type": "place"}, {"data": "place data"}),
        ({}, {"q": "coffee"}),
    ],
)
async def test_guided_search_uses_engine_requirements_and_preserves_arguments(
    upstream, original, answers
):
    prompts = []
    original_copy = dict(original)

    async def answer(message, response_type, params, context):
        prompts.append(params.requested_schema)
        assert set(params.requested_schema["required"]) == set(answers)
        assert not upstream
        assert "TEST_KEY" not in json.dumps(params.requested_schema)
        return ElicitResult(
            action="accept",
            content={
                **original,
                "api_key": "UNTRUSTED",
                "engine": "google",
                "output": "md",
                **answers,
            },
        )

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp("search", {"params": original})
    assert not result.is_error
    assert len(prompts) == 1
    assert original == original_copy
    assert upstream == [
        {"engine": "google_light", **original, **answers, "api_key": "TEST_KEY"}
    ]


@pytest.mark.parametrize(
    "date_value", ["2030-09-30", "2030-10-01", "2030-02-30", "20301008", 20301008]
)
@pytest.mark.parametrize("via_form", [True, False])
@pytest.mark.parametrize(
    "lookup",
    [{"q": "Bali resorts"}, {"property_token": "property"}],
    ids=["query", "token"],
)
async def test_invalid_hotel_dates_never_search(upstream, date_value, via_form, lookup):
    original = {"engine": "google_hotels", "check_in_date": "2030-10-01", **lookup}

    async def answer(*args):
        return ElicitResult(action="accept", content={"check_out_date": date_value})

    if not via_form:
        original["check_out_date"] = date_value
    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp("search", {"params": original})
    assert result.is_error
    assert "check_out_date" in result.content[0].text
    assert not upstream


@pytest.mark.parametrize("answers", [{}, {"sp": "invented"}, {"sp": 0}])
async def test_missing_or_invalid_catalog_answers_never_search(upstream, answers):
    async def answer(*args):
        return ElicitResult(action="accept", content=answers)

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp(
            "search",
            {"params": {"engine": "google_sports", "kgmid": "/m/123", "type": "team"}},
        )
    assert result.is_error and not upstream


async def test_newly_required_fields_are_checked_after_answer(upstream):
    async def answer(*args):
        return ElicitResult(
            action="accept", content={"type": "place", "data": "unsolicited"}
        )

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp(
            "search", {"params": {"engine": "google_maps", "type": ""}}
        )
    assert result.is_error
    assert "parameters: data" in result.content[0].text
    assert not upstream


async def test_new_catalog_engine_needs_no_mcp_handler_changes(
    monkeypatch, tmp_path, upstream
):
    metadata = {
        "params": {
            "query": {"required": True},
            "count": {"required": True, "type": "number"},
            "enabled": {"required": True, "type": "boolean"},
            "choice": {
                "required": True,
                "type": "select",
                "options": [["a", "Choice A"], ["b", "Choice B"]],
            },
            "limit": {"required": True, "type": "number", "default": 10},
            "api_key": {"required": True},
            "engine": {"required": True},
            "output": {"required": True},
        },
        "common_params": {"api_key": {"required": True}},
    }
    write_catalog(tmp_path, {"example": metadata})
    monkeypatch.setattr(engine_catalog, "ENGINES_DIR", tmp_path)
    responses = {"count": 0, "enabled": False, "choice": "b"}

    async def answer(message, response_type, params, context):
        assert params.requested_schema["required"] == list(responses)
        assert params.requested_schema["properties"]["choice"]["enum"] == ["a", "b"]
        return ElicitResult(action="accept", content=responses)

    async with Client(mcp, elicitation_handler=answer) as client:
        result = await client.call_tool_mcp(
            "search", {"params": {"engine": "example", "query": "x"}}
        )
    assert not result.is_error
    assert upstream == [
        {"engine": "example", "query": "x", **responses, "api_key": "TEST_KEY"}
    ]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_engine_completion_matches_catalog_and_handles_unknown_references(mode):
    ref = ResourceTemplateReference(
        type="ref/resource", uri="serpapi://engines/{engine_name}"
    )
    engines = sorted(path.stem for path in engine_catalog.ENGINES_DIR.glob("*.json"))
    async with Client(mcp, mode=mode) as client:
        assert client.server_capabilities.completions is not None
        for prefix in ("google_f", "google_flights", "does_not_exist", ""):
            result = await client.complete(
                ref=ref, argument={"name": "engine_name", "value": prefix}
            )
            expected = [engine for engine in engines if engine.startswith(prefix)]
            assert result.values == expected[:100]
            if len(expected) > 100:
                assert result.has_more and result.total == len(expected)
        for uri, name in (
            (ref.uri, "q"),
            ("serpapi://other/{engine_name}", "engine_name"),
        ):
            result = await client.complete(
                ref=ResourceTemplateReference(type="ref/resource", uri=uri),
                argument={"name": name, "value": "google"},
            )
            assert result.values == []


@pytest.mark.parametrize("auth", ["bearer", "path"])
@pytest.mark.parametrize(
    "complete_params,missing_name",
    [
        (FLIGHT_PARAMS, "outbound_date"),
        (HOTEL_PARAMS, "check_out_date"),
        (
            {
                "engine": "google_maps_directions",
                "start_addr": "Austin airport",
                "end_addr": "Austin city hall",
            },
            "end_addr",
        ),
    ],
)
async def test_search_continuation_runs_on_another_http_replica(
    upstream, auth, complete_params, missing_name
):
    replicas = [FastMCP("Search replica"), FastMCP("Search replica")]
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/call",
        "Mcp-Name": "search",
    }
    path = "/HTTP_KEY/mcp" if auth == "path" else "/mcp"
    if auth == "bearer":
        headers["Authorization"] = "Bearer HTTP_KEY"
    params = {
        "name": "search",
        "arguments": {
            "params": {k: v for k, v in complete_params.items() if k != missing_name}
        },
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
        },
    }
    async with AsyncExitStack() as stack:
        clients = []
        for replica in replicas:
            replica.add_tool(await mcp.get_tool("search"))
            app = replica.http_app(
                middleware=[Middleware(ApiKeyMiddleware)],
                stateless_http=True,
                json_response=True,
            )
            await stack.enter_async_context(app.router.lifespan_context(app))
            clients.append(
                await stack.enter_async_context(
                    httpx2.AsyncClient(
                        transport=httpx2.ASGITransport(app=app),
                        base_url="http://test",
                        headers=headers,
                    )
                )
            )
        first = await clients[0].post(
            path,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
        )
        assert first.status_code == 200
        prompt = first.json()["result"]
        assert prompt.get("resultType") == "input_required", prompt
        assert not prompt.get("requestState")
        assert "HTTP_KEY" not in first.text
        assert not upstream
        params["inputResponses"] = {
            "search_details": {
                "action": "accept",
                "content": {missing_name: complete_params[missing_name]},
            }
        }
        second = await clients[1].post(
            path,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params},
        )
    assert second.status_code == 200
    result = second.json()["result"]
    assert not result.get("isError", False)
    assert result["structuredContent"] == {"result": result["content"][0]["text"]}
    assert json.loads(result["structuredContent"]["result"]) == {
        "best_flights": [{"price": 400}]
    }
    assert len(upstream) == 1
    assert upstream[0]["api_key"] == "HTTP_KEY"


async def test_upstream_call_runs_off_the_event_loop(monkeypatch):
    """A slow SerpApi call must not block the server's event loop."""
    monkeypatch.setenv("SERPAPI_API_KEY", "TEST_KEY")
    ran_on_loop = []

    def search(params):
        try:
            asyncio.get_running_loop()
            ran_on_loop.append(True)
        except RuntimeError:
            ran_on_loop.append(False)
        return SerpResults({"organic_results": []}, client=None)

    monkeypatch.setattr(tools.serpapi, "search", search)

    async with Client(mcp) as client:
        await client.call_tool("search", {"params": {"q": "coffee"}})

    assert ran_on_loop == [False]
