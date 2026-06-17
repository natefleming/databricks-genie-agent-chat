"""MLflow Agent Server entrypoint for Databricks Apps.

Imports the agent module (which registers the ResponsesAgent via `set_model`)
and binds uvicorn to the App's runtime port. On-behalf-of-user auth needs no
middleware here — the Agent Server captures request headers itself, and the
Genie tool (`genie.py`) builds an OBO WorkspaceClient from the forwarded token.
"""

from __future__ import annotations

import os

from fastapi import FastAPI
from mlflow.genai.agent_server import AgentServer

from . import agent  # noqa: F401  -- side-effect: registers the agent with set_model
from .log import logger

logger.info("AgentServer init starting")
# enable_chat_proxy=True makes the server forward `/`, `/assets/*`, `/chat/*`
# to a chat-UI SPA expected on localhost:$CHAT_APP_PORT (default 3000). We do
# not co-deploy that frontend, so the proxy returned 503 "Service unavailable"
# at the root URL. This app is an agent *API* — hit /responses or /invocations
# directly, or chat with it from the Databricks AI Playground against the
# bound experiment. Disable the proxy so the API serves cleanly.
agent_server: AgentServer = AgentServer("ResponsesAgent", enable_chat_proxy=False)
app: FastAPI = agent_server.app
logger.info(
    "AgentServer ready | routes={}",
    [r.path for r in app.routes if hasattr(r, "path")],
)


def main() -> None:
    import uvicorn

    port: int = int(os.environ.get("DATABRICKS_APP_PORT", "8000"))
    logger.info("uvicorn binding host=0.0.0.0 port={}", port)
    uvicorn.run("sands.start_server:app", host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
