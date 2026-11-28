"""Bounded, content-minimized receipts for explicitly correlated tool results."""
from __future__ import annotations

import copy
import hashlib
import json
import re

from ontolens.nexent_receipt_bridge import BRIDGE_SCHEMA, SKILLS, TOOLS, _decode_result, _successful


_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FAILURE = {"error", "failed", "tool_error", "unavailable"}


def value_digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _identifier(value: object) -> str | None:
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def _digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _decision_projection(result: object) -> dict | None:
    if not isinstance(result, dict) or not isinstance(result.get("evidence"), list):
        return None
    fields = ("status", "decision", "mode", "version_id", "snapshot_hash")
    if any(name not in result for name in fields):
        return None
    return {**{name: result[name] for name in fields}, "evidence_count": len(result["evidence"])}


class ToolTrace:
    """A start event alone never establishes a successful tool invocation.

    Unknown stream formats intentionally produce no successful receipts. The
    caller must verify the deployed protocol before declaring orchestration ready.
    """

    def __init__(self):
        self._calls: dict[str, dict] = {}
        self._protocol: dict[str, str | None] = {}
        self._invalid: set[str] = set()
        self._order = 0

    def observe(self, event: dict) -> None:
        self._order += 1
        kind = event.get("type")
        call_id = _identifier(event.get("tool_call_id") or event.get("call_id"))
        if call_id is None:
            return
        if (event.get("tool_call_id") and event.get("call_id")
                and event["tool_call_id"] != event["call_id"]):
            if call_id in self._calls:
                self._invalid.add(call_id)
            return
        if kind in {"tool", "tool_call"}:
            name = event.get("tool_name") or event.get("name")
            arguments = event.get("tool_arguments", event.get("arguments"))
            if call_id in self._calls:
                self._invalid.add(call_id)
                return
            if name not in TOOLS:
                return
            protocol = event.get("bridge_schema")
            if "bridge_schema" in event:
                argument_digest = event.get("arguments_digest")
                skill_id = event.get("skill_id")
                if (protocol != BRIDGE_SCHEMA or not _digest(argument_digest)
                        or (skill_id is not None and (name != "read_skill_md" or skill_id not in SKILLS))
                        or (arguments is not None and (not isinstance(arguments, dict)
                            or value_digest(arguments) != argument_digest))):
                    return
            else:
                if not isinstance(arguments, dict):
                    return
                argument_digest = value_digest(arguments)
                skill_id = _identifier(arguments.get("skill_name")) if name == "read_skill_md" else None
            if len(self._calls) >= 128:
                raise ValueError("tool_trace_limit")
            self._protocol[call_id] = protocol
            self._calls[call_id] = {
                "call_id": call_id, "tool": name, "arguments_digest": argument_digest,
                "skill_id": skill_id,
                "success": False, "started_order": self._order, "finished_order": None,
                "result_digest": None, "result_projection_digest": None,
            }
            return
        if kind not in {"tool_result", "tool_response"} or call_id not in self._calls:
            return
        call = self._calls[call_id]
        if call["finished_order"] is not None:
            self._invalid.add(call_id)
            return
        protocol = self._protocol[call_id]
        if (event.get("bridge_schema") != protocol
                or (event.get("tool_name", event.get("name")) is not None
                    and event.get("tool_name", event.get("name")) != call["tool"])):
            self._invalid.add(call_id)
            return
        if protocol == BRIDGE_SCHEMA:
            result_digest = event.get("result_digest")
            projection = event.get("decision_projection_digest")
            if (kind != "tool_result" or event.get("tool_name") != call["tool"]
                    or event.get("arguments_digest") != call["arguments_digest"]
                    or event.get("skill_id") != call["skill_id"]
                    or type(event.get("success")) is not bool
                    or (result_digest is not None and not _digest(result_digest))
                    or (event["success"] and not _digest(result_digest))
                    or (projection is not None and (call["tool"] != "decision_check" or not _digest(projection)))):
                self._invalid.add(call_id)
                return
            call.update(success=bool(event["success"] and not event.get("error_code")
                                    and not event.get("error") and event.get("status") not in _FAILURE),
                        finished_order=self._order, result_digest=result_digest,
                        result_projection_digest=projection)
            return
        result = event.get("result", event.get("content"))
        succeeded = event.get("success") is True or event.get("status") in {"success", "completed"}
        if not _successful(_decode_result(result)) or event.get("error") or event.get("status") in _FAILURE:
            succeeded = False
        if isinstance(result, dict) and (
                result.get("isError") is True or result.get("error") or result.get("status") in _FAILURE):
            succeeded = False
        call.update(success=bool(succeeded), finished_order=self._order,
                    result_digest=value_digest(result))
        if call["tool"] == "decision_check":
            projection = _decision_projection(result)
            if projection is not None:
                call["result_projection_digest"] = value_digest(projection)

    def receipts(self) -> list[dict]:
        result = copy.deepcopy(list(self._calls.values()))
        for row in result:
            if row["call_id"] in self._invalid:
                row["success"] = False
        return result
