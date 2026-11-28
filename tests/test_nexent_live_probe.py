import json

import pytest

from scripts.probe_nexent_live import SYNTHETIC_REQUEST, agent_run_checks
from ontolens.nexent_trace import ToolTrace, value_digest


def tool_receipts(result, request=None, skill_name="ontolens-decision"):
    request = dict(SYNTHETIC_REQUEST if request is None else request)
    trace = ToolTrace()
    calls = [
        ("read_skill_md", {"skill_name": skill_name}, "skill loaded"),
        ("evidence_lookup", {"query": request["requester_id"], "version_id": request["version_id"]}, {"results": [1]}),
        ("graph_query", {"requester_id": request["requester_id"], "lot_id": request["lot_id"],
                         "cabinet_id": request["destination_cabinet_id"], "version_id": request["version_id"]}, {"edges": [1]}),
        ("decision_check", {"request": request}, result),
    ]
    for i, (tool, arguments, output) in enumerate(calls):
        trace.observe({"type": "tool", "tool_name": tool, "tool_call_id": f"call-{i}",
                       "tool_arguments": arguments})
        trace.observe({"type": "tool_result", "tool_call_id": f"call-{i}",
                       "success": True, "result": output})
    return trace.receipts()


@pytest.fixture
def observed_run():
    result = {
        "status": "ready", "mode": "synthetic_demo", "version_id": "demo-initial",
        "snapshot_hash": "a" * 64, "decision": {"action": "ALLOW", "approved_quantity": 100},
        "evidence": [{"source_id": "synthetic"}],
    }
    answer = {key: value for key, value in result.items() if key != "evidence"}
    answer["evidence_count"] = 1
    run = {
        "status": "ready", "model_request_sent": True,
        "tool_calls": {"read_skill_md": 1, "evidence_lookup": 1, "graph_query": 1, "decision_check": 1},
        "tool_receipts": tool_receipts(result),
        "text": json.dumps(answer),
    }
    return result, answer, run


def test_live_agent_receipt_requires_skill_trace_and_program_result(observed_run):
    result, _, run = observed_run
    checks = agent_run_checks(run, result)
    assert checks and all(checks.values())
    run["tool_calls"].pop("read_skill_md")
    assert not agent_run_checks(run, result)["skill_read_observed"]


def test_isolated_request_and_skill_version_are_bound_without_default_overrides(observed_run):
    result, _, run = observed_run
    request = {**SYNTHETIC_REQUEST, "request_id": "T5-DENY", "requester_id": "stu03"}
    skill_name = "ontolens-submission-decision-20261126"
    run["tool_receipts"] = tool_receipts(result, request, skill_name)
    run["tool_receipts"][0]["skill_id"] = None
    checks = agent_run_checks(run, result, request=request, skill_name=skill_name,
                              skill_result_digest=value_digest("skill loaded"))
    assert all(checks.values())
    assert not agent_run_checks(run, result, request=request, skill_name=skill_name,
                                skill_result_digest="0" * 64)["skill_read_observed"]
    assert not agent_run_checks(run, result)["required_mcp_calls_observed"]


def test_actual_boundary_receipts_satisfy_live_probe_checks(observed_run):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from ontolens.nexent_receipt_bridge import wrap_tool_for_observer
    from scripts.probe_nexent_live import SYNTHETIC_REQUEST

    result, _, run = observed_run
    trace = ToolTrace()
    observer = SimpleNamespace(_append_message=lambda payload: trace.observe(json.loads(payload)),
                               tool_call_context=lambda _: nullcontext())
    calls = [
        ("read_skill_md", {"skill_name": "ontolens-decision"}, "skill loaded"),
        ("evidence_lookup", {"query": "stu01", "version_id": "demo-initial"}, {"results": [1]}),
        ("graph_query", {"requester_id": "stu01", "lot_id": "lot_eth", "cabinet_id": "cab_flam",
                         "version_id": "demo-initial"}, {"edges": [1]}),
        ("decision_check", {"request": dict(SYNTHETIC_REQUEST)}, result),
    ]
    for name, arguments, output in calls:
        tool = SimpleNamespace(name=name, inputs={key: {} for key in arguments},
                               forward=lambda **kwargs: output)
        assert wrap_tool_for_observer(tool, observer)
        tool.forward(**arguments)
    run["tool_receipts"] = trace.receipts()
    assert all(agent_run_checks(run, result).values())
    run["tool_receipts"][-1]["result_projection_digest"] = "0" * 64
    assert not agent_run_checks(run, result)["answer_matches_program_result"]


@pytest.mark.parametrize("key, value", [
    ("decision", {"action": "DENY"}),
    ("snapshot_hash", "b" * 64),
    ("version_id", "archived"),
    ("evidence_count", True),
])
def test_live_agent_rejects_answer_changed_from_reference(observed_run, key, value):
    result, answer, run = observed_run
    answer[key] = value
    run["text"] = json.dumps(answer)
    assert not agent_run_checks(run, result)["answer_matches_program_result"]


def test_tool_names_without_confirmed_results_never_pass(observed_run):
    result, _, run = observed_run
    run.pop("tool_receipts")
    checks = agent_run_checks(run, result)
    assert not checks["skill_read_observed"]
    assert not checks["required_mcp_calls_observed"]
    assert not checks["answer_matches_program_result"]


@pytest.mark.parametrize("tool", ["read_skill_md", "evidence_lookup", "graph_query", "decision_check"])
def test_wrong_arguments_or_failed_call_cannot_be_hidden_by_correct_answer(observed_run, tool):
    result, _, run = observed_run
    receipt = next(row for row in run["tool_receipts"] if row["tool"] == tool)
    receipt["arguments_digest"] = "0" * 64
    assert not all(agent_run_checks(run, result).values())
    run["tool_receipts"] = tool_receipts(result)
    next(row for row in run["tool_receipts"] if row["tool"] == tool)["success"] = False
    assert not all(agent_run_checks(run, result).values())


def test_wrong_result_or_wrong_order_is_rejected(observed_run):
    result, _, run = observed_run
    decision = run["tool_receipts"][-1]
    decision["result_projection_digest"] = "0" * 64
    assert not agent_run_checks(run, result)["answer_matches_program_result"]
    run["tool_receipts"] = tool_receipts(result)
    run["tool_receipts"][-1]["started_order"] = 1
    assert not agent_run_checks(run, result)["required_mcp_calls_observed"]


def test_live_agent_identifies_incomplete_and_fenced_answer(observed_run):
    result, _, run = observed_run
    run["text"] = "```json\n" + run["text"] + "\n```"
    assert all(agent_run_checks(run, result).values())
    run["model_request_sent"] = False
    assert not agent_run_checks(run, result)["model_request_completed"]
    run["text"] = "模型称核验通过"
    assert not agent_run_checks(run, result)["answer_matches_program_result"]
