# Security Policy

REFdeck runs a local HTTP server and writes uploaded files into your projects,
so security reports are taken seriously and handled privately.

## Supported versions

Security fixes are released for the latest published version on
[PyPI](https://pypi.org/project/refdeck/). Please upgrade
(`pip install --upgrade refdeck`) before reporting, and reproduce on the latest
release or `main` if possible.

| Version | Supported |
| --- | --- |
| Latest `0.x` release | Yes |
| Older releases | No |

## Reporting a vulnerability

**Please do not open a public issue, pull request or discussion for security
problems.**

Report privately through GitHub's private vulnerability reporting:
**<https://github.com/aditya4f/REFdeck/security/advisories/new>**
(repository **Security** tab → **Report a vulnerability**).

If that form is unavailable, open a public issue titled "Security contact
request" that contains **no details** of the problem, and the maintainer will
arrange a private channel.

Include as much of the following as you can:

- affected version (`refdeck version -v`) and platform (OS, Termux, browser);
- a description of the issue and its impact;
- step-by-step reproduction, a proof of concept or a failing test;
- any suggested fix.

REFdeck is maintained on a volunteer basis. Reports are acknowledged and
investigated on a best-effort basis; you will be kept informed of progress
through the advisory. Once a fix is released, the advisory is published with
credit to the reporter unless you prefer to stay anonymous. Please allow time
for a fix to be released before any public disclosure.

## Scope

In scope, for example:

- bypassing session-token authentication or the Host/Origin/Fetch Metadata
  checks on the local server;
- reading, writing or deleting files outside the project's storage directory
  (path traversal, symlink or hard-link escapes);
- decompression bombs or resource exhaustion that bypass the documented limits;
- script injection in the web UI;
- leaking the session token or other private data to disk, logs or third
  parties.

Out of scope (documented design limits, see "Security & Privacy Model" and
"Honest Limitations" in the [README](https://github.com/aditya4f/REFdeck#security--privacy-model)):

- exposing the server beyond `127.0.0.1` yourself (reverse proxies, port
  forwarding without SSH, etc.);
- other processes or users that already have access to your user account;
- content inside uploaded PDFs (REFdeck validates PDF structure only and does
  not sanitise embedded scripts or attachments).

## Handling of secrets

- The per-session access token is random, lives only as long as the server,
  and is never written to logs. It is stored on disk only inside the
  per-project session record (owner-only `0600` file in a `0700` `sessions/`
  folder of the user config directory) so that `refdeck open` can reopen the
  page; the record is removed when the server stops.
- REFdeck makes no network requests other than serving `127.0.0.1`.
- Releases are published with PyPI Trusted Publishing (OIDC), so no
  long-lived upload tokens exist in the repository or in CI.
