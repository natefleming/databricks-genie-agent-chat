"""Chat model — ChatDatabricks on the Databricks Unity AI Gateway.

`ChatDatabricks(use_ai_gateway=True)` routes through the workspace's Unity AI
Gateway, which fronts any Model Serving / Foundation Model API endpoint with
governance (rate limits, usage tracking, guardrails).

Identity is supplied by the caller via ``client``: pass an on-behalf-of-user
``WorkspaceClient`` (from ``workspace.user_workspace_client``) to run inference
as the end user, or omit it to use the ambient App service principal. The agent
builds the model per request with the OBO client (see ``agent.py``), so LLM
calls and Genie data access run as the same identity.

``create_litellm_model`` is an alternative factory for teams standardizing on
LiteLLM; it returns the same ``BaseChatModel`` interface and takes the same
``client`` argument.
"""

from __future__ import annotations

import os

from databricks.sdk import WorkspaceClient
from databricks_langchain import ChatDatabricks
from langchain_core.language_models import BaseChatModel

from .log import logger

MODEL_ENDPOINT: str = os.environ.get("MODEL_ENDPOINT", "databricks-claude-sonnet-4-6")


def create_model(
    endpoint: str = MODEL_ENDPOINT,
    *,
    temperature: float = 0.0,
    use_ai_gateway: bool = True,
    client: WorkspaceClient | None = None,
) -> BaseChatModel:
    """Build a ChatDatabricks bound to a Unity AI Gateway endpoint.

    Args:
        endpoint: Model Serving / FMAPI endpoint name (e.g.
            ``databricks-claude-sonnet-4-6``). Defaults to ``$MODEL_ENDPOINT``.
        temperature: Sampling temperature.
        use_ai_gateway: Route through the Unity AI Gateway when ``True``
            (the default); set ``False`` to hit the serving endpoint directly.
        client: WorkspaceClient supplying the identity (and auth) for inference.
            Pass an OBO client to run as the end user; ``None`` uses ambient
            credentials (the App service principal).

    Returns:
        A ``BaseChatModel`` ready to drop into ``langchain.agents.create_agent``.
    """
    chat: BaseChatModel = _create_databricks_model(
        endpoint=endpoint,
        temperature=temperature,
        use_ai_gateway=use_ai_gateway,
        client=client,
    )
    return chat


def _create_databricks_model(
    endpoint: str = MODEL_ENDPOINT,
    *,
    temperature: float = 0.0,
    use_ai_gateway: bool = True,
    client: WorkspaceClient | None = None,
) -> BaseChatModel:
    """Build a ChatDatabricks bound to a Unity AI Gateway endpoint.

    Args:
        endpoint: Model Serving / FMAPI endpoint name (e.g.
            ``databricks-claude-sonnet-4-6``). Defaults to ``$MODEL_ENDPOINT``.
        temperature: Sampling temperature.
        use_ai_gateway: Route through the Unity AI Gateway when ``True``
            (the default); set ``False`` to hit the serving endpoint directly.
        client: WorkspaceClient supplying the identity for inference; ``None``
            lets ChatDatabricks build an ambient (service-principal) client.

    Returns:
        A ``BaseChatModel`` ready to drop into ``langchain.agents.create_agent``.
    """
    chat: BaseChatModel = ChatDatabricks(
        model=endpoint,
        temperature=temperature,
        use_ai_gateway=use_ai_gateway,
        workspace_client=client,
    )
    logger.info(
        "ChatDatabricks built | endpoint={} use_ai_gateway={} temperature={}",
        endpoint,
        use_ai_gateway,
        temperature,
    )
    return chat


def _create_litellm_model(
    endpoint: str = MODEL_ENDPOINT,
    *,
    temperature: float = 0.0,
    client: WorkspaceClient | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
) -> BaseChatModel:
    """Example LiteLLM-backed chat model — a drop-in alternative to ``create_model``.

    LiteLLM fronts 100+ providers behind one client; teams standardizing on it
    can keep that surface here instead of ``ChatDatabricks``. For Databricks
    Model Serving / FMAPI endpoints LiteLLM uses the ``databricks/`` provider
    prefix plus the workspace serving base and a bearer token.

    Identity comes from ``client`` (or ambient credentials if omitted): the base
    URL and bearer token are derived from that ``WorkspaceClient``. Pass an OBO
    client to run inference as the end user — the same client the chat model and
    Genie use — so identity is consistent across the request.
    ``config.authenticate()`` resolves (and for OAuth-M2M, refreshes) the
    credential and returns the ``Authorization`` header.

    Swap it into the graph without touching anything else::

        from sands.models import create_litellm_model
        graph = create_graph(chat_model=create_litellm_model())

    Requires the ``langchain-litellm`` package (``pip install langchain-litellm``);
    it is imported lazily so this module loads without it.

    Args:
        endpoint: Serving / FMAPI endpoint name (e.g.
            ``databricks-claude-sonnet-4-6``). Defaults to ``$MODEL_ENDPOINT``.
        temperature: Sampling temperature.
        client: WorkspaceClient supplying identity/auth; ``None`` uses ambient
            credentials (the App service principal).
        api_base: Serving-endpoints base URL. Defaults to the client's host with
            ``/serving-endpoints`` appended.
        api_key: Bearer token. Defaults to a token minted from the client's
            credentials.

    Returns:
        A ``BaseChatModel`` ready to drop into ``langchain.agents.create_agent``.
    """
    from langchain_litellm import ChatLiteLLM

    w = client or WorkspaceClient()
    base = api_base or f"{w.config.host.rstrip('/')}/serving-endpoints"
    if api_key is None:
        header = (w.config.authenticate() or {}).get("Authorization", "")
        if not header.startswith("Bearer "):
            raise RuntimeError("could not mint a bearer token from the workspace client")
        api_key = header.split(" ", 1)[1]

    chat: BaseChatModel = ChatLiteLLM(
        model=f"databricks/{endpoint}",
        temperature=temperature,
        api_base=base,
        api_key=api_key,
    )
    logger.info(
        "ChatLiteLLM built | model=databricks/{} api_base={} temperature={}",
        endpoint,
        base,
        temperature,
    )
    return chat
