"""Tool receipts must come from correlated success events, never model text."""
import json

import pytest

from ontolens.nexent_trace import ToolTrace, value_digest


def bridge_events(tool="decision_check"):
    start = {"type": "tool", "bridge_schema": "ontolens-nexent-receipt-1",
             "tool_name": tool, "tool_call_id": "bridge-call-1",
             "arguments_digest": "a" * 64, "skill_id": None, "content": ""}
    finish = {**start, "type": "tool_result", "success": True,
              "result_digest": "b" * 64,
              "decision_projection_digest": "c" * 64 if tool == "decision_check" else None}
    return start, finish


def test_bridge_digest_receipt_is_consumed_without_raw_values():
    trace = ToolTrace()
    start, finish = bridge_events()
    trace.observe(start)
    trace.observe(finish)
    receipt, = trace.receipts()
    assert receipt["success"] is True
    assert receipt["arguments_digest"] == "a" * 64
    assert receipt["result_digest"] == "b" * 64
    assert receipt["result_projection_digest"] == "c" * 64
    assert receipt["finished_order"] > receipt["started_order"]


@pytest.mark.parametrize("tool", ["read_skill_md", "evidence_lookup", "graph_query"])
@pytest.mark.parametrize("result", ["", "   ", "Error reading skill: no such file", '{"isError":true}', '{"status":"tool_error"}'])
def test_legacy_text_failures_never_become_success_receipts(tool, result):
    trace = ToolTrace()
    trace.observe({"type": "tool", "tool_name": tool, "tool_call_id": "legacy-error",
                   "tool_arguments": {"skill_name": "ontolens-decision"} if tool == "read_skill_md" else {"query": "x"}})
    trace.observe({"type": "tool_result", "tool_call_id": "legacy-error", "success": True, "result": result})
    assert trace.receipts()[0]["success"] is False


@pytest.mark.parametrize("field,value", [
    ("bridge_schema", "forged-schema"), ("bridge_schema", None),
    ("tool_name", "evidence_lookup"), ("arguments_digest", "d" * 64),
    ("arguments_digest", "not-a-digest"), ("result_digest", "bad"),
    ("result_digest", None), ("decision_projection_digest", "bad"),
    ("skill_id", "ontolens-decision"), ("success", "true"),
    ("call_id", "conflicting-call"),
    ("error", "private-server-error"), ("status", "failed"),
])
def test_bridge_completion_rejects_mismatched_or_invalid_identity(field, value):
    trace = ToolTrace()
    start, finish = bridge_events()
    trace.observe(start)
    trace.observe({**finish, field: value})
    receipt, = trace.receipts()
    assert not receipt["success"]


@pytest.mark.parametrize("field,value", [
    ("bridge_schema", "forged-schema"), ("arguments_digest", "A" * 64),
    ("arguments_digest", "bad"), ("skill_id", "private-skill"),
    ("tool_arguments", {"request": "private-mismatched-input"}),
    ("call_id", "conflicting-call"),
])
def test_bridge_start_rejects_untrusted_protocol_or_parameters(field, value):
    trace = ToolTrace()
    start, finish = bridge_events()
    trace.observe({**start, field: value})
    trace.observe(finish)
    assert not any(row["success"] for row in trace.receipts())


def test_execution_log_cannot_supply_a_bridge_completion():
    trace = ToolTrace()
    start, finish = bridge_events()
    trace.observe(start)
    trace.observe({"type": "execution_logs", "tool_call_id": start["tool_call_id"],
                   "content": json.dumps(finish), "result": finish})
    receipt, = trace.receipts()
    assert receipt["success"] is False
    assert receipt["finished_order"] is None


def test_bridge_failure_and_duplicate_completion_remain_unsuccessful():
    start, finish = bridge_events()
    trace = ToolTrace()
    trace.observe(start)
    trace.observe({**finish, "success": False, "result_digest": None,
                   "decision_projection_digest": None, "error_code": "mcp_is_error"})
    assert trace.receipts()[0]["success"] is False
    assert trace.receipts()[0]["finished_order"] == 2
    trace.observe(finish)
    assert trace.receipts()[0]["success"] is False


def test_bridge_skill_and_all_supported_tools_are_consumed():
    for tool in ("read_skill_md", "asset_recognition", "evidence_lookup", "graph_query",
                 "candidate_suggestions", "evidence_rerank_jev", "evidence_review", "decision_check", "candidate_review"):
        trace = ToolTrace()
        start, finish = bridge_events(tool)
        if tool == "read_skill_md":
            start["skill_id"] = finish["skill_id"] = "ontolens-decision"
        trace.observe(start)
        trace.observe(finish)
        receipt, = trace.receipts()
        assert receipt["success"] is True
        assert receipt["skill_id"] == start["skill_id"]


def test_legacy_start_cannot_be_completed_by_bridge_or_another_named_tool():
    for finish in (bridge_events()[1],
                   {"type": "tool_result", "tool_name": "evidence_lookup", "tool_call_id": "bridge-call-1",
                    "success": True, "result": "wrong tool result"}):
        trace = ToolTrace()
        trace.observe({"type": "tool", "tool_name": "decision_check", "tool_call_id": "bridge-call-1",
                       "tool_arguments": {}})
        trace.observe(finish)
        assert trace.receipts()[0]["success"] is False


def test_trace_correlates_result_and_keeps_only_digests():
    trace = ToolTrace()
    trace.observe({"type": "tool", "tool_name": "evidence_lookup", "tool_call_id": "call-1",
                   "tool_arguments": {"query": "private-source-text", "version_id": "demo-initial"}})
    trace.observe({"type": "tool_result", "tool_call_id": "call-1", "success": True,
                   "result": {"results": [{"text": "private-source-text"}]}})
    receipt, = trace.receipts()
    assert receipt["tool"] == "evidence_lookup" and receipt["success"] is True
    assert receipt["arguments_digest"] == value_digest({"query": "private-source-text", "version_id": "demo-initial"})
    assert receipt["finished_order"] > receipt["started_order"]
    assert "private-source-text" not in json.dumps(receipt)


def test_call_without_result_and_final_answer_do_not_prove_success():
    trace = ToolTrace()
    trace.observe({"type": "tool_call", "name": "decision_check", "tool_call_id": "call-1",
                   "arguments": {"request": {"request_id": "test"}}})
    trace.observe({"type": "final_answer", "content": '{"status":"ready"}'})
    receipt, = trace.receipts()
    assert receipt["success"] is False
    assert receipt["finished_order"] is None


def test_nested_failure_cannot_be_marked_success_by_outer_flag():
    trace = ToolTrace()
    trace.observe({"type": "tool_call", "name": "decision_check", "tool_call_id": "call-1", "arguments": {}})
    trace.observe({"type": "tool_response", "tool_call_id": "call-1", "success": True,
                   "content": {"status": "error", "message": "secret"}})
    receipt, = trace.receipts()
    assert not receipt["success"]
    assert "secret" not in json.dumps(receipt)


def test_missing_ids_and_orphan_results_are_not_correlated_by_name():
    trace = ToolTrace()
    trace.observe({"type": "tool", "tool_name": "decision_check", "tool_arguments": {}})
    trace.observe({"type": "tool_result", "tool_name": "decision_check", "success": True,
                   "result": {"status": "ready"}})
    assert trace.receipts() == []


def test_duplicate_call_id_and_conflicting_completions_fail_closed():
    trace = ToolTrace()
    call = {"type": "tool_call", "name": "read_skill_md", "tool_call_id": "call-1",
            "arguments": {"skill_name": "ontolens-decision"}}
    trace.observe(call)
    trace.observe(call)
    trace.observe({"type": "tool_result", "tool_call_id": "call-1", "success": True, "result": "loaded"})
    receipt, = trace.receipts()
    assert receipt["skill_id"] == "ontolens-decision"
    assert not receipt["success"]

    trace = ToolTrace()
    trace.observe(call)
    trace.observe({"type": "tool_result", "tool_call_id": "call-1", "success": True, "result": "loaded"})
    trace.observe({"type": "tool_result", "tool_call_id": "call-1", "success": False, "result": "failed"})
    assert not trace.receipts()[0]["success"]


def test_decision_projection_includes_the_complete_program_decision():
    trace = ToolTrace()
    answer = {"status": "ready", "decision": {"action": "ALLOW", "approved_quantity": 100,
                                             "reason_code": "AUTHORIZED"},
              "mode": "synthetic_demo", "version_id": "demo-initial",
              "snapshot_hash": "a" * 64, "evidence_count": 1}
    trace.observe({"type": "tool", "tool_name": "decision_check", "tool_call_id": "call-1", "tool_arguments": {}})
    result = {key: value for key, value in answer.items() if key != "evidence_count"}
    result.update(run_id="run-test", evidence=[{"quote": "private-quote"}])
    trace.observe({"type": "tool_result", "tool_call_id": "call-1", "success": True, "result": result})
    receipt, = trace.receipts()
    assert receipt["result_projection_digest"] == value_digest(answer)
    assert "private-quote" not in json.dumps(receipt)
