# Contributing

Thank you for helping improve Logitech Sync MCP. The server is deliberately read-only and uses
synthetic fixtures for development and tests.

## Prerequisites

- Python 3.12 or newer
- [`uv`](https://docs.astral.sh/uv/)

Use `uv` for all Python dependency and environment operations. Do not install project
dependencies with `pip`.

## Set up the project

```bash
git clone https://github.com/bouchecousue/logitech-sync-mcp.git
cd logitech-sync-mcp
uv sync --locked --all-groups --no-editable
```

Unit tests do not require a Logitech organization ID, a certificate, or network access. Create a
local `.env` only when you need to run the server against an authorized organization:

```bash
cp .env.example .env
```

Populate the local file with your own values. Never commit it or any certificate/private-key
material.

## Run the server

```bash
uv run --no-editable python run_server.py
```

For offline development, set `LOGITECH_SYNC_FIXTURE_FILE` to an absolute path to a sanitized JSON
fixture such as `tests/fixtures/places.json`.

## Run the checks

```bash
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest -m "not live"
uv run --no-sync python -m compileall -q src run_server.py
```

To apply formatting:

```bash
uv run --no-sync ruff format .
```

Live tests are intentionally skipped by default because they require mTLS, contact the Logitech
Sync API, and consume quota. Run them only with explicit authorization for the current task:

```bash
LOGITECH_SYNC_RUN_LIVE=1 uv run --no-sync pytest -m live
```

Never enable live tests in CI or include real API responses in test fixtures.

## Make a change

- Keep MCP tool inputs flat, strict, and task-oriented.
- Preserve the read-only API boundary and accurate tool annotations.
- Add focused unit or MCP contract tests for changed behavior.
- Use sanitized synthetic examples and fixtures.
- Update the English README, architecture notes, and evaluations when public behavior changes.
- Run all non-live checks before opening a pull request.

Pull requests should explain the user-visible change, its security implications, and how it was
tested. Keep unrelated changes in separate pull requests.
