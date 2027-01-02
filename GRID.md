# I-Grid deployment runbook

## Trust boundaries

Use the `grid` engine for MoneyD. WebUI owns authenticated account mappings,
prices, membership policy and consent. The PHP gateway is the only public grid
file. Its private Python helper uses the grid's own MoneyD journal writer with
local MariaDB transactions. The native transfer API lacks caller-controlled
idempotency and cannot atomically commit an AI hold; it is **not** called in
addition to the journal. No OpenSim core patch is required.

The integrated deployment supports Open WebUI 0.14.3, a single WebUI host with
persistent local preferences storage and PostgreSQL for WebUI settings. Pin
your existing tested base image. The overlay checks handler signatures before
building; revalidate after upstream updates. Do not use a floating tag in production.

## Backups and installation

1. Back up Compose, WebUI data, mounted secrets, uploads and a consistent
   `pg_dump -Fc` of the WebUI database. Verify the archive with `pg_restore -l`.
   Keep backups off the web root, ACL-protected, encrypted and tested for restore.
   Record the previous image digest, Function content and Valves before updating.
2. Grid host: use PHP 8.2+ with sodium and `proc_open`, the trusted existing
   MoneyD Python 3.11+ environment with PyMySQL, local MariaDB and
   `/usr/bin/mariadb-dump`. Require InnoDB for balances, transactions and AI
   tables. Keep MariaDB local. Audit all other writers for locking compatibility.
3. Install `grid_native.py`, `grid_ledger.py`, `grid_worker.py`, `grid_schema.sql`,
   `install_grid.py` in `/opt/tasia-grid` outside the document root. Owner-controlled,
   not writable by the PHP worker. Publish only `grid_gateway.php` over HTTPS;
   change its `ROOT` constant if necessary. Restrict ingress to WebUI; do not
   log signatures, request bodies, identifiers, private paths or SQL credentials.
4. Create `gateway.json` privately in that directory. Use absolute trusted paths:

```json
{
  "python": "/opt/moneyd/.venv/bin/python",
  "moneyd_dir": "/opt/moneyd",
  "ini": "/etc/tasia/MoneyServer.ini",
  "read_public": "REPLACE_WITH_32_BYTE_ED25519_PUBLIC_KEY_HEX",
  "simulation_only": true,
  "live": false,
  "treasury": "",
  "escrow": "",
  "region_hosts": ["regions.example"],
  "local_regions": {"regions.example": [2000,2001]}
}
```

`ini` must use the installed MoneyD configuration format. Use a separate
restricted account whenever possible. The runtime needs SELECT on existing
wallets, UPDATE on balance, INSERT on the native journal, SELECT/INSERT/UPDATE
on holds, SELECT/INSERT/UPDATE/DELETE on the sync outbox and read access to
Robust presence and region resolution. Do not leave migration privileges on
the runtime account. The service never creates a missing resident wallet.

Only allowlist operator-controlled region hosts. Off-host callbacks require
HTTPS. `local_regions` explicitly maps same-host HTTP regions to 127.0.0.1
on the listed ports; never allow untrusted listeners. Verify viewer refresh
with a test avatar online before opening billing.

5. From a protected grid shell, run the following with a migration account set
   in the private INI. The installer uses a private options file, makes a
   single-transaction compressed SQL backup, checks for wallet and transaction
   table definitions, and creates `tasia_holds` and `tasia_sync` only. Move the
   reported backup to protected durable storage. Do not run during DDL changes.

```sh
cd /opt/tasia-grid
/opt/moneyd/.venv/bin/python -I -B install_grid.py
```

6. Generate an Ed25519 read keypair with an established key manager. The grid
   gets only the raw public key in hex. Store the 32-byte private seed as hex
   in the WebUI server's restricted `TASIA_PRIVATE_DIR/grid.json`:

```json
{"url":"https://grid.example/tasia-grid.php","private_key":"REPLACE_LOCALLY"}
```

Do not pass this file to the browser. The URL must match the admin setting.
Use the same clock source on both servers (30-second request validity).
Signed reserve and finish operations use durable request IDs; repeated reads
in the validity window are possible. Use separate read and live keys.

## Docker and WebUI

Build from the repository directory. Use your existing service, same volumes,
settings, PostgreSQL, SSO and `WEBUI_SECRET_KEY`. Example:

```sh
docker build --build-arg BASE=your-pinned-webui-image -t tasia-webui:economy-v2 .
```

```yaml
image: tasia-webui:economy-v2
environment:
  TASIA_ADMIN_ORIGIN: https://webui.example
  TASIA_CONNECTIONS: '{"MAIN":0,"SECONDARY":1}'
  TASIA_PRIVATE_DIR: /app/backend/data/.tasia-wallet
  TASIA_ALLOW_LIVE: "NO"
  TASIA_SIMULATION_ONLY: "1"
  TASIA_RESIDENT_ROLLOUT: "0"
```

Protect and persist the private directory including `preferences.sqlite`.
The base image must supply `cryptography`, `httpx`, `psycopg`, FastAPI and
the WebUI backend. `TASIA_CONNECTIONS` maps aliases to *existing* zero-based
bearer connection indexes; changing connection order requires review.
Recreate only WebUI: `docker compose up -d --no-deps --wait open-webui`.

Install or update `tasia_economy.py` under Functions, ID `tasia_economy`.
Omit the requirements header if using bundled drivers. Save explicit Valves
before enabling the Function. Set `mode=simulate`, `engine=grid`,
`https_check=false` (the switch is for the old threshold-only connector),
`credentials_profile=grid`, matching `connector_url`, exact SSO domain and
provider (normally `oidc`), `require_uuid_subject=true`. Leave `treasury`
empty until designated. Check `GET /api/version` and anonymous rejection on
both panels. The admin panel operates with the WebUI admin cookie and exact
POST origin, no embedded token. Changes persist in Function Valves.

## Administration and residents

- `/api/v1/tasia/`: discover, filter, sort, price, assign a group, adjust by
  percentage, enable, disable or restore the previous catalog. Save the draft
  separately from settings. Import/export includes models and rules, not secrets.
  Scheduled discovery adds *only new* IDs. First matching glob wins. An enabled
  rule needs both prices; explicitly setting both to zero means free. Set
  `discovery_minutes=0` to disable. Never edit Valves concurrently in other UIs.
- The database controls apply to generic SQL engines, not the native gateway.
  For standalone SQL a profile other than `client` selects the backend variable
  `TASIA_DB_PASSWORD_<UPPERCASE_PROFILE>`. Never enter credentials in Valves.
  The integrated WebUI refuses non-grid live deductions.
- Assign trusted WebUI groups to lifetime, paid sim and grant memberships.
  First matching tier in that order wins; admin takes precedence and everyone
  else uses regular. Empty membership group means no assignment. No automatic
  inference from avatar names or OpenSim user level. Allowlisted model patterns
  match the ID or alias-qualified ID. A row's required group is additional.
  `unlimited` waives charges, not model permissions. `admin_exempt` is separate.
- `/api/v1/tasia-wallet/`: only a canonical UUID email with matching linked
  OAuth subject can look up that wallet. Use SSO-only login for residents, no
  email auto-merge and immutable account links. Consent is scoped to the current
  policy revision and tier; pricing changes invalidate consent. Personal caps
  can only tighten the applicable limits. No consent means only requests whose
  full maximum cost is free can proceed. In simulation no allowance is consumed.
- Free tokens: daily then monthly, input before output, UTC calendar boundaries.
  The discounted cost is stored in millionths; fractional remainders carry
  forward. Spending caps use rolling 24-hour/30-day windows including holds.
  Large prompt limits can cause a hold to exceed the actual token cost.
  Background tasks marked by WebUI are rejected, not invoiced. Use a separate
  authorized system model for titles and tags. Supply WebUI message IDs or an
  `Idempotency-Key` for live clients. Do not generate a new key on retry.
  The grid client buffers JSON or complete OpenAI-style SSE responses. In
  the default provider-metered plan, a missing usage record triggers a labeled local token estimate in simulation
  using the WebUI `tiktoken` cache. Never settle an estimate: live mode discards
  such responses and refunds the hold. Confirm provider usage before rollout.

## Settlement and activation — explicit owner approval required

1. Test first with disposable wallets. Keep all existing production connections
   unchanged during staging. Verify trusted group enrollment and set actual
   prices. Enable only reviewed managed models. Recheck WebUI model permissions.
2. Designate **two distinct existing wallets**: a protected, non-spendable escrow
   account dedicated to holds and a treasury. Never reuse a resident or banker
   identity. Validate reconciliation and prohibit external escrow withdrawals.
   Set both UUIDs in the grid config and the matching treasury in the panel.
   For MoneyD with `robust.UserAccounts` and `robust.Presence`, disable
   interactive login on both dedicated accounts (`UserLevel < 0`) and set
   `require_protected_wallets: true` in `gateway.json`. A signed `stats`
   request with `accounting_check: true` must show `locked`, `offline` and
   `reconciled` true and `holds` zero at initial activation. The worker
   checks those three flags before new reservations, not before refunds,
   settlement or recovery. A grid login lock is not a database withdrawal
   restriction; keep privileged MoneyD and SQL access private.
3. Secure provider ingress separately. Block direct provider APIs at the network
   boundary, restrict other proxies, tools and user-supplied connections.
   `TASIA_RESIDENT_ROLLOUT=1` limits **every non-admin** to enabled managed
   chat models, including non-grid accounts. The picker intersects the
   catalog with membership and WebUI read grants. Native provider listings
   and unmanaged workspace records are hidden. Existing chats, model records
   and grants are not deleted. Live generation requires linked grid SSO.
   Admins retain native access; managed billing still uses `admin_exempt`.
   This enforces WebUI generation guards, not unrelated
   network services. Test live SSO, WebUI API keys, native endpoints, exempt
   admins, background jobs and non-grid access restrictions before charge approval.
4. **Only after approval**, generate a separate signing key. Add its private
   seed to `grid.json` as `live_key`, public hex as `live_public` to
   `gateway.json`. Set grid `live=true`, `simulation_only=false`. In WebUI set
   `TASIA_SIMULATION_ONLY=0`, `TASIA_ALLOW_LIVE=YES`, `TASIA_RESIDENT_ROLLOUT=1`,
   recreate only that service, then select live mode. Missing or conflicting
   gates fail closed. Do not use `off` as a freeze: it means unbilled generation.
5. Each hold transfers the maximum whole units to escrow. Settlement returns
   the unused part and credits treasury with the whole charge. Both legs,
   journal entries, allowance usage and state updates share a database
   transaction. A request never holds a wallet lock across provider calls.
   Online notification runs after commit. Failed callbacks are queued; inspect
   `tasia_sync` and viewer behavior. Do not infer settlement failure from a
   missing viewer refresh. Never retry by creating a second manual charge.

## Recovery, upgrade and rollback

The WebUI maintenance task runs every minute. While live and authorized it
releases abandoned holds older than 15 minutes and retries notifications.
Monitor warnings, `tasia_holds WHERE state='held'`, and `tasia_sync`.
If gateway reachability is lost after a provider call, inspect the existing
request ID before any action. `recover.py` is for the standalone SQL ledger,
not the grid engine.

Before upgrading or rolling back, close new managed traffic, drain calls and
resolve holds while the original recovery worker is authorized. Back up both
databases, Valves, client profiles, private preferences directory, gateway
files and image digest. For emergency stop, lock grid writes first and disable
the Function; pending holds cannot be released until reconciliation is safely
authorized. Never switch escrow accounts with pending holds.

Rebuild against the pinned base; test the overlay and install matching Function
content (changing an image does not replace database-stored Python). Check
schema compatibility; the installer does not migrate incompatible older tables.
To roll back restore the previous Function, Valves, image, Compose and gateway
from backup, recreate only WebUI, verify routes and prior model access. Preserve
all financial journals. Never blindly restore a stale money or WebUI database
over newer transactions or conversations.

## Verification

Use a private Python virtual environment with `requirements.txt`, `cryptography`
and Playwright. Install a browser or set `CHROMIUM` to its executable. Pre-pull
`mysql:8.0` and `mariadb:11.4` for the Docker tests.

```sh
python -m unittest -v
python browser_test.py
python test_resident_ui.py
python smoke_grid.py
python -I -B smoke_moneyd.py /absolute/path/to/trusted/moneyd/source
```

`smoke_moneyd.py` uses the real module with generated configuration, disposable
wallets and a loopback region, not production sessions. `smoke_webui.py` is an
offline cookie and authorization test, never a production bootstrap script:

```sh
docker run --rm --network none -e TASIA_DISPOSABLE=yes -e TASIA_ALLOW_LIVE=NO \
  -e TASIA_SIMULATION_ONLY=1 -e TASIA_ADMIN_ORIGIN=http://testserver \
  -e 'TASIA_CONNECTIONS={"MAIN":0}' -e OFFLINE_MODE=true \
  -e WEBUI_SECRET_KEY="$(openssl rand -hex 32)" \
  -e ENABLE_PIP_INSTALL_FRONTMATTER_REQUIREMENTS=false \
  -v "$PWD/smoke_webui.py:/app/backend/smoke_webui.py:ro" \
  tasia-webui:economy-v2 python -u smoke_webui.py
```
## Viewer receipts

The existing region currency module's `UpdateBalance` handler validates
the online session and sends the balance to the viewer. On a committed
whole-unit debit, the first resident callback also carries a short Doritos receipt
in `Message`. Holds, refunds and balance retries are silent. No receipts
are sent for free requests or fractional accrual without a debit. The
alert is best effort, not proof of settlement: offline users and missed
callbacks should rely on wallet history. Verify actual display on a
logged-in test viewer before live rollout.

## Optional live text plan: 20 free chats per UTC day

Set `chat_plan` in the private gateway configuration and `TASIA_CHAT_PLAN`
in WebUI to `text20-cl100k-v1` together. Deploy the new ledger before the
client. Mismatches reject reservations. These settings do not unlock billing.
Never enable live operations without the settlement prerequisites above.

The grid ledger is authoritative. Each avatar's first 20 successful managed
text requests across models are free, using the UTC day of reservation.
Each in-flight free request occupies a slot; the next request must wait
if all remaining slots are pending. Voids release their slots. Free requests
reserve no currency and do not spend membership token allowances. A grid
wallet must exist even for free live requests. Simulation history is not
imported into the financial ledger. Live `paid` means successfully settled;
free completions have zero micros and zero charge.

From request 21, normal rates, membership allowances and spending limits
apply. A potential debit requires resident opt-in to the current plan and
prices. The plan defines its own unit, **not** an estimate of provider usage:
sum `cl100k_base.encode_ordinary` lengths separately for all text messages
sent (including system text and history), and count returned answer text
separately. No framing or hidden reasoning. Reserve exact input plus maximum
output. Out-of-bounds paid replies are rejected and refunded. Streaming browser
turns with no explicit output limit can set `TASIA_FREE_STREAM_LIMIT=8192`
on the server. This raises only the daily free reservation ceiling, never a
paid hold. A single request streams model text as it arrives, withholding
the tail until validation and settlement. Paid text remains buffered until
settled. No automatic retries or new paid turns. For daily free
chats only, a complete reply exceeding the requested output limit is capped
at a valid Unicode boundary, re-metered and marked in the receipt. Incomplete
streams and upstream errors still release the reservation. Images and songs
do not use the 20 free chats and require the separate media policy below.

## Managed context

The local SECONDARY Gemma 4 E4B route has a 32,768-token window. Allow
20,480 input units, 8,192 for a streamed answer and 4,096 for framing and
tokenizer differences. Model context and billable cl100k units are not
identical. Other managed routes use a 16,384-unit input budget because the
provider catalog does not report individual model windows. Paid requests
keep the original input ceiling unless the
resident checks the separate longer-history option in spending controls.
This option neither enables media nor changes rates or personal caps.

Automatic managed compaction runs after system prompts are applied. It
preserves prior WebUI checkpoints, instructions and recent whole turns,
extracting relevant sentences from older turns locally. No second inference,
summary charge, extra free slot or rewrite of stored history is involved.
When even a summary cannot fit, older turns are left out rather than
rejecting the current turn. Only the resulting prompt is metered. An oversized current request alone
is rejected before reserving funds.

## Free billing questions

The wallet shows exact Doritos and the largest applicable display unit.
By default 1 Agi = 100 Sheepies = 10,000 Bags = 1,000,000 Doritos.
Try “List denominations” or “125,000 Doritos in Sheepies”. The integrated
admin Billing panel saves names, symbols and ascending powers of ten separately
in `denominations.sqlite` in the private wallet directory. The base Dorito,
prices, caps, consent, settlement and viewer balances are unchanged.

“Is billing live?” checks the server-side mode and authorization flags.
Live wallet and admin responses omit test usage. Historical test rows stay
in the private database and are never presented as real transactions.
Grid amounts are displayed in Doritos; the display alias preserves the
stored currency value used to verify existing consent.

The WebUI chat endpoint recognizes direct billing questions from the current
`user_message` (including turns with empty `messages`), or the last API
user message. This read-only path returns a local answer after access
checks, before provider dispatch, tool processing and background generation.
It does not grant residents native model generation access. WebUI sessions
receive chat completion events; disconnected browser requests receive JSON
rather than a raw SSE response. “How much does an image cost?” and
“How much does a song cost?” use the configured live media rate.
“How much does this model cost?” shows base input/output rates for an
authorized managed model, not an estimate for a native model.
“How many free chats do I have left?” uses the signed overview including
pending requests. “What is my balance?” displays the signed-in avatar's
balance in a private WebUI notification, not in message history. These
lookups do not reserve funds or use a free chat. Private lookups require
matching SSO and WebUI identity and are not available in channels.

## Tasia Proxy MCP and OpenAPI tools

Use the existing Open WebUI external OpenAPI connection to Tasia Proxy
(`mcp_server.py`). Set these WebUI environment variables and recreate WebUI:

- `TASIA_PROXY_SERVER`: the connection's stable `info.id`, without `server:`.
- `TASIA_PROXY_ORIGIN`: exact trusted server origin, no `/openapi.json`.
- `TASIA_PROXY_FILES`: HTTPS public file base including `/files`.

Credentials stay in the WebUI connection. Keep the generation endpoint on a
trusted network or use HTTPS. The overlay matches the configured server,
origin, POST route and operation ID, not arbitrary tools with similar names.
For managed chat image generation, the authorized connection supplies the
credential for the same origin's `/mcp` endpoint. `generate_image` returns
PNG data, which WebUI stores as a user file before settlement. An MCP error
does not retry generation over OpenAPI. Direct OpenAPI tool calls retain
their URL-based response handling.

Leave the renderer unspecified to use the proxy default (local Qwen Image
2.1 on this installation). An inline override lasts one request: “Draw a lighthouse
using Flux 9B”, “Narysuj kota w modelu Z-Image”, or “Use Flux Mood to draw
a forest”. The text model does not change.

“Give me a list of models” shows local image renderers, the chat's current
selection and available external IDs. “Switch model to Nano Banana Pro”
persists the choice by verified avatar and chat ID in `image_choice` in
the private SQLite database. “Switch back to local” removes it. No prompts
are stored there. Listing and switching do not generate media or spend a chat.

Regular WebUI administrator chats also support listing and switching at
chat dispatch, after the resident guard and model access checks. These
preferences are keyed by WebUI account and chat, separate from managed
avatar preferences. Direct image requests with a selection require approval.
Without a selection, regular chats retain their original generation behavior.
Other native users, background tasks and tool follow-ups are not intercepted.

External generation requires interactive confirmation on every request.
MAIN must map to `http://host.docker.internal:8088/v1`. The supported
external IDs are intersected with `/images/models` before dispatch.
`/images/generations` receives only the current prompt, model ID, `n=1`
and `response_format=b64_json`. A URL-only response is not fetched or
billed. Unavailable models do not silently fall back. The two colliding
names `qwen-image` and `z-image-turbo` are external IDs; use “Qwen” or
“Z-Image” for local models, or “using external model z-image-turbo” to
explicitly disambiguate.

It wraps `generate_image`, `edit_image` and `generate_music` once at the
external callable. `system_status` and mask previews are not billable.
Public file links can be viewed by anyone with the URL. Do not send sensitive
content. A changed output format or unexpected file host requires review.

In a managed text chat, ask naturally, for example “Draw me a sunset” or
“Narysuj mi kota”. Direct requests route to the image tool. For less explicit
image-related messages the selected model can classify the current text as
IMAGE or TEXT; this routing call is operator-funded and does not receive
chat history. Only an exact positive classification triggers the tool.
Natural-language generation in live mode also requires interactive approval.
Background tasks do not trigger this automatic route. With one attached
picture, `!edit`, `!img2img`, `!image` or a direct edit request uses the
local edit tool instead of text-to-image. Without an attachment, `!edit`
and `!img2img` look for the last generated WebUI image in the current branch.
Only inline image data and the current user's own WebUI files are accepted.
Edits and new images share the same selection: explicit one-request choice,
then saved chat model, then local Qwen Image 2.1. Qwen uses its native
reference input. External generation-only choices stop before an edit
instead of switching models. Use “using Qwen” for a one-time override.
The source is never sent to an external generator or included in approvals.

For new images start a message with `!image ` and a prompt or `!song ` and
an instrumental description. These explicit commands use WebUI's
tool access checks and skip the text provider. They do not consume a free
chat. The commands do not require native WebUI image generation or automatic
LLM tool selection. Interactive managed media requests offer original,
enhanced or cancel before billing. Enhancement previews a local style-specific
addition; it does not call a text model. The live generation approval shows
the final prompt. Calls made directly to
the proxy outside WebUI or through separate MCP connections are not covered;
restrict those paths before opening paid access.

Check `system_status` through the same connection. The music backend can be
lazy-loaded; a successful health check alone does not verify inference.

## Live media tool billing

Set `TASIA_MEDIA_RATE` in WebUI and `media_rate` (integer) on the grid to
the same number of currency micros per equivalent. `750` corresponds to
0.75 Doritos/1,000 or 112.50 Doritos per successful output before benefits. The rate
is independent of the model catalog. Zero disables paid media. These
settings cannot activate live mode. Residents must opt in separately for
media on the wallet dashboard; price changes invalidate consent. Spending
limits, discounts and token allowances are shared with text. Whole-unit
holds round up; fractional charges carry forward in the ledger.

The overlay wraps WebUI image generation and edits, GPT Image, the ACE
Step `generate_song` tool and the Tasia Music submission/status pipe. Each
successful image or song settles 150,000 output units (`@image`, `@song`).
Reserve 1–10 images or one song before dispatch. Direct API callers must
supply a stable `Idempotency-Key` if no message or tool-call ID exists.
Live requests lacking attribution or a stable ID fail closed. Empty/failed
generations are voided, partial batches settle only completed images, and
settlement retries reuse the original reservation. Tasia Music tracks
opaque job IDs and ownership in `billed_song` until completion or the
15-minute hold deadline. Timed-out holds are refunded, never recharged.
Keep maintenance running; do not switch tariffs or modes with open holds.
The hooks do not enable disabled image backends, grant tools, implement
model tool selection or bypass native model restrictions. Validate each
permitted provider's return format before allowing real charges.

## Optional free text preview

`TASIA_PREVIEW_DAILY=20` allows 20 managed text requests per verified avatar
per UTC day, across models, without a wallet balance requirement. The counter
is reserved atomically before provider dispatch. Provider failures release
their slot; an interrupted process may leave a slot occupied until midnight.
Prompt checks use the cached cl100k_base encoding. Provider costs still apply
to the operator. New signups and model permissions follow normal WebUI policy.
The preview requires grid simulation, strict identity, rollout enabled,
`TASIA_SIMULATION_ONLY=1` and `TASIA_ALLOW_LIVE=NO`. It never applies in live
mode. Remove the variable or set 0 and recreate WebUI to restore simulation
balance checks. This is not a paid plan or permission to debit wallets.

## Simulation usage reporting

The admin Usage panel and resident wallet show separate simulated and live
histories. Text totals split provider counts from local estimates. Costs are
per-call quotes against the current wallet snapshot, not debits or a running
allowance. Each completed image (including edits) or song adds **150,000
token-equivalents**, not text tokens or currency. No historical backfill.

The WebUI overlay observes native image results by file ID, GPT Image pipe
outputs, ACE Step song tool results and Tasia Music jobs submitted through
the instrumented pipe. It neither enables disabled providers nor changes
access grants. Direct provider requests outside these hooks are not counted.
Tasia Music requires a completed job and audio URL; polls are deduplicated
by job ID. Maintenance retries pending jobs for up to seven days. The ACE
and GPT wrappers count each successful emission, not subsequent downloads.

Protect and back up `simulation.sqlite` under `TASIA_PRIVATE_DIR` as private
account data. It stores account IDs, model/source, counts, quotes, times,
event IDs and pending job IDs, not prompts, generated content or audio URLs.
Totals cover retained records; each recent table shows up to 200 rows.
Retain only according to local policy. Use SQLite online backup or stop
WebUI before copying. Reverting the image leaves this independent file intact.
