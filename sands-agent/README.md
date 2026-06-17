# sands

A small chatbot that answers sales-and-pricing questions over a Databricks Genie space, hosted as a Databricks App.

You ask the bot a question. The bot decides whether it needs to look at data. If it does, it calls Genie (a Databricks feature that runs natural-language questions against your data) and uses the result to answer. If it doesn't, it replies directly. Every request is traced to MLflow (stored in Unity Catalog) so you can see exactly what the agent did.

> **New to these terms?** Read the **Glossary** at the bottom first — it explains DABs, LangGraph, MLflow Agent Server, Genie, OBO, and Unity AI Gateway in plain words.

## What's in this repo

```
sands/
├── databricks.yml              # Bundle definition: variables + deploy targets
├── pyproject.toml              # Python dependencies + package metadata (source of truth)
├── requirements.txt            # Full pinned deps (exported from uv.lock) — the App pip-installs these at build
├── uv.lock                     # Pinned dependency lockfile (source for requirements.txt)
├── resources/
│   ├── app.yml                 # Databricks App resource (command, env, attached resources)
│   ├── experiment.yml          # MLflow experiment resource
│   └── schema.yml              # Unity Catalog schema for trace tables + grants
├── scripts/
│   └── ask_question.py         # `uv run scripts/ask_question.py` — end-to-end test of the deployed app
└── src/sands/
    ├── start_server.py         # Uvicorn entrypoint (MLflow Agent Server)
    ├── agent.py                # MLflow ResponsesAgent surface + tracing config
    ├── graph.py                # LangGraph graph factory (model + Genie tool + state)
    ├── models.py               # ChatDatabricks factory (Unity AI Gateway); + LiteLLM example factory
    ├── genie.py                # Genie tool factory
    ├── workspace.py            # Shared OBO WorkspaceClient factory (used by models.py + genie.py)
    ├── state.py                # Graph state schema
    └── log.py                  # Loguru configuration
```

## Prerequisites

You deploy this into **your own** Databricks workspace, using **your own** Genie space, model endpoint, catalog, and SQL warehouse. You need:

1. **A Databricks workspace** where you can create Apps, and a Databricks CLI profile authenticated to it (set up in step 1 below).
2. **A Genie space** in that workspace (its space id — a 32-char hex string from the space URL).
3. **A model serving endpoint** for the LLM — e.g. `databricks-claude-sonnet-4-6` (a Databricks Foundation Model API endpoint) or your own.
4. **A Unity Catalog catalog that already exists** (the bundle does *not* create it) and a **SQL warehouse** — both used for MLflow trace storage. The bundle creates a `sands_traces` schema inside your catalog.
5. **Local tools:**
   - [Databricks CLI](https://docs.databricks.com/en/dev-tools/cli/install.html) v1.3+ (`brew install databricks` on macOS)
   - [uv](https://docs.astral.sh/uv/) (`brew install uv` on macOS)
   - Python 3.11
   - `jq` (`brew install jq`) — used by the copy-paste grant command below

## Configure for your workspace

All workspace-specific values are **bundle variables** in `databricks.yml`. Point them at your resources by editing the `default:` values there, **or** by passing `--var` on each `bundle` command (examples below). The variables you'll typically set:

| Variable | What to set it to |
|---|---|
| `genie_space_id` | Your Genie space id |
| `model_endpoint` | Your LLM serving endpoint name (default `databricks-claude-sonnet-4-6`) |
| `trace_catalog` | An existing UC catalog you own |
| `tracing_sql_warehouse_id` | A SQL warehouse id you can use |

The rest (`trace_schema`, `trace_table_prefix`, `experiment_path`, `mlflow_tracking_uri`) have sensible defaults you usually don't need to change. See **Configuration** for the full list.

> The values currently committed in `databricks.yml` are the maintainer's workspace — **replace them with yours** (or override with `--var`).

## Deploy (step by step)

If you can copy-paste into a terminal, you can deploy this.

**Set your profile once per shell** so the commands below don't need `--profile`:

```bash
export DATABRICKS_CONFIG_PROFILE=<your-profile>
```

### 1. Log in to your workspace (one time)

```bash
databricks auth login --host https://<your-workspace-host> --profile <your-profile>
databricks current-user me        # should print your user JSON
```

### 2. Deploy the bundle

```bash
cd /path/to/sands
# If you didn't edit databricks.yml, pass your values with --var (repeat per var):
#   --var="genie_space_id=<id>" --var="trace_catalog=<catalog>" --var="tracing_sql_warehouse_id=<wh-id>"
databricks bundle validate        # sanity check (prints "Validation OK!")
databricks bundle deploy          # creates the App, experiment, and schema
```

This creates the App (`sands-agent`), the MLflow experiment (under your home dir, `/Users/<you>/sands-dev`), and the trace schema (`<your-catalog>.sands_traces`). It also creates the App's **service principal** (the identity the App runs as).

### 3. Grant the App's service principal `USE CATALOG` (one time)

The bundle grants the App's service principal everything it needs on the **schema** automatically. But `USE CATALOG` on the parent catalog is catalog-scoped, and this bundle doesn't own your (likely shared) catalog — so grant it once, after the deploy created the service principal. Replace `<your-catalog>`:

```bash
SP=$(databricks apps get sands-agent --output json | jq -r .service_principal_client_id)
databricks grants update catalog <your-catalog> \
  --json "{\"changes\":[{\"principal\":\"$SP\",\"add\":[\"USE_CATALOG\"]}]}"
```

> Re-run this if you ever delete and recreate the App (a new App gets a new service principal).

### 4. Start the App

```bash
databricks bundle run sands_app
```

This pip-installs the pinned `requirements.txt` during the App's **build** phase (cached across restarts), then runs `python -m sands.start_server`, binds the experiment to its Unity Catalog trace location, and prints a URL like `https://sands-agent-<workspace_id>.<cloud>.databricksapps.com`. First cold start (the build) takes a couple of minutes.

### 5. Verify

**Easiest — one command** (resolves the URL + token for you, exercises health + real inference + the Genie tool call, and prints a pass/fail summary):

The test streams each response over SSE (it drives the App's `/responses` streaming path), printing the answer as it arrives:

```bash
uv run scripts/ask_question.py                  # uses your DATABRICKS_CONFIG_PROFILE
uv run scripts/ask_question.py --verify-trace --warehouse-id <your-sql-warehouse-id>   # also confirm the trace landed in UC
```

Expected tail:

```
  [PASS] health
  [PASS] greeting returns text
  [PASS] greeting streamed over SSE — 1 item frame(s)
  [PASS] data question calls Genie tool
  [PASS] data question returns an answer
  [PASS] data question streamed incrementally — 3 item frames
  [PASS] trace persisted to UC — 20 spans
  [PASS] trace includes a tool span
OK — all checks passed.
```

`--verify-trace` reads the UC trace tables, which needs a SQL warehouse: pass `--warehouse-id <id>` (or set `MLFLOW_TRACING_SQL_WAREHOUSE_ID`). Run `uv run scripts/ask_question.py --help` for options (`--app`, `--url`, `--profile`, `--question`).

**Manual — raw `curl`** (if you want to see the full JSON):

```bash
APP_URL="https://sands-agent-<workspace_id>.<cloud>.databricksapps.com"   # from step 4
TOKEN=$(databricks auth token | jq -r .access_token)

# Health
curl -s -H "Authorization: Bearer $TOKEN" "$APP_URL/health"
# → {"status":"healthy"}

# Data question (triggers the Genie tool call)
curl -s -X POST "$APP_URL/responses" \
  -H "Authorization: Bearer $TOKEN" -H "X-Forwarded-Access-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"input":[{"role":"user","content":"top 3 products by revenue"}]}' | jq .
```

Both responses include `custom_outputs`:

```json
{
  "object": "response",
  "output": [ ... ],
  "custom_outputs": {
    "trace_id": "trace:/<catalog>.sands_traces.sands_dev/...",  // always present
    "genie_conversation_id": "01f1..."                           // only when Genie was called
  }
}
```

`X-Forwarded-Access-Token` is the header Databricks Apps forwards from a real signed-in user. Here we spoof it with our own token so Genie runs as us.

> **This app is an API, not a web page.** Opening the app URL in a browser shows "App Not Available" — that's expected. Interact via the `/responses` endpoint above, or chat with the agent in the Databricks **AI Playground** pointed at the experiment.

## Configuration

Every tunable is a bundle variable in `databricks.yml`, surfaced to the App as an env var in `resources/app.yml`. Change a default in `databricks.yml` (or pass `--var`), redeploy, and restart — no code edits needed.

| Variable | Env var | Purpose |
|---|---|---|
| `app_name` | — | Name of the deployed Databricks App (default `sands-agent`). The bundle resource key stays `sands_app`, so `databricks bundle run sands_app` is unchanged. If you override it, use the new name in the `databricks apps get`/grant commands and in `scripts/ask_question.py --app <name>`. |
| `genie_space_id` | `GENIE_SPACE_ID` | Genie space the agent queries |
| `model_endpoint` | `MODEL_ENDPOINT` | LLM endpoint (via Unity AI Gateway) |
| `experiment_path` | `MLFLOW_EXPERIMENT_ID` (via `value_from`) | MLflow experiment; created by DABs, attached to the App. Defaults to `/Users/<deployer>/sands-dev` |
| `trace_catalog` | `TRACE_CATALOG` | UC catalog for trace tables (must pre-exist) |
| `trace_schema` | `TRACE_SCHEMA` | UC schema for trace tables (bundle creates it; default `sands_traces`) |
| `trace_table_prefix` | `TRACE_TABLE_PREFIX` | Prefix for the OTel trace tables, `<prefix>_otel_spans` … (default `sands_<target>`) |
| `tracing_sql_warehouse_id` | `MLFLOW_TRACING_SQL_WAREHOUSE_ID` | SQL warehouse MLflow uses to create/write/read trace tables |
| `mlflow_tracking_uri` | `MLFLOW_TRACKING_URI` | MLflow tracking target (default `databricks`) |

`GENIE_SPACE_ID` and `MODEL_ENDPOINT` also have code-constant fallbacks in `genie.py` / `models.py`. See **How tracing works** below for why the experiment is attached as a resource and why the warehouse matters.

## Develop & iterate

Day-to-day loop after the initial deploy:

1. **Edit code** in `src/sands/*.py`.
2. **Changed dependencies?** Re-resolve, sync your venv, then **regenerate `requirements.txt`** (the App installs from it):
   ```bash
   uv lock          # re-resolve after editing pyproject.toml
   uv sync          # update your local .venv to match
   uv export --frozen --no-emit-project --no-hashes --no-dev --format requirements-txt > requirements.txt
   echo "-e ." >> requirements.txt   # install the local package too
   ```
3. **Redeploy + restart** — always restart with `bundle run` alone; do **not** `apps stop` first (that can deploy the App without its start command):
   ```bash
   databricks bundle deploy
   databricks bundle run sands_app
   ```
4. **Tail logs** to confirm the new code booted:
   ```bash
   databricks apps logs sands-agent | tail -50
   ```

Boot signature to look for:

```
sands.models:create_model - ChatDatabricks built | endpoint=...
sands.agent:<module> - mlflow.langchain.autolog enabled (run_tracer_inline=True)
sands.agent:<module> - mlflow experiment set by id=... trace_location=UC[<catalog>.sands_traces]
sands.graph:create_graph - agent graph compiled | tools=[genie_tool]
INFO:     Uvicorn running on http://0.0.0.0:8000
```

If any are missing or you see a `Traceback`, the App is crashing on boot — see **Troubleshooting**.

## How tracing works

Every request emits an MLflow trace stored in **Unity Catalog OTel tables** (not the experiment's artifact store). This matters because Databricks Apps can't reach the artifact-storage host, so artifact-based tracing silently loses span data — UC-backed tracing avoids that entirely and makes spans SQL-queryable.

The pieces that make it work (all required together):

- **The experiment is attached to the App as a resource** (`resources/app.yml`). At deploy time Databricks grants the App's service principal `CAN_EDIT` on it and injects its id as `MLFLOW_EXPERIMENT_ID`.
- **A SQL warehouse** (`MLFLOW_TRACING_SQL_WAREHOUSE_ID`) is what MLflow uses to create and write the trace tables. Without it, writes take a broken path and fail silently.
- **The App service principal is granted** `USE_SCHEMA`/`CREATE_TABLE`/`MODIFY`/`SELECT` on the schema (via `schema.yml`, applied automatically) and `USE_CATALOG` on the catalog (the one-time manual grant in Deploy step 3 — there is no safe bundle-native way to grant catalog USE on a *shared* catalog).
- On first boot the experiment is **bound** to the UC location and the tables `<prefix>_otel_spans`, `_otel_logs`, `_otel_metrics`, `_otel_annotations`, `_trace_metadata`, `_trace_unified` are created on first write.

### Inspect a trace

**In the UI:** workspace → **Experiments** → your experiment (`/Users/<you>/sands-dev`) → **Traces** tab. Each trace shows the full agent run: LLM calls, the Genie tool call and its nested steps, durations, inputs, outputs.

**Programmatically** (needs a SQL warehouse to read UC trace tables):

```python
import os, mlflow
os.environ["MLFLOW_TRACKING_URI"] = "databricks"
os.environ["DATABRICKS_HOST"] = "https://<your-workspace-host>"
os.environ["DATABRICKS_TOKEN"] = "<your-token>"
os.environ["MLFLOW_TRACING_SQL_WAREHOUSE_ID"] = "<your-sql-warehouse-id>"

trace = mlflow.get_trace("<trace-id>")            # the id from custom_outputs.trace_id
for span in trace.data.spans:
    print(span.name, span.span_type)
```

## Maintenance

### View live logs

```bash
databricks apps logs sands-agent                  # recent
databricks apps logs sands-agent --follow         # tail (Ctrl+C to stop)
```

### Restart the App

```bash
databricks bundle run sands_app
```

Use `bundle run` to restart — **not** `databricks apps stop`. (Stopping then running can redeploy the App without its inline start command.)

### Update dependencies

```bash
uv lock --upgrade                  # bump everything within pyproject.toml constraints
uv sync                            # match your local .venv
uv export --frozen --no-emit-project --no-hashes --no-dev --format requirements-txt > requirements.txt
echo "-e ." >> requirements.txt    # the App installs from requirements.txt
databricks bundle deploy
databricks bundle run sands_app
```

`requirements.txt` is the artifact the App installs from, so regenerate it whenever `uv.lock` changes (the App does **not** read `pyproject.toml`/`uv.lock` directly).

### Delete everything

```bash
databricks bundle destroy
```

This deletes the App, the MLflow experiment, and the `sands_traces` schema — **including the OTel trace tables inside it** (`bundle destroy` warns *"Any underlying data may be lost"* for the schema and drops it). It does **not** delete the catalog, the Genie space, or the SQL warehouse. If you only want to remove the App (keeping the experiment + traces), delete it in the UI instead of destroying the bundle.

## Architecture in 90 seconds

```
                ┌────────────────────────────────────────────────┐
                │                  Databricks App                │
HTTP request →  │  MLflow Agent Server (FastAPI)                  │
                │    POST /responses, /invocations                │
                │    GET  /health, /agent/info                    │
                │                │                                │
                │  SandsResponsesAgent.apredict  @mlflow.trace    │
                │   (resolves the end-user OBO token from the     │
                │    Agent Server's captured request headers, then │
                │    builds the graph per request with it)        │
                │                │                                │
                │  LangGraph compiled agent (graph.py, per req.)  │
                │    ├─ model: ChatDatabricks (OBO) ┼─────────────┼──► Unity AI Gateway
                │    │                             │              │    /ai-gateway/mlflow/v1/chat/completions (as the user)
                │    └─ tool: genie_tool (OBO) ────┼──────────────┼──► Genie space (runs SQL as the user)
                └────────────────────────┬───────────────────────┘
                          MLflow traces  │  (via SQL warehouse)
                                         ▼
                    Unity Catalog: <catalog>.sands_traces
                    <prefix>_otel_spans / _otel_logs / _otel_metrics / ...
```

Per request: the agent resolves the user's forwarded token via the shared `workspace.user_workspace_client()` factory → `apredict` opens an MLflow trace and **builds the graph for this request** with an OBO-bound chat model → LangGraph either replies directly or calls `genie_tool` → both the LLM (via the AI Gateway) and Genie run **as the end user**, not the App service principal → the tool returns Markdown to the model → the model writes the final reply → `apredict` returns `trace_id` + `genie_conversation_id` in `custom_outputs`. Building the graph per request is what lets the per-request OBO token reach the model; the identity factory is shared so inference and data access never diverge.

## Troubleshooting

### App is in `CRASHED` state
```bash
databricks apps logs sands-agent | tail -80
```
Look for a Python `Traceback`. Common causes:
- **`PERMISSION_DENIED: User does not have USE CATALOG`** — you skipped Deploy step 3, or the App was recreated with a new service principal. Re-run the grant.
- **`PERMISSION_DENIED: CREATE TABLE and USE SCHEMA`** — the schema grant didn't reach the App SP. Confirm `schema.yml` grants `${resources.apps.sands_app.service_principal_client_id}` and redeploy.
- **`BAD_REQUEST: Experiment ... already contains traces`** — the experiment logged a trace before the UC link succeeded (e.g. a boot with tracing misconfigured). Delete the experiment and redeploy so DABs recreates it pristine.
- **`No command to run ... app.yml`** — you ran `apps stop` then `bundle run`. Just `bundle run` to restart.

### "App Not Available" / 502 in the browser
Expected for the root URL — this is an API, not a web page (see the note in Deploy step 5). A real 502 during boot means uvicorn hasn't started yet; tail logs.

### Build fails with `Failed to download <package>` (flaky PyPI proxy)
During the build phase the App pip-installs `requirements.txt` from the workspace's PyPI proxy. When that proxy is flaky you'll see `Failed to download <pkg> … timed out` and the build never finishes. This is environmental, not a code problem. **Just `bundle run` again** — the build retries and pip caches what it already fetched.

> This is exactly why the App installs via `requirements.txt` + pip and **not** `uv run` at startup. The Apps base image pre-ships most of these packages, so pip only downloads the ~40 *missing* ones — versus `uv run`, which builds a fresh isolated venv and re-downloads all ~160 every cold start. Fewer downloads = far less exposure to a degraded proxy, and the pip build is cached across restarts (a restart re-downloads nothing).

### Traces don't appear / span data missing
- Check the boot log shows `trace_location=UC[...]` (not `default`). If it says `default`, `TRACE_CATALOG`/`TRACE_SCHEMA` aren't set.
- A `WARNING ... '_io.BytesIO' has no len()` in the logs means `MLFLOW_TRACING_SQL_WAREHOUSE_ID` is missing or the warehouse isn't accessible to the App SP — set it and grant the SP `CAN_USE` (the `sql_warehouse` app resource does this).
- Reading traces back needs `MLFLOW_TRACING_SQL_WAREHOUSE_ID` set locally too.

### Renamed/recreated the App and deploy now fails with `PRINCIPAL_DOES_NOT_EXIST`
Deleting/recreating the App rotates its service principal, leaving an orphaned grant (for the old SP) on the trace schema. UC won't let you remove a grant whose principal is gone, and DABs' authoritative grant reconcile then wedges. Fix: drop the bundle-owned schema so the orphaned grant goes with it, then redeploy to recreate it cleanly:
```bash
databricks schemas delete <your-catalog>.sands_traces && databricks bundle deploy
```

### `more than one authorization method configured: oauth and pat`
The OBO `WorkspaceClient()` must pass `auth_type="pat"` explicitly — already handled in `src/sands/genie.py`.

### `No invoke function registered`
`agent.py` must be imported in `start_server.py` (`from . import agent`) — that import runs the `@invoke()` decorator at load.

### Local import fails: `account_id is required to resolve discovery_url`
`ChatDatabricks` builds a `WorkspaceClient` at import time. Set `DATABRICKS_HOST` + `DATABRICKS_TOKEN` before importing, or just test against the deployed App (e.g. via `uv run scripts/ask_question.py`).

## Glossary

- **DABs (Databricks Asset Bundles):** Deploy a set of Databricks resources (apps, experiments, schemas, …) from one YAML config plus source files. `databricks bundle deploy` is the main command; this repo's bundle root is `databricks.yml`.
- **Databricks App:** A long-running container hosting a web service inside the workspace. Here it's configured entirely by the bundle (`resources/app.yml` inline `config` block — command + env), so there's no separate `app.yaml`.
- **MLflow Agent Server:** A FastAPI server (`mlflow.genai.agent_server.AgentServer`) exposing standard agent endpoints — `/responses` (OpenAI-style), `/invocations` (MLflow scoring), `/health`, `/agent/info`. You register your logic with `@invoke()` / `@stream()`.
- **MLflow ResponsesAgent:** Base class bridging an agent implementation (here a LangGraph graph) to the OpenAI Responses request/response shape.
- **LangGraph:** A framework for stateful agents on LangChain. `create_agent(...)` returns a compiled graph that loops between "let the model decide" and "run the tool it picked" until a final answer. Built here in `graph.py` via `create_graph()`.
- **Unity AI Gateway:** A Databricks proxy at `<workspace>/ai-gateway/mlflow/v1/chat/completions` that fronts any Model Serving endpoint with an OpenAI-compatible API plus policy controls. Auth is a Databricks bearer token.
- **Genie:** A Databricks feature that turns natural-language questions into SQL against a curated set of tables (a Genie *space*). Returns the SQL, a result table, and a summary.
- **OBO (on-behalf-of-user):** A Databricks Apps auth pattern — the App receives the end user's token via `X-Forwarded-Access-Token` and uses it for downstream calls, so data access runs as the *user*, not the App's service principal (important for row-level security and audit).
</content>
