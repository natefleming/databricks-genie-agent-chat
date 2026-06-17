"""Agent graph state schema.

Extends LangChain's ``AgentState`` TypedDict with a ``genie_conversation_id``
field. The genie tool writes this via ``Command(update=...)`` so it flows
through the graph and is readable from the ``updates`` stream in
``SandsResponsesAgent``, which surfaces it as
``ResponsesAgentResponse.custom_outputs``.
"""

from __future__ import annotations

from typing import NotRequired

from langchain.agents import AgentState


class SandsAgentState(AgentState):
    """Graph state for the sands agent; extends LangChain's AgentState."""

    genie_conversation_id: NotRequired[str | None]
