"""Workspace client resolution — the single on-behalf-of-user (OBO) factory.

One place decides whether downstream Databricks calls run as the forwarded end
user (OBO) or the ambient App service principal. Both the chat model
(``models.py``) and the Genie tool (``genie.py``) route through here, so the
identity used for inference and for data access stay consistent and can't
silently diverge.

Databricks Apps forwards the end-user OAuth token under ``X-Forwarded-Access-
Token``; the MLflow Agent Server captures request headers (keys lowercased)
into a context-isolated per-request store, so reading them needs no custom
middleware. The token is only present inside a request — callers that want OBO
must resolve the client per request (see ``agent.py``, which builds the graph
per request).
"""

from __future__ import annotations

import os

from databricks.sdk import WorkspaceClient
from mlflow.genai.agent_server.utils import get_request_headers

from .log import logger

_OBO_HEADER = "x-forwarded-access-token"


def forwarded_user_token() -> str | None:
    """The end-user OBO token from the live request headers, if present."""
    return (get_request_headers() or {}).get(_OBO_HEADER)


def user_workspace_client() -> WorkspaceClient:
    """A ``WorkspaceClient`` bound to the calling user (OBO) when the forwarded
    token is present, else the ambient App service principal."""
    token = forwarded_user_token()
    if token:
        logger.info("workspace client identity=obo (forwarded end-user token)")
        return WorkspaceClient(
            host=os.environ["DATABRICKS_HOST"], token=token, auth_type="pat"
        )
    logger.warning(
        "no OBO token in request headers — identity=service-principal (ambient)"
    )
    return WorkspaceClient()
