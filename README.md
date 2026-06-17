# sands

A sales-and-pricing analytics chatbot for Databricks, built as **two cooperating Databricks Apps**:

| Project | What it is | Lives in |
|---|---|---|
| **[sands-agent](./sands-agent/)** | The brain. A LangGraph agent (LLM + a Genie data tool) served by the MLflow Agent Server. Exposes a streaming `/responses` API. No UI. | [`sands-agent/`](./sands-agent/) |
| **[sands-app](./sands-app/)** | The face. A Next.js chat UI that streams answers from sands-agent. No model logic of its own. | [`sands-app/`](./sands-app/) |

```
                 ┌────────────────────────────────────────────────────────┐
   you, in a     │  sands-app  (Databricks App — Next.js chat UI)          │
   web browser ──┤    forwards your question + your identity (OBO token)   │
                 └───────────────────────────┬────────────────────────────┘
                                              │  POST /responses (SSE stream)
                                              │  + your forwarded user token
                                              ▼
                 ┌────────────────────────────────────────────────────────┐
                 │  sands-agent  (Databricks App — MLflow Agent Server)    │
                 │    runs the LLM (via Unity AI Gateway) + Genie          │
                 │    AS YOU (on-behalf-of-user), traces to Unity Catalog  │
                 └────────────────────────────────────────────────────────┘
```

The key idea: **sands-app is just a UI.** It passes your question — and *your* Databricks identity — to sands-agent, which does all the real work (calling the model, querying data through Genie) **as you**, not as a shared service account. So data access respects your own permissions, and everything is traced.

## Which one do I touch?

- Want to change **how the assistant thinks** — the prompt, the model, the Genie space, tracing? → **[sands-agent](./sands-agent/)**.
- Want to change **how the chat looks or behaves** in the browser? → **[sands-app](./sands-app/)**.

## Deploy & run (copy-paste)

Each project is a **separate Databricks Asset Bundle** (its own `databricks.yml`), deployed independently. Deploy **sands-agent first** — sands-app needs its URL. Every tunable is a DABs **variable** with a sensible default; override any of them with `--var="name=value"` (no file edits), or change the `default:` in the project's `databricks.yml`.

Set your CLI profile once per shell:

```bash
export DATABRICKS_CONFIG_PROFILE=fevm        # ← your Databricks CLI profile
```

### 1 · sands-agent (the agent backend)

**a) Deploy + run with the built-in defaults:**

```bash
cd sands-agent
databricks bundle validate                   # prints "Validation OK!"
databricks bundle deploy                      # creates the app, experiment, trace schema
databricks bundle run sands_app               # starts the "sands-agent" app
```

**b) Point it at *your* resources (override the variables you care about):**

```bash
cd sands-agent
databricks bundle deploy \
  --var="genie_space_id=<your-genie-space-id>" \
  --var="trace_catalog=<your_uc_catalog>" \
  --var="tracing_sql_warehouse_id=<your-sql-warehouse-id>"
databricks bundle run sands_app \
  --var="genie_space_id=<your-genie-space-id>" \
  --var="trace_catalog=<your_uc_catalog>" \
  --var="tracing_sql_warehouse_id=<your-sql-warehouse-id>"
```

> Pass the same `--var` flags to **both** `deploy` and `run` so the running app matches what you deployed. (Or just edit the `default:` values in `sands-agent/databricks.yml` once and drop the `--var` flags.)

**c) Full override — every variable, shown with its current default:**

```bash
cd sands-agent
databricks bundle deploy \
  --var="genie_space_id=01f153992389158da23cbf54fd8eb89d" \
  --var="model_endpoint=databricks-claude-sonnet-4-6" \
  --var="trace_catalog=retail_consumer_goods" \
  --var="trace_schema=sands_traces" \
  --var="trace_table_prefix=sands_dev" \
  --var="experiment_path=/Users/me@example.com/sands-dev" \
  --var="mlflow_tracking_uri=databricks" \
  --var="tracing_sql_warehouse_id=d58e5fb998498840"
```

**sands-agent variables** (defined in [`sands-agent/databricks.yml`](./sands-agent/databricks.yml)):

| `--var` name | Default | What it sets |
|---|---|---|
| `app_name` | `sands-agent` | Name of the deployed app (the `bundle run sands_app` key is unchanged) |
| `genie_space_id` | `01f15399…b89d` | Genie space the agent queries for data |
| `model_endpoint` | `databricks-claude-sonnet-4-6` | LLM serving endpoint (via Unity AI Gateway) |
| `trace_catalog` | `retail_consumer_goods` | UC catalog holding the MLflow trace schema (must already exist) |
| `trace_schema` | `sands_traces` | UC schema for trace tables (bundle creates it) |
| `trace_table_prefix` | `sands_<target>` | Prefix for the OTel trace tables |
| `experiment_path` | `/Users/<you>/sands-<target>` | MLflow experiment path |
| `mlflow_tracking_uri` | `databricks` | MLflow tracking target |
| `tracing_sql_warehouse_id` | `d58e5fb998498840` | SQL warehouse MLflow uses to write/read UC trace tables |

> Also a one-time step after the first deploy: grant the agent app's service principal `USE CATALOG` on your catalog. See [`sands-agent/README.md`](./sands-agent/README.md) for the exact command.

### 2 · sands-app (the chat UI)

Get the agent's URL from step 1, then deploy the UI pointing at it:

```bash
cd ../sands-app
AGENT_URL=$(databricks apps get sands-agent --output json | jq -r .url)

databricks bundle deploy   --var="agent_endpoint=$AGENT_URL/responses"
databricks bundle run sands_app --var="agent_endpoint=$AGENT_URL/responses"
```

Open the URL it prints in your browser and chat.

**Or** if the committed default already points at your agent, just:

```bash
cd ../sands-app
databricks bundle deploy
databricks bundle run sands_app
```

**sands-app variable** (defined in [`sands-app/databricks.yml`](./sands-app/databricks.yml)):

| `--var` name | Default | What it sets |
|---|---|---|
| `app_name` | `sands-app` | Name of the deployed app (the `bundle run sands_app` key is unchanged) |
| `agent_endpoint` | the maintainer's sands-agent URL | The sands-agent **App's `/responses`** URL this UI proxies every chat to (sands-agent is a Databricks App, not a model serving endpoint). Must end in `/responses`. |

> Both bundles expose the app under the resource key `sands_app`, so `databricks bundle run sands_app` is the start command in **either** directory.

## Repository layout

```
kroger-sands/
├── README.md          ← you are here
├── sands-agent/       ← the agent (Python; LangGraph + MLflow Agent Server)
│   └── README.md
└── sands-app/         ← the chat UI (TypeScript; Next.js + Express)
    └── README.md
```

> New to Databricks Apps, DABs, Genie, MLflow, or OBO? Each sub-project's README has a plain-language glossary and step-by-step deploy instructions written for first-timers.
