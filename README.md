# Tasia Economy for Open WebUI

**0.2.0 · Open WebUI 0.14.3 · text chat**

The **grid** engine integrates a managed Open WebUI Pipe, authenticated admin
editor, resident portal and a signed HTTPS bridge to a local MoneyD database.
The generic SQL and original read-only HTTPS modes are separate compatibility
options. **Do not use the single-wallet SQL engine for I-Grid settlement.**

- **[Grid installation, configuration, activation, upgrade and rollback](GRID.md)**
- Admin: `/api/v1/tasia/` · Resident: `/api/v1/tasia-wallet/`
- [Change log](CHANGELOG.md) · [Test instructions](GRID.md#verification)

**Start with a test group.** The default mode is `simulate`. It reads a wallet for priced chats and makes real provider calls, which can still cost your organization money. A second server-side switch protects live wallet writes.

## 1. Get the package

Use the reviewed release or check out this integration branch before merge.

```bash
git clone https://github.com/tasia-ai/openwebui-tasia-economy.git
cd openwebui-tasia-economy
git checkout integration/owui-admin-simulation
```

Use a recent Open WebUI build supporting [async manifold Pipes](https://docs.openwebui.com/reference/plugins/functions/), Pydantic 2, admin Valves and the user OAuth mapping described below. Keep the existing I-Grid SSO installation. No extra billing container is required.

## 2. Standalone configuration (not the integrated Grid deployment)

Add these environment variables to the **Open WebUI backend**. In Docker Compose, merge the keys into the existing service and recreate it. Supply keys through your deployment's secret management. Replace all examples.

```yaml
environment:
  TASIA_MAIN_URL: https://provider.example/v1
  TASIA_MAIN_KEY: ${TASIA_MAIN_KEY}
  TASIA_DB_PASSWORD: ${TASIA_DB_PASSWORD}
  TASIA_ALLOW_LIVE: "NO"
```

Add more aliases as needed, e.g. `TASIA_LOCAL_URL` and `TASIA_LOCAL_KEY`. Omit a key for a provider that needs none. Use HTTPS for remote services. The provider needs POST `/chat/completions`, text messages, `max_tokens` and OpenAI-style `usage.prompt_tokens` and `usage.completion_tokens`. Discovery also uses GET `/models`. Use a direct provider URL. Pointing back to the same Pipe can create a loop.

1. Open **Admin → Settings → Functions**. Create a Function named **Tasia Economy** with ID **tasia_economy**. Paste all of [tasia_economy.py](tasia_economy.py), save and enable it. Review code before importing since Functions run in the backend process.
2. The header declares PyMySQL and psycopg. If automatic dependency installation is disabled, install the relevant driver in your backend image. The editor uses [requirements.txt](requirements.txt) separately.
3. Open its gear icon (Valves). For a quick model-only check, set **mode** to **off** and paste the following into **models_json**. Replace `your-model` with an actual provider ID. Save, refresh and try **Tasia · your-model [MAIN]** from a test account.

```json
[{"provider":"MAIN","id":"your-model","enabled":true,"input":"1","output":"2","group":""}]
```

In off mode there is no wallet or SSO check. A zero/zero rate also bypasses wallet checks. Group rules still apply. Limit access using Open WebUI permissions. Keep native provider routes private to prevent direct unmetered use. Hiding a model only changes its visibility. Set a separate system model for titles and other background tasks. The Pipe rejects marked background tasks when billing is active.

## 3. Bulk model manager

### Optional same-origin Docker deployment (Open WebUI 0.14.3)

For staging, build `docker build --build-arg BASE=your-pinned-webui-image -t tasia-webui:simulation .`
using the same Open WebUI image as your existing installation. The overlay checks
specific backend handlers at build time. Revalidate routing, authentication and
dependency compatibility before updating Open WebUI. Keep the existing database,
mounts, login configuration and secret key. Example **additional** environment:

```yaml
TASIA_ADMIN_ORIGIN: https://webui.example
TASIA_CONNECTIONS: '{"MAIN":0,"SECONDARY":1}'
TASIA_SIMULATION_ONLY: "1"
TASIA_ALLOW_LIVE: "NO"
TASIA_RESIDENT_ROLLOUT: "0"
```

Install the Function as above, explicitly save `mode=simulate`, and leave the
wallet password unset until a verified TLS endpoint and SELECT-only account are
available. The derived image already contains the drivers when the base ships
psycopg; omit the Function requirements line in that case. The aliases reference
existing enabled bearer connections by zero-based index. Recheck mappings after
reordering connections. Use only HTTPS or a trusted Docker host bridge.

Open `/api/v1/tasia/` in an authenticated administrator session on that origin.
This route uses the backend administrator dependency, not the standalone server
or a persistent admin token. It checks Origin on POST and serializes catalog
saves with a PostgreSQL row lock. Do not edit Valves concurrently in another UI.

In this staging configuration the Pipe rejects non-admin requests and existing
native access remains unchanged. **This is not a billing perimeter.** The
optional `TASIA_RESIDENT_ROLLOUT=1` guard covers all non-admin accounts.
Only managed chat models are listed for them. Live managed generation requires
linked grid SSO. Admins retain native access. The guard restricts WebUI chat dispatch and native OpenAI/Ollama generation
handlers. Before any rollout, separately secure provider ingress, test every
enabled integration with a resident account, restrict other proxies and tools,
and verify background tasks. Keep live settlement off for money services that
require a two-sided transfer or their own transaction journal.

### Standalone workstation

Run on your **admin workstation** with Python 3.11+ and Bash. Use a short-lived Open WebUI administrator bearer token with access to the Functions Valves endpoints. If your installation restricts API keys, use an authorized admin session token or edit models_json directly.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export OWUI_URL=https://webui.example
read -rsp 'Open WebUI admin token: ' OWUI_ADMIN_TOKEN
echo
export OWUI_ADMIN_TOKEN
# Optional for discovery only. Use the same alias as the backend.
export TASIA_MAIN_URL=https://provider.example/v1
read -rsp 'Provider key: ' TASIA_MAIN_KEY
echo
export TASIA_MAIN_KEY
python manager.py
```

Open the full local URL printed by the command, including the fragment. Keep it private. The editor binds to 127.0.0.1:8765 and keeps your admin and provider credentials in Python. Stop it with Ctrl+C and unset the credentials when finished. Do not expose it through a public proxy.

- **Discover models** adds new IDs from one alias. You can also add IDs manually. New rows default to disabled with zero prices. Set prices **before** enabling them.
- Filter by provider, model or status. **Select filtered** adds all matches to the selection, including across searches. Clear selection before starting a different batch.
- Enable, disable, remove, set both rates, make free, adjust by percentage or assign one Open WebUI group UUID. A blank group permits all users with access. Group restrictions apply at request time.
- **Export** backs up the draft and discovery rules. **Import** restores them. **Undo** restores the previous table. **Preview changes → Save to Open WebUI** updates the Pipe catalog. Refresh Open WebUI. Disable is also enforced on each new request.
- In the integrated administrator table, edit **Display name** beside the model ID. Search by name, ID or provider. Clear the name to restore the default. After saving, refresh WebUI to see the new name in the picker and wallet. Names are stored separately from billing policy, so a rename alone does not reset consent or change routing.
  Saving or restoring names also updates existing managed WebUI base records. The pipe list and picker use the same names. Native models and workspace presets are left alone.
- Saving uses GET `/api/v1/functions/id/tasia_economy/valves` followed by POST to that path plus `/update`. Avoid simultaneous edits. The editor checks the previous catalog before saving, but the API offers no atomic version check.
- Discovery rules use shell globs on the model ID, first match wins. They run when you click Discover and are stored with exported JSON. Existing models keep their prices. No scheduled synchronization or changes to unrelated Open WebUI models.

```json
[
  {"pattern":"*-preview","enabled":false},
  {"pattern":"*:free","enabled":true,"input":0,"output":0},
  {"pattern":"qwen-*","enabled":false,"input":0.5,"output":1}
]
```

## 4. Connect an OpenSim wallet in simulation

In **Functions → Tasia Economy → Valves**, set the fields below.

| Field | Meaning |
| --- | --- |
| mode | simulate for read-only wallet tests, off for model management alone, live for settlement |
| domain | Exact SSO email suffix without @, e.g. grid.example |
| oauth_provider | Key in the backend user's oauth mapping, e.g. oidc |
| require_uuid_subject | Leave on to require a linked provider sub equal to the avatar UUID |
| engine, host, port | mysql or mariadb on 3306, postgres on 5432. Use a reachable database host |
| database, username | Existing wallet database and dedicated service account |
| tls | On by default. Configure trusted CA certificates or TASIA_CA_FILE on the backend |
| wallet_table, uuid_column, balance_column | Exact SQL identifiers, case-sensitive where supported. No schema prefix or SQL expressions |
| ledger_table | Dedicated AI ledger, defaults to tasia_ledger |
| currency | Currency label. The grid displays legacy I$ and L$ settings as Doritos without changing consent. |
| minimum_balance | Whole wallet units that must remain after the hold |
| daily_limit, monthly_limit | Whole units per avatar over rolling 24-hour and 30-day windows. Zero disables each limit. Live mode only |
| prompt_limit, output_limit | Token ceilings used to calculate the hold. Defaults 4096 and 1024 |

The email must be a canonical UUID followed by @ and your configured domain. The backend must supply `__user__["oauth"][oauth_provider]["sub"]`. This checks the linked identity, not which login method started the current session. Enforce SSO-only access and disable email-based merging for the billing population. If your IdP uses opaque subjects, keep strict checks until you verify that the IdP exclusively controls the verified immutable UUID email and account links. Disabling require_uuid_subject trusts that email binding. A linked provider is still required.

Start with SELECT permission only. Use a test avatar with enough balance, submit a short prompt, and check the simulated usage status and unchanged wallet. Try an unlinked user and an underfunded account. Neither should reach the provider for a priced model.

### Optional signed HTTPS wallet check (simulation only)

For a grid without database TLS, serve `wallet_check.php` via HTTPS on the
database host with PHP 8.2+, sodium and PDO MySQL. Keep the database on loopback.
Use a PHP-readable INI outside the web root with `username`, `password`,
`port=3306` and `database=money` on separate lines. Prefer a dedicated account
with only SELECT on `balances.user` and `balances.balance`. The handler uses a
fixed read-only transaction and returns a boolean, never a balance. It neither
creates missing wallets nor writes transaction records.

Generate a fresh Ed25519 key pair with a trusted library. Replace
`REPLACE_WITH_PUBLIC_KEY_HEX` with the raw public key in hex. Store only on the
WebUI backend a restricted JSON file at `TASIA_CONNECTOR_FILE` (default
`/app/backend/data/.tasia-wallet/client.json`) with `url` (absolute HTTPS URL)
and `private_key` (32-byte raw private seed, hex). Never put it in Valves.
The WebUI backend requires `cryptography` and `httpx`. Set `https_check=true`,
`mode=simulate`, `TASIA_ALLOW_LIVE=NO` and leave `TASIA_DB_PASSWORD` unset.
The signature covers the exact request, threshold, nonce, UUID and timestamp.
Keep clocks synchronized within 30 seconds; duplicates within that window can
only repeat the same read. No fallback to unencrypted remote SQL. Verify unsigned
requests get 403 and a signed nonexistent wallet returns `sufficient=false`.
Restrict ingress to WebUI where possible. Do not use this endpoint for settlement.

## 5. Generic SQL only: before allowing live deductions

**Direct SQL support assumes a unique text UUID and an authoritative integer wallet in a transactional database.** Every writer including the OpenSim money service must honor row locking or atomic balance updates. If your money server caches balances, calculates them from transactions, requires its own transfer records or uses a separate accounting API, keep simulation enabled and adapt the wallet code first. This implementation debits a wallet and records the charge in a separate ledger. It does not credit a treasury account.

1. Back up the database. Test on a clone first. Use InnoDB for both tables on MySQL/MariaDB and the default READ COMMITTED isolation on PostgreSQL.
2. Run [ledger.sql](ledger.sql) **once** in the wallet database as the database owner. If changing the ledger name, update both SQL statements and the Valve. Never reuse an existing money transaction table.

```bash
# Choose one
mysql -h DB_HOST -u DB_OWNER -p grid_money < ledger.sql
psql -h DB_HOST -U DB_OWNER -d grid_money -v ON_ERROR_STOP=1 -f ledger.sql
```

3. Grant the service account SELECT on the wallet UUID and balance, UPDATE only on the balance, and SELECT/INSERT/UPDATE on the dedicated ledger. Keep DDL and DELETE privileges separate.
4. Inform residents of pricing and obtain their agreement before giving access to paid models. Set conservative limits and restrict the first model to a test group.
5. Set **TASIA_ALLOW_LIVE=YES** in the test backend, restart it, then set **mode = live**. Verify wallet changes from inside OpenSim, including after relog, and compare them to the ledger. Repeat production setup only after these checks pass.

### How settlement works

Input and output rates are per 1,000 tokens with up to three decimal places. For input 1 and output 2, the default maximum hold is 7 whole units. A reply with 250 input and 125 output tokens costs 0.5. Two such calls debit one whole unit. Unspent fractions carry forward through the ledger. Keep paid history intact.

The Pipe reserves the ceiling of the maximum cost under a wallet row lock and releases the lock before the model call. It buffers one text answer and settles from reported usage. The prompt ceiling is checked on reported usage **after** generation. Over-limit responses, missing usage and upstream failures discard the answer and attempt to refund the hold. Provider charges can still occur. Set provider-side caps separately. A new chat retry is a new request.

### Recovery and rollback

Disable the Pipe to stop new calls, let active requests drain and inspect pending holds before changing database settings. A process crash or database outage can leave a committed hold. Check the original database and ledger before retrying.

```sql
SELECT request_id, avatar, model, created, held, state, charged
FROM tasia_ledger ORDER BY created DESC LIMIT 25;
```

With the same admin environment as the manager, database connectivity and TASIA_DB_PASSWORD set, run `python recover.py` to list holds. After confirming the original request is abandoned, use `TASIA_ALLOW_LIVE=YES python recover.py --release REQUEST_UUID`. It only releases pending holds older than 15 minutes. Keep the original Valves until reconciliation finishes. Then return to simulate, remove the live switch, revoke wallet write access and restore your exported catalog if needed.

## Tests and scope

```bash
python -m unittest -v
# Optional UI smoke test with a mock backend
python -m pip install playwright
python -m playwright install chromium
python browser_test.py
```

For a real driver test, create a **fresh disposable database** named tasia_disposable. Set TEST_DRIVER, TEST_HOST, TEST_PORT, TEST_USER and TASIA_DB_PASSWORD, then run `python smoke_sql.py`. This creates test tables, disables TLS for the isolated test and leaves the data for inspection. Never use a production database.

The Pipe supports buffered text chat, not tools, images or token streaming. The
integrated grid engine adds membership policies, allowances, a personal wallet
and native treasury accounting. The editor manages Pipe models only. Native
connections, ingress and other applications require separate access controls.
