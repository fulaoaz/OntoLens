"""Standalone, content-minimized receipts at Nexent's actual tool boundary.

The installer copies this stdlib-only module into the pinned SDK environment.
No model output or execution log is interpreted as a receipt. ``success`` means
the real invocation returned usable data, not that a business request was allowed.
"""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid


BRIDGE_SCHEMA = "ontolens-nexent-receipt-1"
TOOLS = frozenset({"read_skill_md", "asset_recognition", "evidence_lookup", "graph_query",
                   "candidate_suggestions", "evidence_rerank_jev", "decision_check",
                   "candidate_review", "evidence_review"})
SKILLS = frozenset({"ontolens-intake", "ontolens-evidence", "ontolens-decision"})
_FAILURE = frozenset({"error", "failed", "tool_error", "unavailable"})
_ERROR_TEXT = re.compile(r"^\s*(?:\[error\]|error(?:\s+reading\s+skill)?\s*:)", re.I)
_CURRENT: ContextVar[dict | None] = ContextVar("ontolens_receipt_call", default=None)


class MCPToolResultError(RuntimeError):
    """A sanitized MCP protocol error; the raw error body stays out of receipts."""


def value_digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    if len(encoded) > 8 * 1024 * 1024:
        raise ValueError("receipt_value_too_large")
    return hashlib.sha256(encoded).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode_result(value: object) -> object:
    if isinstance(value, str):
        try:
            return json.loads(value, parse_constant=lambda _: (_ for _ in ()).throw(
                ValueError("nonfinite_json")))
        except (ValueError, TypeError):
            return value
    return value


def inspect_mcp_result(result):
    """Check the raw CallToolResult before mcpadapt can discard its isError flag.

    The patched managed forward copies the current context into the IO thread;
    its mutable call state remains shared with the outer execution wrapper.
    """
    state = _CURRENT.get()
    flag = getattr(result, "isError", None)
    if flag is not None and type(flag) is not bool:
        raise MCPToolResultError("mcp_invalid_error_flag")
    if flag is True:
        raise MCPToolResultError("mcp_is_error")
    structured = getattr(result, "structuredContent", None)
    content = getattr(result, "content", None)
    if structured is not None:
        value = structured
    elif content and getattr(content[0], "type", None) == "text":
        value = _decode_result(content[0].text)
    else:
        raise MCPToolResultError("mcp_result_unavailable")
    if state is not None:
        state["mcp_seen"] = True
        state["mcp_result"] = value
    return result


def _arguments(tool, args, kwargs):
    names = list(getattr(tool, "inputs", {}) or {})
    values = dict(kwargs)
    for index, value in enumerate(args):
        name = names[index] if index < len(names) else f"arg{index}"
        if name in values:
            raise ValueError("duplicate_tool_argument")
        values[name] = value
    return values


def _successful(result):
    if result is None or (isinstance(result, (str, list, dict)) and not result):
        return False
    if isinstance(result, str) and (not result.strip() or _ERROR_TEXT.match(result)):
        return False
    if isinstance(result, dict):
        if result.get("error") or result.get("isError") is True:
            return False
        if result.get("status") in _FAILURE:
            return False
    return True


def _projection(result):
    fields = ("status", "decision", "mode", "version_id", "snapshot_hash")
    if (not isinstance(result, dict) or not isinstance(result.get("evidence"), list)
            or any(field not in result for field in fields)):
        return None
    return {**{field: result[field] for field in fields},
            "evidence_count": len(result["evidence"])}


def _emit(observer, event):
    # Direct serialization avoids changing ProcessType; run.py forwards unknown
    # observer types as JSON SSE and persists them through its generic branch.
    observer._append_message(json.dumps(event, ensure_ascii=False, allow_nan=False))


def wrap_tool_for_observer(tool, observer, agent_name="", *, argument_factory=None):
    """Wrap relevant tools once; return False to retain Nexent's native fallback."""
    name = getattr(tool, "name", None)
    if name not in TOOLS:
        return False
    if getattr(tool, "_tool_call_observer_wrapped", False):
        return True
    original = getattr(tool, "forward", None)
    if not callable(original):
        return False

    def observed_forward(*args, **kwargs):
        # Use actual runtime arguments, never parsed model code or AST guesses.
        arguments = (argument_factory(tool, args, kwargs) if argument_factory
                     else _arguments(tool, args, kwargs))
        arguments_digest = value_digest(arguments)
        skill_id = arguments.get("skill_name") if isinstance(arguments, dict) else None
        if name != "read_skill_md" or skill_id not in SKILLS:
            skill_id = None
        parent = _CURRENT.get()
        base = {"bridge_schema": BRIDGE_SCHEMA, "tool_name": name,
                "tool_call_id": str(uuid.uuid4()), "arguments_digest": arguments_digest,
                "skill_id": skill_id, "started_at": _now(), "content": ""}
        if parent is not None:
            base["parent_call_id"] = parent["call_id"]
        state = {"call_id": base["tool_call_id"], "mcp_seen": False}
        _emit(observer, {**base, "type": "tool"})
        token = _CURRENT.set(state)
        finish = {**base, "type": "tool_result", "success": False,
                  "result_digest": None, "decision_projection_digest": None}
        try:
            with observer.tool_call_context(base["tool_call_id"]):
                returned = original(*args, **kwargs)
            value = state["mcp_result"] if state["mcp_seen"] else _decode_result(returned)
            try:
                finish["result_digest"] = value_digest(value)
                finish["success"] = _successful(value)
                if name == "decision_check" and (projection := _projection(value)) is not None:
                    finish["decision_projection_digest"] = value_digest(projection)
                if not finish["success"]:
                    finish["error_code"] = "result_unavailable_or_failed"
            except (ValueError, TypeError, OverflowError):
                finish["success"] = False
                finish["error_code"] = "result_not_digestible"
            return returned
        except BaseException as error:
            # Preserve original exceptions and cancellation semantics; public
            # events contain fixed error codes, never exception messages.
            finish["error_code"] = (
                str(error) if isinstance(error, MCPToolResultError)
                and str(error) in {"mcp_is_error", "mcp_invalid_error_flag", "mcp_result_unavailable"}
                else "tool_exception")
            raise
        finally:
            _CURRENT.reset(token)
            finish["finished_at"] = _now()
            _emit(observer, finish)

    tool.forward = observed_forward
    tool._tool_call_observer_wrapped = True
    return True
