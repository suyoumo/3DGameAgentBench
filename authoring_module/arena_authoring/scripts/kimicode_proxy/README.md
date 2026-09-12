# kimicode failover proxy (vendored)

Single-file Node build of the local kimicode failover proxy, vendored from the
kimicode launcher project (claude_continue/kimicode, same author) on
2026-09-12 — including its quota-wording fix, so the rotation logic is
version-controlled with the Arena integration that depends on it.

## What it does

Owns two Kimi API keys and forwards the Kimi CLI's model requests to
`api.kimi.com/coding/v1`, injecting the currently active key. When upstream
explicitly reports quota exhaustion (HTTP 4xx with `insufficient_quota`,
"You've reached your … usage limit", `access_terminated_error`, 余额不足, …)
it marks that key exhausted, persists the state, and retries the SAME request
with the other key. Generic 429 rate limiting does not rotate. When both keys
are exhausted it answers locally with `kimicode_all_keys_exhausted`; Arena's
execution layer then waits the quota cadence, runs a state reset so both
windows are re-probed, and retries the same native ACP session.

## Files

- `keys.json` (you create this, mode 600): `{"version":1,"keys":["<key1>","<key2>"]}`
  — exactly two distinct non-empty keys; key order is preference order.
- `state.json` (created on demand): active key + per-key exhausted markers.
  Delete it or run the launcher's `kimicode reset` to clear markers.

## Run

```sh
node proxy.mjs \
  --credentials /path/keys.json \
  --state /path/state.json \
  --upstream https://api.kimi.com/coding/v1 \
  --client-token <random-local-token> \
  --host 127.0.0.1 --port 17837
```

Health check (no auth): `curl http://127.0.0.1:17837/healthz` →
`{"status":"ok","activeKey":1,"exhaustedKeys":[false,false]}`.

Point the Kimi CLI at the proxy through `~/.kimi-code/config.toml`:

```toml
[providers."managed:kimi-code"]
base_url = "http://127.0.0.1:17837/v1"
api_key = "<the same random-local-token>"   # proxy client token, not a real key
```

(`apiKey` and the provider's `oauth` sub-table are mutually exclusive — remove
one. `KIMI_API_KEY`/`KIMI_BASE_URL` environment variables do NOT affect the
managed provider; the config file is the only route. `KIMI_CODE_HOME` selects
a whole alternate config directory for one driver's processes.)

The client token only authenticates the CLI to this loopback proxy; real API
keys never appear in Arena env or traces.
