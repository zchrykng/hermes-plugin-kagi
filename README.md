# Kagi for Hermes Agent

An independent, [MIT-licensed](LICENSE) Hermes backend for Kagi. It powers the built-in `web_search` and `web_extract` tools. Search returns ranked organic results and snippets; extraction returns page markdown, not an AI summary. No MCP server is required.

## Install

Use a current Hermes version with [web provider plugin support](https://hermesagent.com/docs/developer-guide/web-search-provider-plugin). Run on the Hermes backend host for the profile you want to configure:

```sh
hermes plugins install zchrykng/hermes-plugin-kagi --no-enable
hermes plugins show kagi
hermes plugins enable kagi
hermes config set web.search_backend kagi
hermes config set web.extract_backend kagi
```

Set `KAGI_API_KEY` privately in the selected profile (`hermes config env-path` shows the `.env` path). Create a key at [Kagi API Keys](https://kagi.com/api/keys) and review [API pricing](https://kagi.com/api/pricing). If you already have a manual `web/kagi` installation, avoid installing a second copy; see the [migration issue](https://github.com/zchrykng/hermes-plugin-kagi/issues/9). Reopen the CLI or restart the gateway serving the profile, then test in a fresh session. You can select Kagi for either backend independently. Restore the prior backend settings and disable the plugin to roll back.

## Behavior and privacy

- The plugin sends the query or requested URLs to Kagi’s authenticated [`POST /search`](https://kagi.com/api/docs/openapi/search) and [`POST /extract`](https://kagi.com/api/docs/openapi/extract) endpoints. Requests may incur charges; do not send sensitive data without reviewing Kagi’s API terms. The plugin does not log or persist keys or responses. Hermes may cache results or retain them in session history.
- Extract accepts HTTPS URLs and batches up to ten unique URLs per request. Input order is preserved. Missing or failed pages are reported separately, and a returned URL is never matched by list position. No summaries, deep crawl, or PDF-specific API calls.
- The plugin does not retry or follow API redirects. Hermes still applies URL safety, caching, and truncation. If failed calls must stay with Kagi, disable Hermes’s keyless rescue with `hermes config set web.keyless_rescue false` (profile-wide).
- Queries and individual URLs are capped at 8,192 UTF-8 bytes. The plugin requests uncompressed JSON and buffers at most 2 MiB for search or 8 MiB per extraction batch before decoding; it stops when a chunk would exceed the cap. It refuses compressed responses and JSON with duplicate object keys or more than 64 nested containers. One failed extraction batch does not discard other batches.
- Each HTTP request uses a 12-second per-operation I/O timeout and a 20-second elapsed response budget checked after headers and between body reads. These are not a hard wall-clock kill switch: a blocking I/O operation can run past the budget before control returns. The budget applies per request, not to the entire multi-batch extraction.

## Develop

Use Python 3.14 and a Hermes source checkout. CI pins the Hermes commit used for verification.

```sh
TEST_ROOT=$(mktemp -d)
mkdir -p "$TEST_ROOT/home" "$TEST_ROOT/tmp"
python3.14 -m venv "$TEST_ROOT/venv"
"$TEST_ROOT/venv/bin/python" -m pip install -r requirements-ci.txt
HERMES_HOME="$TEST_ROOT/home" TMPDIR="$TEST_ROOT/tmp" PYTHONPATH=/path/to/hermes-agent \
  "$TEST_ROOT/venv/bin/python" scripts/run_tests.py
hermes plugins doctor --ci .
hermes plugins validate --json .
```

Tests use synthetic responses and exercise the real Hermes registry, dispatch, and URL safety gates. They do not verify live access or billing. See the [roadmap](https://github.com/zchrykng/hermes-plugin-kagi/issues/4) for development plans and the [`archive` branch](https://github.com/zchrykng/hermes-plugin-kagi/tree/archive) for the original search-only implementation.
