# Marx API v1 and MCP server

Marx exposes what it works out about each sitting in two ways:
- **REST API** at `/api/v1`, with CSV and XLSX exports and webhooks for the event stream (H6).
- **MCP server**, so Claude, Mistral Vibe and other assistants can ask about Parliament directly (H5).

Both count exactly like the dashboard. Every item carries a `cite` block that says where it comes from:

```json
"cite": {
  "sitting": {"id": "2026-11-18-pmqs", "title": "Prime Minister's Questions", "date": "2026-11-18", "house": "House of Commons"},
  "speaker": {"key": "andyburnham", "name": "Andy Burnham", "party": "Labour", "role": "The Prime Minister", "member_id": 1427, "side": "government"},
  "turn_id": "t_00410700", "t_start": 410.7, "t_end": 465.4, "time_uk": "12:05",
  "clip_url": "https://videoplayback.parliamentlive.tv/Player/Index/d0897357-…?in=2026-11-18T12%3A05%3A37%2B00%3A00&out=…"
}
```

`clip_url` opens the official parliamentlive.tv player at that moment, with 2 seconds of margin on each side. It is the same link the dashboard gives.

The interactive reference is at `/docs`, and the OpenAPI schema at `/openapi.json`, on any running server.

## Keys

Create keys on the server. Only a SHA-256 of each key is stored, so the full key is printed once and cannot be shown again.

```sh
uv run --no-sync python -m despatch.api keys create --name newsroom --scopes read,webhooks --rate 120
uv run --no-sync python -m despatch.api keys list
uv run --no-sync python -m despatch.api keys revoke <kid>
```

- **Sending a key.** Send it as `Authorization: Bearer marx_<kid>_<secret>`.
- **Scopes.**
  - `read` covers every GET and `/mcp`.
  - `webhooks` lets the key manage its own webhook subscriptions.
- **Rate limit.** The limit is set per key, in requests a minute, and bursts up to the same number are allowed.
  - Over the limit, the server answers `429` with `Retry-After`.
  - Every response carries `X-RateLimit-Limit` and `X-RateLimit-Remaining`.
- **Where keys live.** Keys and webhooks are kept in `_local/api/api.sqlite3`, or in `DESPATCH_API_DB` if it is set.
- **Development without a key.** With `DESPATCH_API_OPEN=1`, a request from 127.0.0.1 or ::1 that carries no key is let in. Never set it behind a reverse proxy: every request would then appear to come from localhost.

## Endpoints

| Method and path | What it returns |
|---|---|
| `GET /api/v1/sittings?since=&until=&house=` | Sittings, newest first, with how much of each has been analysed |
| `GET /api/v1/sittings/{id}` | One sitting: the official link, counts, time span and chapters |
| `GET /api/v1/sittings/{id}/turns?speaker=&q=&include_chair=` | The transcript, speech by speech |
| `GET /api/v1/sittings/{id}/claims?verdict=&speaker=&checkable_only=` | Claims with their verdict, conclusion, confidence, sources and corrections |
| `GET /api/v1/sittings/{id}/answers?quality=&speaker=&role=` | Question → answer pairs with CLARITY ratings |
| `GET /api/v1/sittings/{id}/commitments?speaker=` | Promises: what was promised, by when and how firmly |
| `GET /api/v1/sittings/{id}/positions` | Each speaker's latest stance |
| `GET /api/v1/sittings/{id}/scoreboard` | The scoreboard from the dashboard's Speakers tab |
| `GET /api/v1/sittings/{id}/speakers/{name or key}` | One speaker in the sitting |
| `GET /api/v1/sittings/{id}/briefing?v=` | The end-of-sitting briefing |
| `GET /api/v1/sittings/{id}/export/{claims,answers,commitments,scoreboard}.{csv,xlsx}` | One table as a file |
| `GET /api/v1/sittings/{id}/export/all.xlsx` | One workbook with all four tables |
| `GET /api/v1/events?since=<seq>&limit=&session=&types=` | The durable event log, read from a cursor |
| `POST/GET /api/v1/webhooks`, `GET/DELETE /api/v1/webhooks/{id}`, `GET /api/v1/webhooks/{id}/deliveries` | Webhook subscriptions and their delivery log |

**Paging and filters**
- Lists accept `limit` and `offset` and return `{total, limit, offset, items}`.
- A `speaker` filter matches a speaker key (`andyburnham`) or part of a name (`Burnham`).

**Answers**
- `quality` is one of:
  - `clear_reply` (answered)
  - `ambivalent` (partly answered)
  - `clear_non_reply` (not answered)
- `clarity_type` is the CLARITY evasion type (`General`, `Dodging`, `Deflection`, `Declining to answer`…). `clarity_label` says it in plain English.
- `role=answerer` limits `speaker` to who answered, and `role=asker` to who asked.

**Verdicts**
- A verdict is one of `supported`, `contradicted`, `misleading`, `context`, `unverified` or `checking`.
- `checking` means the check is not finished yet.
- `null` means the claim is an opinion and cannot be checked.
- `verdict=not_checkable` filters for those opinions.

**Exports**
- CSV files are UTF-8 with a byte order mark, so Excel reads accents correctly.
- Cells that look like formulas are prefixed with `'`, so a spreadsheet does not run them.
- XLSX is written with the standard library. Excel, Numbers, LibreOffice and openpyxl all open it.

### curl

```sh
KEY=marx_…   # from `keys create`
BASE=http://127.0.0.1:8080/api/v1

curl -H "Authorization: Bearer $KEY" "$BASE/sittings?limit=5"
curl -H "Authorization: Bearer $KEY" "$BASE/sittings/2026-11-18-pmqs/answers?quality=ambivalent,clear_non_reply&speaker=Burnham&role=answerer"
curl -H "Authorization: Bearer $KEY" "$BASE/sittings/2026-11-18-pmqs/claims?verdict=contradicted,misleading"
curl -H "Authorization: Bearer $KEY" -OJ "$BASE/sittings/2026-11-18-pmqs/export/all.xlsx"
curl -H "Authorization: Bearer $KEY" -OJ "$BASE/sittings/2026-11-18-pmqs/export/claims.csv"

# Follow the event log: keep next_cursor and pass it back as since
curl -H "Authorization: Bearer $KEY" "$BASE/events?since=0&limit=200&types=check,qa,commitment"
```

For a live push without polling, the dashboard's stream is `GET /live/stream?session=<id>` (SSE). Events carry the same `seq` as `/api/v1/events`.

## Webhooks

You can subscribe to raw hub events, filtered by type and by sitting.

```sh
curl -X POST "$BASE/webhooks" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"url": "https://hooks.example.com/marx", "types": ["check", "qa", "commitment"], "session": "2026-11-18-pmqs"}'
# → {"id": "wh_…", "secret": "whsec_…", …}   the secret is shown only this once
```

**The receiving URL**
- It must use `https` and must not carry credentials.
- It must resolve only to public addresses: no loopback, private, link-local, CGNAT, metadata or `.local`/`.internal` hosts.
- The address is checked again before every delivery, so a DNS record changed after you subscribe is also caught.
- Redirects are not followed.

**What each delivery contains**

Each delivery is a `POST` with this body:

```json
{"id": "dlv_…", "webhook_id": "wh_…", "seq": 1234, "type": "check", "session": "2026-11-18-pmqs",
 "created_at": "2026-11-18T12:07:31Z", "event": { …the hub event… }}
```

It carries these headers:
- `X-Marx-Signature: t=<unix>,v1=<hex>`
- `X-Marx-Event`
- `X-Marx-Delivery`
- `X-Marx-Webhook`

**Verifying the signature**

`v1` is `HMAC-SHA256(secret, "<t>.<raw body>")`. To check it, recompute it, compare in constant time, and reject a `t` more than 5 minutes old:

```python
from despatch.common.signing import verify   # or copy its 20 lines
ok = verify(secret, request_body_bytes, request.headers["X-Marx-Signature"])
```

**Retries and the delivery log**
- A 2xx answer counts as delivered.
- A 408, a 429, a 5xx or a network error is retried after 5 s, 30 s, 2 min and 10 min.
- Any other 4xx gives up straight away.
- `GET /api/v1/webhooks/{id}/deliveries` lists every attempt, with its status, error, duration and whether it was the last try.
- Retries are held in memory. After a server restart, catch up with `/api/v1/events?since=<the last seq you received>`.

## MCP server

### Tools

| Tool | What it answers |
|---|---|
| `sittings` | Which sittings exist, with their ids and official links |
| `transcript` | Speeches, filtered by speaker or by text, with paging |
| `dodges` | Questions not answered or only partly answered, with the CLARITY type. `speaker` is the person who failed to answer |
| `verdicts` | Fact-checked claims, filtered by verdict and speaker |
| `positions` | Each speaker's latest stance |
| `commitments` | Promises |
| `scoreboard` | Per-speaker numbers |
| `briefing` | The end-of-sitting briefing |
| `speaker_profile` | Everything about one speaker in a sitting |
| `search` | A proxy to the server's search (`/live/search`) |
| `alerts_create` | A proxy to the server's alerts API (`/live/alerts`) |

**Resources**
- `marx://sittings`
- `marx://sittings/{id}` (JSON)
- `marx://sittings/{id}/transcript` (Markdown, with a clip link on every speech)

### Running it

| How | Command | Where the data comes from |
|---|---|---|
| stdio (desktop clients) | `uv run --no-sync python -m despatch.mcp` | A running Marx server: `MARX_API_URL` (default `http://127.0.0.1:$DESPATCH_PORT`) with `MARX_API_KEY` |
| stdio, offline | `uv run --no-sync python -m despatch.mcp --events fixtures/api/pmqs_2026-11-18.jsonl` | A saved event log, with no server and no key |
| Streamable HTTP | served by the live server at `http://<host>:<port>/mcp` | The live hub, using the same API keys (scope `read`) |

`/mcp` checks the `Host` header to protect against DNS rebinding.
- Localhost is allowed by default.
- For a public hostname, add it with `DESPATCH_MCP_ALLOWED_HOSTS=marx.example.org`.

### Claude Desktop

`~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "marx": {
      "command": "uv",
      "args": ["run", "--no-sync", "--directory", "/path/to/Mistral", "python", "-m", "despatch.mcp"],
      "env": {"MARX_API_URL": "http://127.0.0.1:8080", "MARX_API_KEY": "marx_…"}
    }
  }
}
```

### Claude Code

```sh
# over HTTP, straight to the server
claude mcp add --transport http marx http://127.0.0.1:8080/mcp --header "Authorization: Bearer marx_…"
# or over stdio
claude mcp add marx --env MARX_API_URL=http://127.0.0.1:8080 --env MARX_API_KEY=marx_… \
  -- uv run --no-sync --directory /path/to/Mistral python -m despatch.mcp
```

### Mistral Vibe

`~/.vibe/config.toml`. Vibe prefixes each tool with the server name, for example `marx_dodges`.

```toml
[[mcp_servers]]
name = "marx"
transport = "streamable-http"
url = "http://127.0.0.1:8080/mcp"
[mcp_servers.auth]
type = "static"
api_key_env = "MARX_API_KEY"        # sent as "Authorization: Bearer <token>"

# or over stdio
[[mcp_servers]]
name = "marx_local"
transport = "stdio"
command = "uv"
args = ["run", "--no-sync", "--directory", "/path/to/Mistral", "python", "-m", "despatch.mcp"]
env = { MARX_API_URL = "http://127.0.0.1:8080", MARX_API_KEY = "marx_…" }
```

### Try it

`scripts/mcp_demo.py` uses the official MCP client. It lists the tools and then calls `dodges`, `verdicts` and `scoreboard` on PMQs of 18 November 2026:

```sh
MARX_API_KEY=marx_… DESPATCH_PORT=8080 uv run --no-sync python scripts/mcp_demo.py --stdio   # or --http
```

## Tests

```sh
uv run --no-sync python -m unittest src/despatch/api/test_api.py src/despatch/api/test_webhooks.py \
  src/despatch/api/test_derive.py src/despatch/mcp/test_mcp.py
cd ui && npx vitest run src/lib/derive.parity.test.ts
```

**What the tests cover**
- **Same numbers as the dashboard.** `test_derive.py` and `derive.parity.test.ts` check Python and TypeScript against one golden file, `fixtures/api/derive_expected.json`, using two inputs:
  - a real sitting, `fixtures/api/pmqs_2026-11-18.jsonl`;
  - an edge-case log, `fixtures/api/derive_edge.jsonl`.

  If you change a counting rule in `ui/src/lib/derive.ts`, change `src/despatch/api/derive.py` the same way, then rerun with `UPDATE_GOLDEN=1`.
- **Everything else.** The other tests cover endpoints, keys, scopes, the rate limit, CSV and XLSX exports, webhook signing and retries, and the MCP tools over three transports: in-process, the HTTP API, and `/mcp` on a real uvicorn server.
