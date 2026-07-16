# Getting started

This guide installs the read-only Logitech Sync MCP server, verifies its mTLS connection, and
connects it to Codex. The server exposes inventory, health, occupancy, environment, coverage, and
network information from the Logitech Sync Cloud API. It does not modify Logitech Sync resources.

## Prerequisites

- Python 3.12 or later (UV can install it for you)
- [UV](https://docs.astral.sh/uv/)
- A Logitech Select, Essential, or Sync Plus plan that includes Sync Cloud API access
- A Logitech-issued PEM client certificate and its matching PEM private key
- The organization ID shown in Logitech Sync Portal under **Settings > Sync Cloud API**
- Optional: Node.js and npm if you want to use MCP Inspector

Treat the certificate, private key, and organization ID as deployment credentials. Obtain them
through your organization's Logitech Sync administration workflow; they are not included in this
repository.

## 1. Clone and prepare the project

```bash
git clone https://github.com/bouchecousue/logitech-sync-mcp.git
cd logitech-sync-mcp
export LOGITECH_SYNC_MCP_DIR="$(pwd -P)"
uv python install 3.12
```

`LOGITECH_SYNC_MCP_DIR` is used by later commands in this shell. If you open a new terminal, enter
the repository and export it again.

## 2. Install the mTLS certificate

Create this local-only layout:

```text
client-certificate/
├── certificate.pem
└── privateKey.pem
```

Copy the Logitech-issued files into place, then restrict their permissions:

```bash
mkdir -p client-certificate
cp /path/to/logitech-client-certificate.pem client-certificate/certificate.pem
cp /path/to/logitech-private-key.pem client-certificate/privateKey.pem
chmod 700 client-certificate
chmod 644 client-certificate/certificate.pem
chmod 600 client-certificate/privateKey.pem
```

The server deliberately refuses to use a private key that is readable by the group or other
users on POSIX systems.

You can confirm that the certificate and key match without displaying the private key:

```bash
openssl x509 -in client-certificate/certificate.pem -pubkey -noout | openssl sha256
openssl pkey -in client-certificate/privateKey.pem -pubout | openssl sha256
```

The two SHA-256 values must be identical. You can also inspect the certificate's validity dates:

```bash
openssl x509 -in client-certificate/certificate.pem -noout -subject -issuer -dates
```

## 3. Configure the environment

Create a local configuration file and protect it:

```bash
cp .env.example .env
chmod 600 .env
```

Open `.env` in your editor and replace the placeholders. Use absolute certificate paths so the
configuration works regardless of how the MCP client starts the process:

```dotenv
LOGITECH_SYNC_ORG_ID=YOUR_LOGITECH_SYNC_ORG_ID
LOGITECH_SYNC_API_BASE_URL=https://api.sync.logitech.com/v1
LOGITECH_SYNC_CERT_FILE=/absolute/path/to/logitech-sync-mcp/client-certificate/certificate.pem
LOGITECH_SYNC_KEY_FILE=/absolute/path/to/logitech-sync-mcp/client-certificate/privateKey.pem
```

Do not infer the organization ID from the certificate subject. Copy it separately from Logitech
Sync Portal.

## 4. Install dependencies

```bash
uv sync --all-groups --no-editable
```

The lockfile keeps the dependency set reproducible. Re-run this command after pulling changes to
`pyproject.toml` or `uv.lock`.

## 5. Run the opt-in live smoke test

The live test makes exactly one minimal, read-only API request. It is disabled during normal test
runs so CI and local development do not consume the Logitech quota unexpectedly.

```bash
LOGITECH_SYNC_RUN_LIVE=1 uv run --no-editable pytest -m live tests/test_live.py
```

A passing result verifies the local configuration, certificate/key pair, TLS handshake,
organization access, and response parsing. Do not add `LOGITECH_SYNC_RUN_LIVE=1` to shared CI
unless consuming live quota is intentional.

## 6. Run the MCP server

```bash
uv run --no-editable python run_server.py
```

The server uses MCP over standard input/output. It is normal for this command to stay open without
printing an application prompt: an MCP client is expected to communicate with it over stdin and
stdout. Press `Ctrl-C` to stop it.

## 7. Add the server to Codex

From the repository root, register a global stdio server without copying secrets into the Codex
configuration:

```bash
export LOGITECH_SYNC_MCP_DIR="$(pwd -P)"
codex mcp add logitech-sync -- \
  uv --directory "$LOGITECH_SYNC_MCP_DIR" run --no-editable python \
  "$LOGITECH_SYNC_MCP_DIR/run_server.py"
codex mcp get logitech-sync
```

The `--directory` option makes `.env` load from the repository. Restart Codex if the server does
not appear in an already-open task. To replace an existing registration, remove it first with
`codex mcp remove logitech-sync`, then run the add command again.

Start with the `logitech_sync_check_connection` tool. It consumes one minimal API request and
confirms whether live mTLS access works.

## Use MCP Inspector

MCP Inspector provides an interactive development interface for listing and calling the tools:

```bash
uv run --no-editable mcp dev src/logitech_sync_mcp/server.py
```

Run this from the repository root so `.env` is found. The command may ask npm to obtain the
Inspector package. Keep the Inspector bound to a trusted local interface and stop it when you are
finished; its tool results can contain real inventory data.

## Work offline with the fixture

The versioned fixture exercises the MCP without reading the certificate or contacting Logitech.
It is suitable for development, demonstrations, and deterministic evaluations:

```bash
export LOGITECH_SYNC_MCP_DIR="$(pwd -P)"
LOGITECH_SYNC_FIXTURE_FILE="$LOGITECH_SYNC_MCP_DIR/tests/fixtures/places.json" \
  uv run --no-editable python run_server.py
```

Use the same environment variable with Inspector:

```bash
LOGITECH_SYNC_FIXTURE_FILE="$LOGITECH_SYNC_MCP_DIR/tests/fixtures/places.json" \
  uv run --no-editable mcp dev src/logitech_sync_mcp/server.py
```

Fixture mode is reported explicitly by `logitech_sync_check_connection`; it does not prove that
the live certificate or organization access is valid.

## Troubleshooting

### HTTP 400

- Copy the organization ID again from **Settings > Sync Cloud API**; do not use the certificate's
  common name as a substitute.
- Keep `LOGITECH_SYNC_API_BASE_URL` at `https://api.sync.logitech.com/v1` unless Logitech has
  explicitly supplied another endpoint.
- If a specific tool fails, retry with its default projection and a small page size to identify an
  invalid filter or projection.

### HTTP 403

- Confirm that the organization has a Select, Essential, or Sync Plus plan with API access.
- Confirm that the certificate was issued for the same organization ID and has not been revoked.
- Check the certificate validity dates with the OpenSSL command above.
- Ask a Logitech Sync administrator to verify API access if the local credentials are correct.

### HTTP 429

The API documents a daily quota and rate limits. The client serializes requests, caches pages, uses
bounded retries, and honors `Retry-After`. If the requested delay is longer than the safe retry
window, the tool stops and tells you how long to wait instead of retrying early. Wait for the
reported period, reduce page scans, and avoid running live smoke tests repeatedly.

### TLS or certificate errors

- Verify that both files are PEM encoded and that their public-key hashes match.
- Ensure the private key is `0600` and its directory is not accessible to untrusted users.
- Check for an expired or not-yet-valid certificate.
- Confirm that each path in `.env` is absolute and points to a regular file.
- For a private corporate CA, set `LOGITECH_SYNC_CA_FILE` to its trusted CA bundle. Do not disable
  server-certificate verification.
- Proxy environment variables are ignored by default. Enable `LOGITECH_SYNC_TRUST_ENV=true` only
  when a trusted proxy is required and its behavior is understood.

### Configuration changes are not visible

The environment is loaded when the MCP process starts. Restart Inspector or Codex after editing
`.env`. If dependencies changed, run `uv sync --all-groups --no-editable` again first.

## Security checklist

- Never commit `.env`, `client-certificate/`, private keys, PKCS#12 files, or live API output.
- Keep `.env.example` limited to placeholders and non-secret defaults.
- Before publishing a branch, confirm sensitive files are ignored and untracked:

  ```bash
  git check-ignore -v .env client-certificate/privateKey.pem client-certificate/certificate.pem
  git ls-files '.env' 'client-certificate/**' '*.key' '*.p12' '*.pfx'
  ```

  The first command should identify `.gitignore` rules. The second command should print nothing.
- Do not pass certificate contents, private keys, or the organization ID as MCP tool arguments.
- Keep the default HTTPS API URL, TLS verification, and redirect protection enabled.
- Treat tool output as potentially sensitive inventory data and share it only with authorized
  users.
- If a credential is ever committed or exposed, revoke and replace it. Removing it from the latest
  commit is not sufficient because Git history may retain it.
