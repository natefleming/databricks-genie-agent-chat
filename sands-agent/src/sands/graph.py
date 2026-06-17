"""LangGraph agent graph.

Owns the LangGraph wiring and its dependencies:
  - Model: see `models.py` — ChatDatabricks on the Databricks Unity AI Gateway.
  - Tool: see `genie.py` — Genie space called on-behalf-of-user.
  - State: see `state.py` — carries the Genie conversation id through the graph.

`create_graph()` returns a compiled LangGraph that `agent.py` wraps in the
MLflow ResponsesAgent surface. Keeping graph construction here lets the agent
module focus on the MLflow/Agent-Server bridge.
"""

from __future__ import annotations

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph

from .genie import genie_tool
from .log import logger
from .models import create_model
from .state import SandsAgentState

SYSTEM_PROMPT: str = (
    "You are a sales and pricing analytics assistant for sporting goods. "
    "When the user asks for data — sales, margin, pricing, promotion, or "
    "revenue questions — call the `genie_tool`. For follow-ups, prefer "
    "referencing prior tool output before re-asking Genie. "
    "If the user asks something Genie can't answer, say so plainly."
)


def create_graph(
    *,
    chat_model: BaseChatModel | None = None,
    tools: list[BaseTool] | None = None,
    system_prompt: str = SYSTEM_PROMPT,
    state_schema: type = SandsAgentState,
) -> CompiledStateGraph:
    """Build and compile the sales/pricing analytics agent graph.

    Args:
        chat_model: Chat model the agent reasons with. Defaults to a fresh
            AI Gateway-backed ChatDatabricks from ``create_model()`` (ambient
            identity); the agent injects a per-request OBO model instead.
        tools: Tools exposed to the model. Defaults to ``[genie_tool]``.
        system_prompt: System prompt steering tool use. Defaults to
            ``SYSTEM_PROMPT``.
        state_schema: LangGraph state schema. Defaults to ``SandsAgentState``,
            which threads the Genie conversation id through the graph.

    Returns:
        A compiled LangGraph ready to drive via ``astream``.
    """
    if chat_model is None:
        chat_model = create_model()
    if tools is None:
        tools = [genie_tool]
    graph: CompiledStateGraph = create_agent(
        model=chat_model,
        tools=tools,
        system_prompt=system_prompt,
        state_schema=state_schema,
    )
    logger.info(
        "agent graph compiled | tools=[{}]",
        ", ".join(getattr(t, "name", str(t)) for t in tools),
    )
    return graph
