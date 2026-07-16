# Security policy

## Supported versions

Security fixes are provided for the current `0.1.x` release line.

| Version | Supported |
| --- | --- |
| 0.1.x | Yes |
| Earlier versions | No |

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub Security Advisories:

1. Open the repository's **Security** tab.
2. Select **Advisories** and then **Report a vulnerability**.
3. Include affected versions, impact, reproduction steps, and a minimal proof of concept when it
   is safe to do so.

Do not open a public issue or discussion for an unpatched vulnerability. Do not include live
credentials, private keys, certificates, organization IDs, or production inventory in a report.
Use sanitized placeholders and attach sensitive supporting material only inside the private
advisory.

Relevant reports include mTLS authentication bypasses, credential disclosure, unsafe MCP tool
behavior, input-validation bypasses, authorization boundary failures, and production data leaks.

## Exposed credentials

If a private key, certificate bundle, token, or populated `.env` may have been exposed:

1. Stop using the affected credential immediately.
2. Revoke or replace the Logitech Sync API certificate in the Logitech administration portal.
3. Generate a new certificate and private-key pair and update only the local, ignored `.env`.
4. Rotate any other credentials included in the same file or environment.
5. Remove the material from working trees and Git history; deletion in a later commit is not
   sufficient.
6. Review access logs and API usage, then report the incident privately through a GitHub Security
   Advisory.

Treat a private key as compromised if it was committed, pasted into a ticket or chat, logged, or
copied to an untrusted system, even if it was later deleted.
