# sands-app

The chat **UI** for [sands-agent](../sands-agent/). It's a web page where you type a question and watch the answer stream back. It does **no** AI work itself — it forwards your question (and your identity) to the sands-agent app, which runs the model and queries data. Built with Next.js (React) + a small Express server, deployed as a Databricks App.

> **First time with Databricks Apps?** Read the **[Glossary](#glossary)** at the bottom — it explains App, DABs, OBO, and streaming in plain words.

## How it works (the one important idea)

```
browser ──question──▶ sands-app ──question + YOUR token──▶ sands-agent ──▶ model + Genie (as YOU)
        ◀──streamed answer──        ◀──────── streamed answer ──────────
```

When you sign in to sands-app, Databricks hands it a short-lived token that represents **you**. sands-app passes that token straight through to sands-agent, so the model call and the data (Genie) query run **as you** — respecting your own permissions. This is called **on-behalf-of-user (OBO)**, and it's already wired up; you don't write any code for it.

## Prerequisites

1. **sands-agent must be deployed and running first** — this UI is useless without it. See [`../sands-agent/README.md`](../sands-agent/README.md).
2. A **Databricks CLI profile** authenticated to your workspace. (Below assumes a profile named `fevm`; use your own.)
3. **`jq`** (`brew install jq`) — used in the copy-paste commands below.
4. *(Only for running locally — not for deploying)* **Node.js 20** + **npm**. Databricks builds the app in the cloud, so you don't need Node installed just to deploy.

## Configure

This UI needs exactly one thing: the URL of your sands-agent app's `/responses` endpoint. It's the **`agent_endpoint`** bundle variable. Find the URL:

```bash
databricks apps get sands-agent --profile fevm --output json | jq -r .url
# → https://sands-agent-<id>.<cloud>.databricksapps.com   (you'll append /responses)
```

Set it either by passing `--var="agent_endpoint=<url>/responses"` at deploy time (shown below) or by editing the `default:` for `agent_endpoint` in [`databricks.yml`](./databricks.yml). The deployed app name is likewise a variable (`app_name`, default `sands-app`).

## Deploy (step by step)

If you can copy-paste into a terminal, you can deploy this.

**Set your profile once per shell** so the commands don't need `--profile`:

```bash
export DATABRICKS_CONFIG_PROFILE=fevm
```

### 1. Deploy the bundle, pointed at your agent

```bash
cd sands-app
AGENT_URL=$(databricks apps get sands-agent --output json | jq -r .url)
databricks bundle validate                                       # prints "Validation OK!"
databricks bundle deploy --var="agent_endpoint=$AGENT_URL/responses"
```

You don't build anything locally — Databricks installs dependencies and builds the app **in the cloud** when it starts. (Only the source code is uploaded; `node_modules` and build output are not.)

### 2. Start the app

```bash
databricks bundle run sands_app --var="agent_endpoint=$AGENT_URL/responses"
```

(If you set the `agent_endpoint` default in `databricks.yml` instead, drop the `--var` flags.)

This installs dependencies, builds, and starts the server in the cloud, then prints a URL like `https://sands-app-<id>.<cloud>.databricksapps.com`. **Open that URL in your browser** and start chatting. The first start takes a few minutes (it's installing + building).

> Unlike sands-agent, **this URL *is* a web page** — open it directly.

## Develop & iterate

Day-to-day loop after the first deploy:

1. **Edit code** under `client/` (the React UI) or `server/` (the Express backend).
2. **Redeploy + restart** (Databricks rebuilds in the cloud — no local build step):
   ```bash
   databricks bundle deploy
   databricks bundle run sands_app
   ```
3. **Tail logs** if something looks wrong:
   ```bash
   databricks apps logs sands-app | tail -50
   ```

Always restart with `bundle run` — don't `databricks apps stop` first.

### Run it on your laptop (optional)

You can run the UI locally against the deployed sands-agent:

```bash
cp .env.example .env
# in .env set: DATABRICKS_CONFIG_PROFILE=fevm
#              API_PROXY=https://sands-agent-<id>.<cloud>.databricksapps.com/responses
npm ci           # install dependencies (local dev only)
npm run dev      # opens http://localhost:3000
```

(Locally, your CLI profile stands in for the user identity.)

## Configuration reference

| Setting | Where | Purpose |
|---|---|---|
| `agent_endpoint` | `databricks.yml` variable (or `--var`) | The sands-agent App's `/responses` URL this UI sends every chat to. The one thing you must set. On the deployed app this populates the `API_PROXY` env var (via the inline `config` block in `resources/app.yml` — there is no source-tree `app.yaml`). |
| `app_name` | `databricks.yml` variable (or `--var`) | The deployed app's name (default `sands-app`). The bundle resource key stays `sands_app`, so `databricks bundle run sands_app` is unchanged. |
| `user_api_scopes` | `databricks.yml` | The permissions baked into your forwarded token. Must match what sands-agent needs downstream: `ai-gateway` (the LLM), `dashboards.genie` (Genie), `serving.serving-endpoints`. |

> **Local dev** reads the agent URL from the `API_PROXY` env var in `.env` (see "Run it on your laptop"). On Databricks, the `agent_endpoint` variable supplies that same value to the deployed app.

This app runs **stateless** — no chat history is saved between sessions, and no database is needed. (The template supports an optional Lakebase database for persistence; it's intentionally left off here for simplicity.)

## Troubleshooting

### The page loads but every message errors
Almost always the agent URL is wrong or sands-agent isn't reachable:
- Confirm sands-agent is running: `databricks apps get sands-agent --output json | jq -r .compute_status`.
- Confirm you deployed with the right `--var="agent_endpoint=<url>/responses"` (it must **end in `/responses`**), then redeploy + restart.
- Check logs: `databricks apps logs sands-app | tail -80` — the boot line `✅ Proxying ... to <url>` shows the URL the app is actually using.

### "PERMISSION_DENIED" or empty answers from Genie/the model
The forwarded token is missing a scope, or you don't have access to the data:
- Make sure `user_api_scopes` in `databricks.yml` includes `ai-gateway`, `dashboards.genie`, and `serving.serving-endpoints`, then redeploy.
- Make sure **you** (the signed-in user) can use sands-agent and the Genie space — OBO runs as you, so your own permissions apply.

### App is `CRASHED` or won't start
```bash
databricks apps logs sands-app | tail -80
```
Look for a `node` or build error in the `[BUILD]` log lines (Databricks installs + builds the app in the cloud on start). If the build failed, the error there tells you why; fix it and `databricks bundle deploy` + `databricks bundle run sands_app` again.

### Deploy fails with a state/`Resource not found` error
If you renamed or deleted the app outside DABs, the bundle state can drift. Re-run `databricks bundle deploy`; if it persists, `databricks bundle summary` shows what DABs thinks exists.

## Glossary

- **Databricks App:** a small web service that runs inside your Databricks workspace. sands-app and sands-agent are both Apps.
- **DABs (Databricks Asset Bundles):** deploy an app from a YAML config (`databricks.yml`) with `databricks bundle deploy`. Each project here is its own bundle.
- **OBO (on-behalf-of-user):** the pattern where an app acts using *your* identity (via a forwarded token) instead of a shared service account — so data access respects your permissions. sands-app forwards your token to sands-agent.
- **`agent_endpoint` / API_PROXY:** the setting that tells this UI "send chats to *that* URL" — here, the sands-agent app's `/responses` — instead of to a model serving endpoint. You set the `agent_endpoint` bundle variable; the deployed app reads it as the `API_PROXY` env var.
- **Streaming (SSE):** the answer arrives word-by-word as a live stream rather than all at once, so you see it type out.
- **Genie:** a Databricks feature that answers natural-language questions about your data with SQL. sands-agent calls it; sands-app never does directly.
