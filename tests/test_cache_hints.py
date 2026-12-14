"""Check the MCP 2026-07-28 cache hints on discovery, list, and resource responses.

The server marks these responses public for an hour, so a shared cache, such as
an MCP gateway, may serve one copy to every account. These tests verify the wire
hints, that no response depends on the caller's API key, end-to-end shared-cache
reuse, the resource allowlist guard, and that search results and legacy protocol
versions carry no hint.
"""

import json
import re
from contextlib import asynccontextmanager

import httpx2
from mcp.client import Client
from mcp.client.caching import CacheConfig, InMemoryResponseCacheStore
from mcp.client.streamable_http import streamable_http_client
from serpapi.models import SerpResults

import src.mcp_components.tools as tools
from src.server import CACHE_TTL_SECONDS, starlette_app

MODERN = "2026-07-28"
PUBLIC_HINT = {"ttlMs": CACHE_TTL_SECONDS * 1000, "cacheScope": "public"}
LIST_METHODS = [
    "server/discover",
    "tools/list",
    "prompts/list",
    "resources/list",
    "resources/templates/list",
]


@asynccontextmanager
async def http_app():
    async with starlette_app.router.lifespan_context(starlette_app):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=starlette_app), base_url="http://test"
        ) as client:
            yield client


async def rpc(
    client, method, params=None, *, api_key=None, path="/mcp", version=MODERN
):
    """Send one JSON-RPC request over the production HTTP app and return its result.

    Pass api_key to send it as a Bearer token, or path="/{KEY}/mcp" to send it in
    the URL.
    """
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": version,
    }
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    params = dict(params or {})
    if version == MODERN:
        headers["Mcp-Method"] = method
        if method == "resources/read":
            headers["Mcp-Name"] = params["uri"]
        elif method == "tools/call":
            headers["Mcp-Name"] = params["name"]
        params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": MODERN,
            "io.modelcontextprotocol/clientInfo": {
                "name": "cache-test",
                "version": "1",
            },
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    response = await client.post(
        path,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


async def cacheable_responses(client, **auth):
    """Return every cacheable result the server produces, keyed by method or URI."""
    responses = {method: await rpc(client, method, **auth) for method in LIST_METHODS}
    uris = [resource["uri"] for resource in responses["resources/list"]["resources"]]
    for uri in uris:
        responses[uri] = await rpc(client, "resources/read", {"uri": uri}, **auth)
    index = json.loads(responses["serpapi://engines"]["contents"][0]["text"])
    for engine in index["engines"]:
        uri = f"serpapi://engines/{engine}"
        responses[uri] = await rpc(client, "resources/read", {"uri": uri}, **auth)
    return responses


async def test_static_responses_are_publicly_cacheable():
    async with http_app() as client:
        responses = await cacheable_responses(client)

    assert any(uri.startswith("ui://prefab/") for uri in responses)
    assert "serpapi://engines/google" in responses
    for request, result in responses.items():
        assert {key: result.get(key) for key in PUBLIC_HINT} == PUBLIC_HINT, request


async def test_cacheable_responses_are_identical_for_every_api_key():
    # Each way a caller can reach the server: no key, a Bearer header, or the URL.
    callers = {
        "anonymous": {},
        "bearer": {"api_key": "KEY_A"},
        "path": {"path": "/KEY_B/mcp"},
    }
    async with http_app() as client:
        responses = {
            caller: await cacheable_responses(client, **auth)
            for caller, auth in callers.items()
        }

    # Equal to the anonymous response, so no response contains or reflects a key.
    anonymous = responses.pop("anonymous")
    for caller, caller_responses in responses.items():
        assert caller_responses == anonymous, caller


async def test_search_results_carry_no_cache_hint(monkeypatch):
    monkeypatch.setattr(
        tools.serpapi,
        "search",
        lambda params: SerpResults({"organic_results": []}, client=None),
    )
    async with http_app() as client:
        result = await rpc(
            client,
            "tools/call",
            {"name": "search", "arguments": {"params": {"q": "coffee"}}},
            api_key="KEY_A",
        )

    assert result["isError"] is False
    assert not PUBLIC_HINT.keys() & result.keys()


async def test_legacy_clients_receive_no_cache_hints():
    async with http_app() as client:
        listed = await rpc(client, "tools/list", version="2025-11-25")
        read = await rpc(
            client, "resources/read", {"uri": "serpapi://engines"}, version="2025-11-25"
        )

    assert listed["tools"]
    assert read["contents"]
    assert not PUBLIC_HINT.keys() & (listed.keys() | read.keys())


async def test_new_resources_need_a_cache_review():
    """Every resource and resource template inherits the server-wide public hint.

    Never serve per-account data, such as account details or remaining credits,
    from a resource while `cache_scope="public"` is set on the server.
    """
    review = (
        "Shared caches serve this to every account for an hour. Add it here only "
        "if its content is the same for every API key."
    )
    async with http_app() as client:
        resources = await rpc(client, "resources/list")
        templates = await rpc(client, "resources/templates/list")

    # Prefab UI renderers are the same static HTML for every app tool.
    renderer = re.compile(r"ui://prefab/tool/[0-9a-f]+/renderer\.html")
    uris = {item["uri"] for item in resources["resources"]}
    assert {uri for uri in uris if not renderer.fullmatch(uri)} == {
        "serpapi://engines"
    }, review
    assert {item["uriTemplate"] for item in templates["resourceTemplates"]} == {
        "serpapi://engines/{engine_name}"
    }, review


async def test_shared_cache_reuses_metadata_across_accounts():
    """Verify a real MCP client reuses our public hints across accounts."""
    store = InMemoryResponseCacheStore()
    sent = []

    @asynccontextmanager
    async def gateway_client(key):
        async def record(request):
            sent.append((key, request.headers.get("mcp-method")))

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=starlette_app),
            headers={"Authorization": f"Bearer {key}"},
            event_hooks={"request": [record]},
        ) as http:
            cache = CacheConfig(
                store=store, partition=key, target_id="serpapi-mcp", share_public=True
            )
            async with Client(
                streamable_http_client("http://test/mcp", http_client=http),
                mode=MODERN,
                cache=cache,
            ) as client:
                yield client

    tool_listings = {}
    async with starlette_app.router.lifespan_context(starlette_app):
        for key in ("KEY_A", "KEY_B"):
            async with gateway_client(key) as client:
                tool_listings[key] = await client.list_tools()
                for engine in ("google", "google_light"):
                    read = await client.read_resource(f"serpapi://engines/{engine}")
                    assert json.loads(read.contents[0].text)["engine"] == engine

    # Account A populated the cache; Account B read tools and schemas from it.
    assert tool_listings["KEY_B"] == tool_listings["KEY_A"]
    assert {tool.name for tool in tool_listings["KEY_B"].tools} >= {"search"}
    assert [method for key, method in sent if key == "KEY_A"] == [
        "tools/list",
        "resources/read",
        "resources/read",
    ]
    assert [method for key, method in sent if key == "KEY_B"] == []
