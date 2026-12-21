# <img src="https://user-images.githubusercontent.com/307597/154772945-1b7dba5f-21cf-41d0-bb2e-65b6eff4aaaf.png" width="30" height="30"/> SerpApi MCP Server

A Model Context Protocol (MCP) server implementation that integrates with [SerpApi](https://serpapi.com) for comprehensive search engine results and data extraction.

[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://www.python.org/downloads/)
[![MIT License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Install in VS Code](https://img.shields.io/badge/Install%20in-VS%20Code-blue?logo=visualstudiocode)](https://insiders.vscode.dev/redirect/mcp/install?name=serpapi-mcp&config=%7B%22type%22%3A%22http%22%2C%22url%22%3A%22https%3A%2F%2Fmcp.serpapi.com%2Fmcp%22%2C%22headers%22%3A%7B%22Authorization%22%3A%22Bearer%20YOUR_SERPAPI_API_KEY%22%7D%7D)
[![Install in Cursor](https://img.shields.io/badge/Install%20in-Cursor-blue?logo=cursor)](https://cursor.com/en-US/install-mcp?name=serpapi-mcp&config=eyJ0eXBlIjoiaHR0cCIsInVybCI6Imh0dHBzOi8vbWNwLnNlcnBhcGkuY29tL21jcCIsImhlYWRlcnMiOnsiQXV0aG9yaXphdGlvbiI6IkJlYXJlciBZT1VSX1NFUlBBUElfQVBJX0tFWSJ9fQ==)

## Install

Add the hosted server to Claude Code, Cursor, VS Code, Codex, Copilot CLI, Gemini CLI, Grok Build, Zed, OpenCode, Hermes and [13+ more agents](https://github.com/neon-solutions/add-mcp#supported-agents) with [add-mcp](https://github.com/neon-solutions/add-mcp):

```bash
npx add-mcp https://mcp.serpapi.com/mcp --header 'Authorization: Bearer ${SERPAPI_API_KEY}' --name SerpApi
```

[Get your API key](https://serpapi.com/manage-api-key) from SerpApi and enter it when the command asks for it.

## Features

- **Multi-Engine Search**: Google, Bing, Yahoo, DuckDuckGo, YouTube, eBay, and [more](https://serpapi.com/search-engine-apis)
- **Engine Resources**: Per-engine parameter schemas available via MCP resources (see Search Tool)
- **Real-time Weather Data**: Location-based weather with forecasts via search queries
- **Stock Market Data**: Company financials and market data through search integration
- **Dynamic Result Processing**: Automatically detects and formats different result types
- **Flexible Response Modes**: Complete or compact JSON responses
- **JSON Responses (default)**: Structured JSON output with complete or compact modes
- **Markdown Responses**: Cut token usage by 50% on average and by more than 90% for APIs with complex nested JSON.
- **Interactive UI (MCP Apps)**: Opt-in `search_table` and `search_dashboard` tools that render results as an interactive UI in supporting hosts
- **Claude Desktop Extension**: One-click local install from an [MCP Bundle](https://github.com/modelcontextprotocol/mcpb) (`.mcpb`), see below

## Quick start

SerpApi MCP Server is available as a hosted service at [mcp.serpapi.com](https://mcp.serpapi.com). In order to connect to it, you need to provide an API key. You can find your API key on your [SerpApi dashboard](https://serpapi.com/dashboard).

You can configure Claude Desktop to use the hosted server:

```json
{
  "mcpServers": {
    "serpapi": {
      "type": "http",
      "url": "https://mcp.serpapi.com/YOUR_SERPAPI_API_KEY/mcp"
    }
  }
}
```

You can also add the hosted server to these MCP clients:

**OpenClaw**
```bash
openclaw mcp add serpapi --url https://mcp.serpapi.com/YOUR_SERPAPI_API_KEY/mcp --transport streamable-http
```

**Claude Code**
```bash
claude mcp add --transport http serpapi https://mcp.serpapi.com/mcp --header "Authorization: Bearer YOUR_SERPAPI_API_KEY"
```

**Hermes**
```bash
hermes mcp add serpapi --url https://mcp.serpapi.com/YOUR_SERPAPI_API_KEY/mcp
```

**Codex** (reads the key from `SERPAPI_API_KEY` in your shell)
```bash
codex mcp add serpapi --url https://mcp.serpapi.com/mcp --bearer-token-env-var SERPAPI_API_KEY
```

### Self-hosting
```bash
git clone https://github.com/serpapi/serpapi-mcp.git
cd serpapi-mcp
uv sync && uv run src/server.py
```

Configure Claude Desktop:
```json
{
  "mcpServers": {
    "serpapi": {
      "type": "http",
      "url": "http://localhost:8000/YOUR_SERPAPI_API_KEY/mcp"
    }
  }
}
```

Get your API key: [serpapi.com/manage-api-key](https://serpapi.com/manage-api-key)

### Claude Desktop Extension (MCP bundle)

For a local, one-click install, download the `.mcpb` bundle from the [latest release](https://github.com/serpapi/serpapi-mcp/releases/latest) and open it with Claude Desktop (or drop it onto **Settings → Extensions**). Claude Desktop asks for your SerpApi API key during install, stores it as a sensitive setting, and runs the server locally over stdio. It provisions Python and dependencies with uv at install time. The same bundle works on macOS, Windows and Linux.

The same stdio entry point works with any local MCP host that launches servers as a subprocess:

```json
{
  "mcpServers": {
    "serpapi": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/serpapi-mcp", "--frozen", "--no-dev", "src/stdio.py"],
      "env": { "SERPAPI_API_KEY": "YOUR_SERPAPI_API_KEY" }
    }
  }
}
```

## Authentication

Two methods are supported:
- **Header-based**: `Authorization: Bearer YOUR_API_KEY` (recommended: the key stays out of URLs and logs)
- **Path-based**: `/YOUR_API_KEY/mcp`, for clients that cannot set headers

**Examples:**
```bash
# Header-based
curl "https://mcp.serpapi.com/mcp" -H "Authorization: Bearer your_key" -d '...'

# Path-based
curl "https://mcp.serpapi.com/your_key/mcp" -d '...'
```

No key is needed to connect, list tools or read resources. `search` and the App tools need one and return an error without it.

## Search tool

The MCP server has one main search tool that supports all SerpApi engines and result types. You can find all available parameters on the [SerpApi API reference](https://serpapi.com/search-api).
Engine parameter schemas are also exposed as MCP resources: `serpapi://engines` (index) and `serpapi://engines/<engine>`. Each engine schema describes the engine's parameters, with their options and whether they are required. Where the SerpApi Playground lists a default, the schema gives it as `default`: the value SerpApi uses when you leave the parameter out. The schemas give no default for `engine` and mark it required, because this server uses `google_light` when a call leaves it out.
Clients that support [argument completion](https://gofastmcp.com/servers/completions) can request engine-name suggestions for `serpapi://engines/{engine_name}`. For example, the prefix `google_f` suggests matching engine identifiers. This completes the resource URI parameter, not arbitrary search queries.

The parameters you can provide are specific for each API engine. Some sample parameters are provided below:

- `params.q` (required): Search query
- `params.engine`: Search engine (default: "google_light") 
- `params.location`: Geographic filter
- `params.output`: Response format; omit for JSON (default), or set to `"md"` for Markdown
- `mode`: Response mode; `"compact"` removes metadata from JSON, while Markdown is returned unchanged
- ...see other parameters on the [SerpApi API reference](https://serpapi.com/search-api)

**Examples:**

```json
{"name": "search", "arguments": {"params": {"q": "coffee shops", "location": "Austin, TX"}}}
{"name": "search", "arguments": {"params": {"q": "weather in London"}}}
{"name": "search", "arguments": {"params": {"q": "AAPL stock"}}}
{"name": "search", "arguments": {"params": {"q": "news"}, "mode": "compact"}}
{"name": "search", "arguments": {"params": {"q": "detailed search"}, "mode": "complete"}}
{"name": "search", "arguments": {"params": {"q": "news", "output": "md"}}}
{"name": "search", "arguments": {"params": {"engine": "amazon", "k": "mechanical keyboards", "amazon_domain": "amazon.com", "output": "md"}}}
{"name": "search", "arguments": {"params": {"engine": "google_scholar", "q": "retrieval augmented generation"}}}
{"name": "search", "arguments": {"params": {"engine": "youtube", "search_query": "how to make espresso"}}}
{"name": "search", "arguments": {"params": {"engine": "apple_app_store", "term": "habit tracker"}}}
{"name": "search", "arguments": {"params": {"engine": "ebay", "_nkw": "vintage mechanical keyboard"}}}
```

**Supported engines:** Google, Bing, Yahoo, DuckDuckGo, YouTube, eBay, and more (see `serpapi://engines`).

**Result types:** Answer boxes, organic results, news, images, shopping - automatically detected and formatted.

Search responses preserve the existing MCP `structuredContent.result` string and include the same string in text content. For JSON output, `result` contains serialized JSON; existing clients can continue parsing it with `JSON.parse(response.structuredContent.result)`. For Markdown output, it contains the unchanged Markdown. Errors and cancellations use the same wrapper. Search execution failures set `isError: true`; clients using FastMCP's high-level `call_tool()` should handle `ToolError`, or use `call_tool_mcp()` to inspect the result flag. See [MCP tool results](https://modelcontextprotocol.io/specification/2025-06-18/server/tools).

`search` uses the engine catalog and engine-specific rules to identify missing parameters. Supporting MCP 2026-07-28 clients receive a form before any search runs. Accepted answers are validated; decline or cancellation runs no search. Legacy clients and clients without form elicitation receive an error listing the missing parameters so the agent can ask in conversation. Some tokens only work with the search they came from: `departure_token`, `booking_token` and `session_token` on the flight engines, and `next_page_token` on Facebook Marketplace, Glassdoor Jobs, Google Ads Transparency Center, Google Maps Reviews, Google Play Product, LinkedIn Ad Library and Meta Ad Library. A call with such a token that leaves out the search's parameters gets an error naming them instead of a form, because the agent already has them. See [MCP input requests](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr).

- [Google Flights](https://serpapi.com/google-flights-api): departure and arrival identifiers, departure date, and a return date for round trips. Multi-city searches (`type` 3) need `multi_city_json` instead, a JSON array that the agent supplies rather than a form. A `departure_token` or `booking_token` needs the same search parameters as the search it came from. `selected_flights_json` carries its own route and dates. Dates and airport identifiers are checked.
- [Google Hotels](https://serpapi.com/google-hotels-api): supply a destination or hotel query, or use the `property_token` string from an earlier result instead of `q`. Both paths require check-in and check-out dates, with check-out after check-in. Guest counts and other optional filters keep the caller's values or the API defaults.
- [Google Maps](https://serpapi.com/google-maps-api): prefer `place_id` or `data_cid` for a place lookup without `q`. A legacy `data` link containing a place's `data_id` also works with `type=place` or with `type` omitted or blank. Coordinates alone do not identify a place. If you explicitly set `type=search` on a `data` link, supply `q`.
- [Google Maps Directions](https://serpapi.com/google-maps-directions-api): missing start and destination addresses. Coordinates or place data IDs already supplied satisfy the corresponding endpoint.
- [Google Images](https://serpapi.com/google-images-api): in live searches, a related-images link's `tbs=rimg:…` value worked without `q`, both for `google_images` and for `engine=google` in image mode (`tbm=isch` or `udm=2`). The catalog does not document this exception. Ordinary size or date filters still need `q`.
- [Google Scholar Author](https://serpapi.com/google-scholar-author-citation): use `view_op=view_citation` with the article's `citation_id` to retrieve it without repeating `author_id`.
- [Google Shopping Light](https://serpapi.com/google-shopping-light-api): pass the returned `shoprs` filter string instead of `q`, preserving any `||` separators.
- [Google Trends](https://serpapi.com/google-trends-api): pass `cat` instead of `q` for category time series, related queries, or related topics. An omitted or blank `data_type` selects the default time series. Category `0` (all categories) works for related queries and topics only. Both geographic breakdown modes still require `q`.
- [YouTube](https://serpapi.com/youtube-video-results#api-examples-filtered-results-without-search-query): a filter such as `sp=EgJAAQ%253D%253D` returns live videos without `search_query`. Pass `sp` unchanged. For pagination, repeat `search_query` if the original search used one; a page token from a queryless feed can be used on its own.
- [YouTube Music](https://serpapi.com/youtube-music-pagination): to paginate, start with `q` and a `filter`. The default `complete` JSON response includes `serpapi_pagination.next_page_token` when another page is available; `compact` JSON omits it. Pass that value as `next_page_token` with the same `filter` to continue without repeating `q`.
- Other catalog engines use their required fields, such as Yelp's `find_loc` and Amazon's `k`. Engine rules account for known defaults and alternatives, including Amazon category nodes, eBay categories, and Google Scholar citation searches.

If an answer introduces another requirement, the tool lists the remaining fields for the agent to supply in a new call. Forms support strings, numbers, booleans, and single-choice fields; unsupported complex fields receive the missing-parameter error. Unknown engines pass through to SerpApi.

## Extract tool

The `extract` tool reads web pages and returns their content as structured JSON or Markdown. You can extract a single page, discover a website's URLs, or crawl multiple pages. Find all available parameters on the [Extract API reference](https://serpapi.com/extract-api) or in the `serpapi://engines/extract` resource.

Some parameters you can provide:

- `params.url` (required): Page or website URL
- `params.mode`: Extraction mode; `"scrape"` (default) reads one page, `"map"` discovers URLs, and `"crawl"` extracts multiple pages
- `params.include_markdown`: Include the page's content as Markdown; defaults to `true` for scrape and crawl, or set to `false` to disable it
- `params.output`: Response format; defaults to `"json"` in complete mode and `"md"` in compact mode. Set it explicitly to override the format.
- `params.max_pages`: Maximum pages to crawl, including the starting page (default: 10, maximum: 100)
- `params.json_restrictor`: Choose which fields to return, such as `"markdown,error"`
- `mode`: Response mode; `"complete"` (default) returns the full response. `"compact"` defaults to native Markdown. With an explicit `params.output="json"`, single-page compact extraction keeps the top-level `markdown` field when present and retains API errors. Responses without Markdown, including results redirected to another engine, keep their data with metadata removed. Explicit `params.json_restrictor` values and `params.include_markdown=false` take precedence when using JSON. For map and crawl, compact JSON removes metadata. Markdown output is returned unchanged.

**Examples:**

```json
{"name": "extract", "arguments": {"params": {"url": "https://example.com"}}}
{"name": "extract", "arguments": {"params": {"url": "https://example.com"}, "mode": "compact"}}
{"name": "extract", "arguments": {"params": {"url": "https://example.com", "output": "md"}}}
{"name": "extract", "arguments": {"params": {"url": "https://example.com", "mode": "map"}}}
{"name": "extract", "arguments": {"params": {"url": "https://example.com", "mode": "crawl", "max_pages": 2}}}
```

For a single page's content as native Markdown, use `mode="compact"`. Add `params.output="json"` to receive JSON containing the `markdown` field instead. Complete JSON includes that field by default; crawl JSON includes it in each `pages` entry. Setting `params.output="json"` and `params.include_markdown=false` keeps the remaining structured fields without Markdown.

Crawling consumes one search credit per successfully extracted page on an uncached request. Use `params.max_pages` to limit how many pages are extracted.

## Interactive UI (MCP apps)

The `search` tool returns JSON by default. For hosts that support the [MCP Apps extension](https://modelcontextprotocol.io/seps/1865-mcp-apps-interactive-user-interfaces-for-mcp) (SEP-1865), two opt-in tools render results as an interactive UI directly in the conversation, so the bulk SERP JSON never enters the model's context window:

- `search_table`: organic results as a sortable, searchable table.
- `search_dashboard`: summary metrics, a source-breakdown chart, and a results table with a click-to-expand detail panel.

Both accept the same `params` as `search`. Hosts that don't support MCP Apps simply ignore these tools.

## Troubleshooting

- **"Missing API key"**: Include key in URL path `/{YOUR_KEY}/mcp` or header `Bearer YOUR_KEY`
- **HTTP 401**: Check that the supplied key matches the one on your [API key page](https://serpapi.com/manage-api-key).
- **HTTP 403**: The account does not have permission to make this request. Check that the account is still active.
- **HTTP 429**: If you hit the hourly throughput limit, slow down requests. If the account has run out of searches, check your remaining searches on the [dashboard](https://serpapi.com/dashboard).
- **"No results"**: Try different query or engine

## Privacy policy

- **Sent**: only the parameters the MCP host passes to a tool call. The server never sees the rest of the conversation, or files, memory or history on the host.
- **Forwarded**: each search goes to `serpapi.com` with your API key; results come back unchanged. See the [SerpApi Privacy Policy](https://serpapi.com/legal#privacy-policy) for how SerpApi handles searches and accounts.
- **Kept**: `mcp.serpapi.com` records request metrics (method, status code, duration) and stores no queries or results. A key in the URL path can appear in request logs, so prefer the header.
- **Local bundle**: the Claude Desktop extension runs on your machine, keeps the key in Claude Desktop's settings and calls `serpapi.com` directly. Nothing passes through `mcp.serpapi.com`.
- **Contact**: [privacy@serpapi.com](mailto:privacy@serpapi.com), or open an [issue](https://github.com/serpapi/serpapi-mcp/issues).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, schema refresh commands, testing, Docker and MCP Bundle builds, and releases.

## License

MIT License - see [LICENSE](LICENSE) file for details.
