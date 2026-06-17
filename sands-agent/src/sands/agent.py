"""Sales/pricing analytics agent — MLflow ResponsesAgent surface.

Wraps the compiled LangGraph from `graph.py` (`create_graph()`) in MLflow's
Responses API and the Agent Server's invoke/stream endpoints, and configures
MLflow tracing. The graph itself (model + Genie tool + state) lives in
`graph.py`.

The async path is primary. `apredict` / `apredict_stream` are decorated with
``@mlflow.trace`` (span_type=AGENT) so MLflow autolog binds nested LangChain
spans to the same trace; ``mlflow.langchain.autolog(run_tracer_inline=True)``
keeps the callback handler in-task so it doesn't lose trace context when
LangGraph fans out tools.

Per-invocation state — the Genie conversation id — flows through the LangGraph
graph state (``SandsAgentState``) via ``Command(update=...)`` from the tool.
The MLflow trace id is captured directly in ``apredict``. Both are surfaced
through ``ResponsesAgentResponse.custom_outputs``.

Exposed via the MLflow Agent Server's ``@invoke`` / ``@stream`` decorators.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncGenerator

import mlflow
from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.graph.state import CompiledStateGraph
from mlflow.entities.span import SpanType
from mlflow.genai.agent_server import invoke, stream
from mlflow.models import set_model
from mlflow.pyfunc import ResponsesAgent
from mlflow.types.responses import (
    ResponsesAgentRequest,
    ResponsesAgentResponse,
    ResponsesAgentStreamEvent,
    create_text_delta,
    output_to_responses_items_stream,
    to_chat_completions_input,
)

from .graph import create_graph
from .log import logger
from .models import create_model
from .workspace import user_workspace_client

# `run_tracer_inline=True` dispatches LangChain callbacks in the same asyncio
# task, preserving the `@mlflow.trace` context. Without it, the autolog
# callback handler hops to a thread pool and the nested spans land in a
# detached trace. See dao-ai's apps/handlers.py for the same setting.
mlflow.langchain.autolog(run_tracer_inline=True)
logger.info("mlflow.langchain.autolog enabled (run_tracer_inline=True)")

# Bind the active experiment and its trace storage location in one call.
#
# Experiment: prefer MLFLOW_EXPERIMENT_ID, injected from the `experiment` app
# resource (resources/app.yml). Attaching the experiment as an app resource is
# what grants this service principal CAN_EDIT on it, so set_experiment-by-id
# succeeds without a manual GRANT. MLFLOW_EXPERIMENT_NAME is a dev fallback.
#
# Trace storage: when TRACE_CATALOG / TRACE_SCHEMA are set, we pass a
# UnityCatalog trace_location to set_experiment. This is MLflow's supported
# path (set_destination(UCSchemaLocation) is deprecated and, on this runtime,
# fails to create the OTel tables). It auto-creates the OTel-format trace
# tables (`<TRACE_TABLE_PREFIX>_otel_spans`, `_otel_logs`, `_otel_metrics`,
# `_otel_annotations`, `_trace_metadata`, `_trace_unified`) in the UC schema on
# first write. A UC trace location can only be bound once: binding an as-yet
# unbound experiment (as DABs creates it) succeeds; re-binding to a different
# location would fail. UC-backed tracing sidesteps the Apps egress restriction
# that blocks artifact uploads and makes spans SQL-queryable. Access to the
# trace data is governed by UC table privileges on the schema (see
# resources/schema.yml), not by experiment ACLs.
_experiment_id: str | None = os.environ.get("MLFLOW_EXPERIMENT_ID")
_experiment_name: str | None = os.environ.get("MLFLOW_EXPERIMENT_NAME")
_trace_catalog: str | None = os.environ.get("TRACE_CATALOG")
_trace_schema: str | None = os.environ.get("TRACE_SCHEMA")
# Without an explicit prefix, MLflow names the OTel tables `<experiment_id>_*`
# (noisy numeric names). TRACE_TABLE_PREFIX gives them readable names like
# `sands_dev_otel_spans`. The prefix is part of the immutable trace location,
# so changing it requires binding a fresh (trace-free) experiment.
_trace_table_prefix: str | None = os.environ.get("TRACE_TABLE_PREFIX")

_trace_location = None
if _trace_catalog and _trace_schema:
    from mlflow.entities.trace_location import UnityCatalog

    _trace_location = UnityCatalog(
        catalog_name=_trace_catalog,
        schema_name=_trace_schema,
        table_prefix=_trace_table_prefix or None,
    )

if _experiment_id:
    mlflow.set_experiment(experiment_id=_experiment_id, trace_location=_trace_location)
    logger.info(
        "mlflow experiment set by id={} trace_location={}",
        _experiment_id,
        f"UC[{_trace_catalog}.{_trace_schema}]" if _trace_location else "default",
    )
elif _experiment_name:
    mlflow.set_experiment(experiment_name=_experiment_name, trace_location=_trace_location)
    logger.info(
        "mlflow experiment set by name={} trace_location={}",
        _experiment_name,
        f"UC[{_trace_catalog}.{_trace_schema}]" if _trace_location else "default",
    )
else:
    logger.warning("no MLFLOW_EXPERIMENT_ID/NAME set — traces use the default experiment")


def _build_custom_outputs(
    trace_id: str | None,
    genie_conversation_id: str | None,
) -> dict[str, Any]:
    """Build a custom_outputs dict from collected values, dropping nulls."""
    payload: dict[str, Any] = {}
    if trace_id:
        payload["trace_id"] = trace_id
    if genie_conversation_id:
        payload["genie_conversation_id"] = genie_conversation_id
    return payload


class SandsResponsesAgent(ResponsesAgent):
    """Bridges the LangGraph compiled agent to MLflow's Responses API surface.

    The graph is built **per request** (``_build_graph``) so the chat model is
    bound to the caller's on-behalf-of-user identity: ``user_workspace_client``
    resolves the forwarded end-user token from the live request headers, and the
    Genie tool resolves the same way at call time — so inference and data access
    run as the same user. Building per request is required because the OBO token
    only exists inside a request; the ``create_agent`` recompile is the cost of
    that. (If recompile cost ever matters, cache by token or rebind just the
    model — see the design note in the vault.)

    The async methods are primary. The sync ``predict`` / ``predict_stream``
    overrides delegate by running the async path on a fresh event loop — kept
    for compatibility with the base class contract; the Agent Server hits
    ``apredict`` / ``apredict_stream`` directly via the async invoke/stream
    decorators below.
    """

    def _build_graph(self) -> CompiledStateGraph:
        """Compile the graph for this request, with an OBO-bound chat model."""
        client = user_workspace_client()
        return create_graph(chat_model=create_model(client=client))

    @mlflow.trace(span_type=SpanType.AGENT, name="sands_apredict")
    async def apredict(
        self, request: ResponsesAgentRequest
    ) -> ResponsesAgentResponse:
        trace_id: str | None = mlflow.get_active_trace_id()
        collected: dict[str, Any] = {}
        logger.info(
            "apredict | input_items={} trace_id={}",
            len(request.input),
            trace_id,
        )
        graph: CompiledStateGraph = self._build_graph()
        outputs: list = []
        async for event in self._astream(graph, request, collected):
            if event.type == "response.output_item.done":
                outputs.append(event.item)
        custom_outputs: dict[str, Any] = _build_custom_outputs(
            trace_id, collected.get("genie_conversation_id")
        )
        logger.info(
            "apredict done | output_items={} custom_outputs={}",
            len(outputs),
            custom_outputs,
        )
        return ResponsesAgentResponse(output=outputs, custom_outputs=custom_outputs)

    @mlflow.trace(span_type=SpanType.AGENT, name="sands_apredict_stream")
    async def apredict_stream(
        self, request: ResponsesAgentRequest
    ) -> AsyncGenerator[ResponsesAgentStreamEvent, None]:
        trace_id: str | None = mlflow.get_active_trace_id()
        collected: dict[str, Any] = {}
        logger.info(
            "apredict_stream | input_items={} trace_id={}",
            len(request.input),
            trace_id,
        )
        graph: CompiledStateGraph = self._build_graph()
        last_message_event: ResponsesAgentStreamEvent | None = None
        async for event in self._astream(graph, request, collected):
            if (
                event.type == "response.output_item.done"
                and getattr(event.item, "type", None) == "message"
            ):
                last_message_event = event
            yield event

        # Sandwich a duplicate terminal event carrying custom_outputs so
        # streaming consumers receive trace_id + conversation_id without
        # waiting for the full response. Only emitted when the final
        # message item exists — never attached to a tool-call item.
        custom_outputs: dict[str, Any] = _build_custom_outputs(
            trace_id, collected.get("genie_conversation_id")
        )
        if custom_outputs and last_message_event is not None:
            yield ResponsesAgentStreamEvent(
                type="response.output_item.done",
                item=last_message_event.item,
                custom_outputs=custom_outputs,
            )
        logger.info("apredict_stream done | custom_outputs={}", custom_outputs)

    async def _astream(
        self,
        graph: CompiledStateGraph,
        request: ResponsesAgentRequest,
        collected: dict[str, Any],
    ) -> AsyncGenerator[ResponsesAgentStreamEvent, None]:
        """Stream LangGraph events as MLflow Responses events.

        ``stream_mode=["updates", "messages"]`` gives us both granularities:

        - ``updates`` — complete node outputs. We emit each as a
          ``response.output_item.done`` (function calls, tool outputs, the final
          message) and capture the Genie conversation id. This is what the
          non-streaming ``apredict`` collects.
        - ``messages`` — per-token LLM chunks. We emit each as a
          ``response.output_text.delta`` keyed by the chunk id, which matches
          the final message item's id, so streaming consumers render the answer
          token-by-token without double-rendering it.
        """
        cc_msgs: list[dict] = to_chat_completions_input(
            [item.model_dump() for item in request.input]
        )
        async for stream_mode, data in graph.astream(
            {"messages": cc_msgs}, stream_mode=["updates", "messages"]
        ):
            if stream_mode == "updates":
                for node_data in data.values():
                    if (conv := node_data.get("genie_conversation_id")) is not None:
                        collected["genie_conversation_id"] = conv
                    messages: list = node_data.get("messages", [])
                    # Tool output must be a JSON string to serialize as an item.
                    for msg in messages:
                        if isinstance(msg, ToolMessage) and not isinstance(
                            msg.content, str
                        ):
                            msg.content = json.dumps(msg.content)
                    for item in output_to_responses_items_stream(messages):
                        yield item
            elif stream_mode == "messages":
                chunk = data[0]
                if isinstance(chunk, AIMessageChunk) and chunk.content:
                    yield ResponsesAgentStreamEvent(
                        **create_text_delta(delta=chunk.content, item_id=chunk.id)
                    )

    def predict(self, request: ResponsesAgentRequest) -> ResponsesAgentResponse:
        return asyncio.run(self.apredict(request))

    def predict_stream(self, request: ResponsesAgentRequest):
        async def _drain() -> list[ResponsesAgentStreamEvent]:
            return [event async for event in self.apredict_stream(request)]

        for event in asyncio.run(_drain()):
            yield event


AGENT: SandsResponsesAgent = SandsResponsesAgent()
set_model(AGENT)
logger.info("ResponsesAgent registered via mlflow.set_model")


@invoke()
async def _invoke(request: ResponsesAgentRequest) -> ResponsesAgentResponse:
    return await AGENT.apredict(request)


@stream()
async def _stream(
    request: ResponsesAgentRequest,
) -> AsyncGenerator[ResponsesAgentStreamEvent, None]:
    async for event in AGENT.apredict_stream(request):
        yield event


logger.info("async invoke/stream endpoints registered with AgentServer")
