# Architecture

## Source API

The project targets the OpenAPI 3.1 description for Logitech Sync Cloud API 0.1.4 available to
authorized administrators through Sync Portal. The vendor specification is not redistributed by
this repository. The API version used during implementation exposes one operation:

```text
GET https://api.sync.logitech.com/v1/org/{orgId}/place
```

It uses mutual TLS and is entirely read-only. The MCP server preserves that boundary: it exposes
neither mutation tools nor a generic HTTP proxy.

## Components

```text
FastMCP tools (server.py)
        │
        ├── strict Pydantic input validation and structured MCP output
workflow services (services.py)
        │
        ├── pure search and aggregation functions
LogitechSyncClient (client.py)
        │
        ├── cache, pagination, rate limiting, retries, and mTLS
Logitech Sync Cloud API
```

- `config.py` loads administrative settings and enforces private-key permissions.
- `client.py` owns the single shared HTTPX client for an MCP process lifetime.
- `models.py` defines enums, validation models, and the common result envelope.
- `services.py` performs no I/O and tolerates partial or projection-dependent API responses.
- `formatting.py` renders safe Markdown/JSON and enforces the response-size budget.
- `server.py` keeps the MCP adapters thin, documented, strict, and read-only.

## Design decisions

### MCP SDK

The project targets the stable Python SDK 1.28 line (`mcp[cli]>=1.28.1,<1.29`). The minor upper
bound is intentional: strict input enforcement compensates for FastMCP 1.28's permissive generated
argument models and is covered by protocol contract tests. Re-run those tests before upgrading.

Tools use FastMCP, typed lifespans, `ToolError`, `ToolAnnotations`, and structured output.

### Flat, strict inputs

Tool parameters appear directly in their JSON schemas. Internal Pydantic models handle cross-field
validation without imposing an artificial `{ "params": ... }` wrapper. Unexpected arguments are
rejected at runtime and every input schema publishes `additionalProperties: false`.

Outputs validate a common typed envelope (`ok`, `summary`, `data`, and `meta`). The `data` object
remains intentionally tolerant because the Logitech schema and examples diverge in several places;
tool descriptions and contract tests define each workflow's business fields.

### Tolerant API parsing

The specification and examples differ on required fields, nullability, network structures, and
peripheral fields. Workflows therefore accept partial dictionaries, require only a place ID, and
preserve unknown fields in detailed mode.

### Projection and pagination

`logitech_sync_list_places` follows exactly one native API page. Workflow tools follow continuation
cursors within caller-controlled limits and always report scan completeness. A short page is not
assumed to be final; only an absent continuation cursor ends pagination.

Workflow result lists additionally use `result_offset` and `max_results`. A non-null
`nextResultOffset` allows the caller to retrieve the next local result window with identical
filters. Context-budget truncation also updates that offset so no item is skipped silently.

Explicit device info, sensor, or warranty projections automatically promote concise place output
to detailed output rather than dropping requested fields.

### Fixture mode

`LOGITECH_SYNC_FIXTURE_FILE` replaces only the network source for tests and evaluations. It is an
administrator setting, never an MCP tool argument. Fixture mode performs no network request and
loads neither the client certificate nor its private key.

### Security boundary

Certificate paths, organization ID, API base URL, and proxy trust are server-side settings. The
model cannot override them through tool arguments. Server certificate validation is mandatory,
redirects are disabled, private-key permissions are checked, and untrusted API strings are escaped
before Markdown rendering.
