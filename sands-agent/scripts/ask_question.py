"""Smoke-test the deployed sands app — streaming.

Exercises the live Databricks App end to end — not just /health, but real
*streaming* inference, the Genie tool call, and (optionally) that the MLflow
trace persisted to Unity Catalog. Everything goes through the Databricks SDK
(`WorkspaceClient`) using ambient auth — the app URL via `apps.get`, and the
HTTP calls via `api_client.do(url=..., raw=True)`, which signs the request with
the SDK's credentials and hands back the raw SSE byte stream. No `databricks`
CLI subprocess, no manual HTTP client.

Each question is sent with `{"stream": true}`, so the app drives the
`@stream`/`apredict_stream` path. The agent streams at item granularity — each
`response.output_item.done` SSE frame (a `function_call`, its
`function_call_output`, then the answer `message`) arrives as a separate event,
which the run prints as it lands and asserts it actually received over SSE. The
MLflow trace id comes from the Agent Server's native trace-id event, requested
via the `x-mlflow-return-trace-id` header.

Usage (set DATABRICKS_CONFIG_PROFILE, or pass --profile):
    uv run scripts/ask_question.py                                 # ambient profile, app=sands-agent
    uv run scripts/ask_question.py --profile <profile> --app sands-agent
    uv run scripts/ask_question.py --url https://sands-agent-<workspace_id>.<cloud>.databricksapps.com
    uv run scripts/ask_question.py --verify-trace                  # also confirm the trace landed in UC

Exit code is 0 only if every check passes (CI-friendly).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Iterator

from databricks.sdk import WorkspaceClient
from databricks.sdk.config import Config

GREETING = "hi"
DEFAULT_QUESTION = "top 3 products by revenue"


def _bearer_token(w: WorkspaceClient) -> str:
    """The SDK's ambient bearer token — reused as the OBO X-Forwarded header."""
    header = w.config.authenticate().get("Authorization", "")
    if not header.startswith("Bearer "):
        raise RuntimeError("could not resolve a bearer token from ambient auth")
    return header.split(" ", 1)[1]


def _sse_payloads(stream) -> Iterator[str]:
    """Yield the payload of each `data:` line from an SSE byte stream.

    `stream` is the SDK's `_StreamingResponse` (a BinaryIO) returned under
    `resp["contents"]` when `do(..., raw=True)`. We `read()` it in chunks,
    decode, and line-buffer here.
    """
    buffer = ""
    while True:
        chunk = stream.read(1024)
        if not chunk:
            break
        if isinstance(chunk, bytes):
            chunk = chunk.decode("utf-8", "replace")
        buffer += chunk
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.rstrip("\r")
            if line.startswith("data:"):
                yield line[len("data:") :].strip()


def _ask_stream(w: WorkspaceClient, url: str, token: str, text: str, *, echo: bool = False) -> dict:
    """POST a question with stream=True and consume the SSE stream.

    `api_client.do(url=..., raw=True)` signs the request with ambient creds and
    streams the response; we add the X-Forwarded-Access-Token the app reads for
    on-behalf-of-user Genie calls, plus `x-mlflow-return-trace-id` so the Agent
    Server emits a native trace-id event at the end of the stream.

    The agent streams item-level frames (`response.output_item.done`): a
    `function_call`, its `function_call_output`, then the answer `message`.
    Prints each item as it lands when `echo=True`. Returns the aggregated
    result: final answer text, whether a tool was called, how many item frames
    arrived (proves SSE streaming), and the trace_id.
    """
    resp = w.api_client.do(
        "POST",
        url=f"{url}/responses",
        headers={
            "X-Forwarded-Access-Token": token,
            "x-mlflow-return-trace-id": "true",
        },
        body={"input": [{"role": "user", "content": text}], "stream": True},
        raw=True,
    )
    start = time.perf_counter()
    result = {
        "text": "",
        "tool_called": False,
        "items": 0,
        "trace_id": None,
        "error": None,
        "ttfb_s": None,   # time to first streamed frame
        "elapsed_s": None,  # end-to-end latency
    }
    for payload in _sse_payloads(resp["contents"]):
        if result["ttfb_s"] is None:
            result["ttfb_s"] = time.perf_counter() - start
        if payload == "[DONE]":
            break
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue

        # Bare control events (no "type"): {"error": ...} or the server's
        # native {"trace_id": ...} emitted because we sent the header.
        if "type" not in event:
            if event.get("error"):
                result["error"] = event["error"]
            if event.get("trace_id"):
                result["trace_id"] = event["trace_id"]
            continue

        if event["type"] != "response.output_item.done":
            continue
        result["items"] += 1
        item = event.get("item", {}) or {}
        itype = item.get("type")
        if itype == "function_call":
            result["tool_called"] = True
            if echo:
                print(f"\n  · tool call: {item.get('name', 'genie_tool')}", flush=True)
        elif itype == "message":
            chunk = "".join(c.get("text", "") for c in (item.get("content") or []) if isinstance(c, dict))
            result["text"] += chunk
            if echo and chunk:
                print(chunk, end="", flush=True)

    if echo:
        print()
    result["elapsed_s"] = time.perf_counter() - start
    result["text"] = result["text"].strip()
    return result


def _print_timing(label: str, r: dict) -> None:
    """Print the stopwatch line for a streamed question."""
    elapsed = r.get("elapsed_s")
    ttfb = r.get("ttfb_s")
    if elapsed is None:
        return
    ttfb_str = f", first frame {ttfb:.2f}s" if ttfb is not None else ""
    print(f"  ⏱  {label} latency: {elapsed:.2f}s end-to-end{ttfb_str}")


class _Checks:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))
        if not ok:
            self.failed += 1


def main() -> None:
    ap = argparse.ArgumentParser(description="Smoke-test the deployed sands app (streaming).")
    ap.add_argument("--profile", default=None, help="Databricks config profile (default: ambient — uses DATABRICKS_CONFIG_PROFILE or the DEFAULT profile)")
    ap.add_argument("--app", default="sands-agent", help="App name (default: sands-agent)")
    ap.add_argument("--url", default=None, help="App URL (skips the apps.get lookup)")
    ap.add_argument("--question", default=DEFAULT_QUESTION, help="Data question that should trigger Genie")
    ap.add_argument("--verify-trace", action="store_true", help="Also confirm the trace persisted to UC (needs a warehouse)")
    ap.add_argument("--warehouse-id", default=None, help="SQL warehouse id MLflow reads UC trace tables with (for --verify-trace; default: $MLFLOW_TRACING_SQL_WAREHOUSE_ID)")
    args = ap.parse_args()

    # Ambient auth via the SDK — reads the named profile (or env/default if the
    # profile is unset). A generous timeout covers the synchronous Genie call,
    # which can take ~60s (longer than the SDK default).
    cfg = Config(profile=args.profile) if args.profile else Config()
    cfg.http_timeout_seconds = 300
    w = WorkspaceClient(config=cfg)
    print(f"Resolving app '{args.app}' (profile={args.profile or 'ambient'})...")
    token = _bearer_token(w)
    url = (args.url or w.apps.get(name=args.app).url).rstrip("/")
    print(f"App URL: {url}\n")

    checks = _Checks()
    last_trace_id: str | None = None

    # 1. Health
    try:
        h = w.api_client.do("GET", url=f"{url}/health")
        checks.check("health", h.get("status") == "healthy", str(h)[:80])
    except Exception as e:
        checks.check("health", False, f"{type(e).__name__}: {e}")

    # 2. Greeting (no tool), streamed
    try:
        print("> greeting: ", end="", flush=True)
        r = _ask_stream(w, url, token, GREETING, echo=True)
        checks.check("greeting returns text", bool(r["text"]) and not r["error"], r["error"] or r["text"][:60])
        checks.check("greeting streamed over SSE", r["items"] > 0, f"{r['items']} item frame(s)")
        checks.check("greeting has trace_id", bool(r["trace_id"]), r["trace_id"] or "(missing)")
        _print_timing("greeting", r)
    except Exception as e:
        checks.check("greeting", False, f"{type(e).__name__}: {e}")

    # 3. Data question (Genie tool), streamed
    try:
        print("> data question: ", end="", flush=True)
        r = _ask_stream(w, url, token, args.question, echo=True)
        last_trace_id = r["trace_id"]
        checks.check("data question calls Genie tool", r["tool_called"])
        checks.check("data question returns an answer", bool(r["text"]) and not r["error"], r["error"] or r["text"][:80])
        # Tool-call frame, its output frame, then the answer message — each a
        # separate SSE event, so >1 item proves incremental streaming.
        checks.check("data question streamed incrementally", r["items"] > 1, f"{r['items']} item frames")
        checks.check("data question has trace_id", bool(last_trace_id), last_trace_id or "(missing)")
        _print_timing("data question", r)
    except Exception as e:
        checks.check("data question", False, f"{type(e).__name__}: {e}")

    # 4. Optional: trace persisted to UC
    if args.verify_trace and last_trace_id:
        try:
            import os
            import mlflow

            os.environ.setdefault("MLFLOW_TRACKING_URI", "databricks")
            if args.profile:
                os.environ.setdefault("DATABRICKS_CONFIG_PROFILE", args.profile)
            # Reading UC-backed traces needs a warehouse; use the flag if given.
            if args.warehouse_id:
                os.environ["MLFLOW_TRACING_SQL_WAREHOUSE_ID"] = args.warehouse_id
            trace = mlflow.get_trace(last_trace_id)
            spans = trace.data.spans if trace else []
            has_tool = any("TOOL" in str(s.span_type).upper() for s in spans)
            checks.check("trace persisted to UC", bool(spans), f"{len(spans)} spans")
            checks.check("trace includes a tool span", has_tool)
        except Exception as e:
            checks.check("trace verification", False, f"{type(e).__name__}: {e} (set MLFLOW_TRACING_SQL_WAREHOUSE_ID)")
    elif args.verify_trace:
        checks.check("trace verification", False, "no trace_id captured from inference")

    print()
    if checks.failed:
        print(f"FAILED — {checks.failed} check(s) failed.")
        sys.exit(1)
    print("OK — all checks passed.")


if __name__ == "__main__":
    main()
