"""Genie tool — sales/pricing analytics data access.

Calls the Databricks Genie space on-behalf-of-user: the OBO WorkspaceClient
comes from the shared ``workspace.user_workspace_client`` factory (built from
the forwarded ``X-Forwarded-Access-Token`` the MLflow Agent Server captures per
request). Returns a LangGraph ``Command`` that both emits the ToolMessage for
the model and updates ``SandsAgentState`` with the Genie conversation id so the
agent can surface it via custom_outputs.
"""

from __future__ import annotations

import asyncio
import os

import pandas as pd
from databricks.sdk import WorkspaceClient
from databricks_ai_bridge.genie import GenieResponse
from databricks_langchain.genie import Genie
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langgraph.types import Command

from .log import logger
from .state import SandsAgentState
from .workspace import user_workspace_client

GENIE_SPACE_ID: str = os.environ.get(
    "GENIE_SPACE_ID", "01f153992389158da23cbf54fd8eb89d"
)


def _format_genie_response(answer: GenieResponse) -> str:
    """Render a GenieResponse as structured Markdown the LLM can reason over.

    Surfaces: data result, Genie's natural-language summary, Genie's
    interpretation of the question, the generated SQL, and suggested follow-up
    questions. The conversation_id is captured into graph state and surfaced
    via ``custom_outputs`` instead of in the LLM-visible payload.
    """
    parts: list[str] = []
    result: str | pd.DataFrame = answer.result
    if isinstance(result, pd.DataFrame):
        parts.append("## Result\n\n" + result.to_markdown(index=False))
    elif result:
        parts.append("## Result\n\n" + str(result))
    if answer.text_attachment_content:
        parts.append("## Summary\n\n" + answer.text_attachment_content)
    if answer.description:
        parts.append("## Genie's interpretation of the question\n\n" + answer.description)
    if answer.query:
        parts.append("## SQL Genie ran\n\n```sql\n" + answer.query.strip() + "\n```")
    if answer.suggested_questions:
        suggestions: str = "\n".join(f"- {q}" for q in answer.suggested_questions)
        parts.append("## Related questions Genie suggests\n\n" + suggestions)
    return "\n\n".join(parts) if parts else "(Genie returned no result)"


def create_genie_tool(
    space_id: str = GENIE_SPACE_ID,
    *,
    name: str = "genie_tool",
    description: str | None = None,
) -> BaseTool:
    """Build a Genie LangChain tool bound to a specific Genie space.

    Args:
        space_id: Genie space ID to query. Defaults to ``$GENIE_SPACE_ID``.
        name: Tool name exposed to the LLM.
        description: Tool description exposed to the LLM. If ``None``, falls
            back to the default sales/pricing analytics description.

    Returns:
        A LangChain ``BaseTool`` that returns ``Command`` updates against
        ``SandsAgentState``.
    """
    default_description: str = (
        "Answer a sales / pricing / margin / promotion question by querying "
        "a Databricks Genie space. Use whenever the user asks about data the "
        "Genie space could surface (revenue, units, margin, price, promo "
        "lift, store/channel comparisons). Returns Markdown containing the "
        "data result, Genie's natural-language summary, the SQL it ran, and "
        "any related follow-up questions Genie suggests."
    )

    @tool(name, description=description or default_description)
    async def _genie_tool(
        question: str,
        runtime: ToolRuntime[None, SandsAgentState],
    ) -> Command:
        logger.info("genie_tool | space={} q={!r}", space_id, question)
        client: WorkspaceClient = user_workspace_client()
        genie: Genie = Genie(space_id=space_id, client=client)
        try:
            # `Genie.ask_question` polls synchronously; run in a worker thread
            # so we don't block the event loop while waiting for SQL execution.
            answer: GenieResponse = await asyncio.to_thread(
                genie.ask_question, question
            )
        except Exception as exc:
            logger.exception("genie_tool failed: {}", exc)
            raise

        text: str = _format_genie_response(answer)
        logger.info(
            "genie_tool answer | conversation_id={} result_type={} suggestions={} len={}",
            answer.conversation_id,
            type(answer.result).__name__,
            len(answer.suggested_questions or []),
            len(text),
        )
        return Command(
            update={
                "genie_conversation_id": answer.conversation_id,
                "messages": [
                    ToolMessage(content=text, tool_call_id=runtime.tool_call_id)
                ],
            }
        )

    return _genie_tool


genie_tool: BaseTool = create_genie_tool()
