# MCP evaluations

Real Logitech Sync inventory changes over time. The ten questions in `evaluation.xml` therefore use
only the versioned, synthetic `tests/fixtures/places.json` dataset modeled on the API fields used by
the server.

Example stdio harness configuration:

```text
command: uv
args: --directory /absolute/path/to/logitech-sync-mcp run --no-editable logitech-sync-mcp
env:
  LOGITECH_SYNC_ORG_ID=fixture-org
  LOGITECH_SYNC_FIXTURE_FILE=/absolute/path/to/logitech-sync-mcp/tests/fixtures/places.json
```

The questions are independent and read-only. Their expected answers were verified through a real
in-memory MCP client/server session. Fixture mode loads neither the client certificate nor its
private key and performs no network request.
