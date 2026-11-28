"""Execution-boundary receipts must not contain tool inputs or returned content."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from ontolens import nexent_receipt_bridge as bridge


class Observer:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def _append_message(self, payload):
        with self.lock:
            self.events.append(json.loads(payload))

    def tool_call_context(self, call_id):
        from contextlib import nullcontext
        return nullcontext()


def tool(forward, name="evidence_lookup", inputs=None):
    return SimpleNamespace(name=name, forward=forward, inputs=inputs or {"query": {}})


def wrap(subject, observer):
    assert bridge.wrap_tool_for_observer(subject, observer, "")
    return subject


def test_real_return_produces_correlated_digest_only_receipt():
    observer = Observer()
    result = {"results": [{"text": "PRIVATE RETURN", "token": "sk-secret"}]}
    subject = wrap(tool(lambda query: result), observer)
    assert subject.forward("PRIVATE QUERY") is result
    start, finish = observer.events
    assert start["type"] == "tool"
    assert finish["type"] == "tool_result" and finish["success"] is True
    assert start["tool_call_id"] == finish["tool_call_id"]
    assert start["arguments_digest"] == bridge.value_digest({"query": "PRIVATE QUERY"})
    assert finish["result_digest"] == bridge.value_digest(result)
    assert finish["bridge_schema"] == bridge.BRIDGE_SCHEMA
    public = json.dumps(observer.events)
    for text in ("PRIVATE", "sk-secret", "tool_arguments", '"result":'):
        assert text not in public


def test_neutral_evidence_review_has_the_same_real_boundary_receipt_contract():
    observer = Observer()
    result = {"status": "ready", "provider": "structured", "candidates": [{"text": "PRIVATE QUOTE"}]}
    subject = wrap(tool(lambda query: result, "evidence_review"), observer)
    assert subject.forward("PRIVATE QUERY") is result
    start, finish = observer.events
    assert start["tool_name"] == finish["tool_name"] == "evidence_review"
    assert start["tool_call_id"] == finish["tool_call_id"]
    assert finish["success"] is True and finish["result_digest"] == bridge.value_digest(result)
    assert "PRIVATE" not in json.dumps(observer.events)


def test_exception_is_reraised_and_cannot_leak_message():
    observer = Observer()
    error = RuntimeError("Authorization: Bearer SECRET")

    def fail(query):
        raise error

    subject = wrap(tool(fail), observer)
    with pytest.raises(RuntimeError) as raised:
        subject.forward("PRIVATE")
    assert raised.value is error
    finish = observer.events[-1]
    assert finish["success"] is False and finish["error_code"] == "tool_exception"
    assert finish["result_digest"] is None
    assert "SECRET" not in json.dumps(observer.events)


@pytest.mark.parametrize("result", [None, "", {"status": "tool_error", "message": "PRIVATE"},
                                   {"error": "PRIVATE"}, {"isError": True},
                                   "Error reading skill: PRIVATE",
                                   "[Error] Failed to read 'PRIVATE'"])
def test_empty_or_business_error_is_not_success(result):
    observer = Observer()
    subject = wrap(tool(lambda query: result), observer)
    assert subject.forward("query") == result
    assert observer.events[-1]["success"] is False
    assert "PRIVATE" not in json.dumps(observer.events)


def mcp_result(value, *, is_error=False, structured=None):
    return SimpleNamespace(isError=is_error, structuredContent=structured,
                           content=[SimpleNamespace(type="text", text=json.dumps(value))])


def test_mcp_is_error_is_checked_before_text_adapter():
    observer = Observer()

    def adapted(query):
        raw = mcp_result({"message": "PRIVATE ERROR"}, is_error=True)
        bridge.inspect_mcp_result(raw)
        return raw.content[0].text

    subject = wrap(tool(adapted), observer)
    with pytest.raises(bridge.MCPToolResultError, match="mcp_is_error"):
        subject.forward("query")
    finish = observer.events[-1]
    assert not finish["success"] and finish["error_code"] == "mcp_is_error"
    assert "PRIVATE ERROR" not in json.dumps(observer.events)


def test_raw_mcp_structure_binds_decision_before_lossy_adapter():
    observer = Observer()
    projection = {"status": "ready", "decision": {"action": "ALLOW", "reason_code": "AUTHORIZED"},
                  "mode": "synthetic_demo", "version_id": "v1", "snapshot_hash": "a" * 64,
                  "evidence_count": 1}
    result = {key: value for key, value in projection.items() if key != "evidence_count"}
    result.update(evidence=[{"quote": "PRIVATE QUOTE"}], run_id="PRIVATE RUN")

    def adapted(request):
        raw = mcp_result("lossy adapter text", structured=result)
        bridge.inspect_mcp_result(raw)
        return raw.content[0].text

    subject = wrap(tool(adapted, "decision_check", {"request": {}}), observer)
    subject.forward({"request_id": "PRIVATE REQUEST"})
    finish = observer.events[-1]
    assert finish["success"] is True
    assert finish["result_digest"] == bridge.value_digest(result)
    assert finish["decision_projection_digest"] == bridge.value_digest(projection)
    assert "PRIVATE" not in json.dumps(observer.events)


def test_parallel_mcp_calls_keep_their_own_call_ids_and_results():
    observer = Observer()
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as inner:
        def adapted(query):
            def io():
                barrier.wait(timeout=5)
                raw = mcp_result({"value": query})
                bridge.inspect_mcp_result(raw)
                return raw.content[0].text
            return inner.submit(copy_context().run, io).result(timeout=10)

        subject = wrap(tool(adapted), observer)
        with ThreadPoolExecutor(max_workers=2) as outer:
            assert list(outer.map(subject.forward, ["PRIVATE ONE", "PRIVATE TWO"]))
    starts = {event["tool_call_id"]: event for event in observer.events if event["type"] == "tool"}
    ends = [event for event in observer.events if event["type"] == "tool_result"]
    assert len(starts) == len(ends) == 2
    expected = {bridge.value_digest({"query": value}): bridge.value_digest({"value": value})
                for value in ("PRIVATE ONE", "PRIVATE TWO")}
    for end in ends:
        assert end["success"]
        assert end["result_digest"] == expected[starts[end["tool_call_id"]]["arguments_digest"]]
    assert "PRIVATE" not in json.dumps(observer.events)


def test_skill_id_is_allowlisted_and_wrapping_is_idempotent():
    observer = Observer()
    subject = wrap(tool(lambda skill_name: "PRIVATE SKILL BODY", "read_skill_md",
                        {"skill_name": {}}), observer)
    assert bridge.wrap_tool_for_observer(subject, observer, "")
    subject.forward("ontolens-decision")
    assert len(observer.events) == 2
    assert all(event["skill_id"] == "ontolens-decision" for event in observer.events)
    subject.forward("PRIVATE SKILL NAME")
    assert observer.events[-1]["skill_id"] is None
    assert "PRIVATE" not in json.dumps(observer.events)


def test_unrelated_tools_are_left_for_native_wrapper():
    subject = tool(lambda: 1, "unrelated_tool")
    original = subject.forward
    assert not bridge.wrap_tool_for_observer(subject, Observer(), "")
    assert subject.forward is original


def test_mcp_error_flag_cannot_be_a_truthy_string():
    observer = Observer()
    subject = wrap(tool(lambda query: bridge.inspect_mcp_result(
        mcp_result("PRIVATE", is_error="false"))), observer)
    with pytest.raises(bridge.MCPToolResultError, match="mcp_invalid_error_flag"):
        subject.forward("query")
    assert not observer.events[-1]["success"]
    assert "PRIVATE" not in json.dumps(observer.events)


def test_invalid_json_value_fails_closed_without_changing_real_return():
    observer = Observer()
    value = {"number": float("nan")}
    subject = wrap(tool(lambda query: value), observer)
    assert subject.forward("query") is value
    assert observer.events[-1]["error_code"] == "result_not_digestible"
    assert not observer.events[-1]["success"]


def load_installer():
    path = Path(__file__).resolve().parents[1] / "scripts/install_nexent_receipts.py"
    spec = importlib.util.spec_from_file_location("install_nexent_receipts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_installer_patch_inserts_real_boundary_hooks_and_keeps_native_fallback():
    installer = load_installer()
    core = """def _wrap_tool_for_observer(tool, observer, agent_name):
    \"\"\"Original documentation.\"\"\"
    tool.native = True
"""
    managed = """class ManagedMCPToolCollection:
    def _call_tool(self, session, name, arguments=None):
        return call_future.result()
    def _wrap_tools(self, tools):
        return self.manager.submit("model-tool-io", spec, __forward, *args, **kwargs)
"""
    patched = installer.patch_sources(core, managed)
    assert "wrap_tool_for_observer" in patched["core"]
    assert "tool.native = True" in patched["core"]
    assert "inspect_mcp_result(call_future.result())" in patched["managed"]
    assert "copy_context().run, __forward" in patched["managed"]
    compile(patched["core"], "core_agent.py", "exec")
    compile(patched["managed"], "managed_mcp.py", "exec")


def test_installer_source_mismatch_and_foreign_container_fail_closed():
    installer = load_installer()
    with pytest.raises(ValueError, match="container_identity_mismatch"):
        installer.validate_identity({"id": "foreign", "image_id": installer.EXPECTED_IMAGE,
                                     "image": installer.EXPECTED_TAG, "running": True})
    with pytest.raises(ValueError, match="source_hash_mismatch"):
        installer.validate_sources({path: b"changed" for path in installer.EXPECTED_HASHES})


def test_installer_preflight_defaults_to_no_mutation(tmp_path):
    installer = load_installer()
    args = installer.parser().parse_args([])
    assert args.mode == "preflight"
    assert args.container == "nexent-runtime"
    assert not tmp_path.joinpath("backup").exists()


def test_installer_preflight_reads_and_builds_without_transaction_or_backup(tmp_path, monkeypatch, capsys):
    installer = load_installer()
    identity = {"id": installer.EXPECTED_CONTAINER, "image_id": installer.EXPECTED_IMAGE,
                "image": installer.EXPECTED_TAG, "running": True}
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    (tmp_path / "src/ontolens").mkdir(parents=True)
    (tmp_path / "src/ontolens/nexent_receipt_bridge.py").write_text("BRIDGE = True\n")
    files = {installer.CORE: b"core", installer.MANAGED: b"managed", installer.OBSERVER: b"observer",
             installer.MODULE: None}
    monkeypatch.setattr(installer, "identity", lambda _: identity)
    monkeypatch.setattr(installer, "read_sources", lambda _: files)
    monkeypatch.setattr(installer, "validate_sources", lambda _: None)
    monkeypatch.setattr(installer, "patch_sources", lambda *_: {"core": "a=1\n", "managed": "b=1\n"})
    monkeypatch.setattr(installer, "_transaction",
                        lambda *_: pytest.fail("preflight must not write remotely"))
    assert installer.main([]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "preflight"
    assert not (tmp_path / ".runtime").exists()


def test_installer_apply_then_restore_preserves_originals_and_rejects_drift(tmp_path, monkeypatch, capsys):
    installer = load_installer()
    observed = {"id": installer.EXPECTED_CONTAINER, "image_id": installer.EXPECTED_IMAGE,
                "image": installer.EXPECTED_TAG, "running": True}
    original = {installer.CORE: b"a=0\n", installer.MANAGED: b"b=0\n",
                installer.OBSERVER: b"c=0\n", installer.MODULE: None}
    state = dict(original)
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    (tmp_path / "src/ontolens").mkdir(parents=True)
    (tmp_path / "src/ontolens/nexent_receipt_bridge.py").write_text("BRIDGE = True\n")
    monkeypatch.setattr(installer, "EXPECTED_HASHES",
                        {p: installer.digest(data) for p, data in original.items() if data is not None})
    monkeypatch.setattr(installer, "identity", lambda _: observed)
    monkeypatch.setattr(installer, "read_sources", lambda _: dict(state))
    monkeypatch.setattr(installer, "patch_sources", lambda *_: {"core": "a=1\n", "managed": "b=1\n"})

    def transaction(_, old, new):
        assert state == old
        state.update(new)
        return {"verified": True}

    monkeypatch.setattr(installer, "_transaction", transaction)
    assert installer.main(["apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["restart_required"] and applied["verified"]
    installed = dict(state)
    assert state[installer.CORE] != original[installer.CORE]
    state[installer.MODULE] = b"FOREIGN CHANGE"
    with pytest.raises(ValueError, match="installed_source_changed"):
        installer.main(["restore"])
    with pytest.raises(ValueError, match="installed_source_changed"):
        installer.main(["upgrade"])
    assert state[installer.MODULE] == b"FOREIGN CHANGE"
    state.update(installed)
    (tmp_path / "src/ontolens/nexent_receipt_bridge.py").write_bytes(b"BRIDGE = 'updated'\n")
    assert installer.main(["upgrade"]) == 0
    upgraded = json.loads(capsys.readouterr().out)
    assert upgraded["verified"] and upgraded["restart_required"]
    assert state[installer.MODULE] == b"BRIDGE = 'updated'\n"
    assert state[installer.CORE] == installed[installer.CORE]
    assert state[installer.MANAGED] == installed[installer.MANAGED]
    assert installer.main(["upgrade"]) == 0
    unchanged = json.loads(capsys.readouterr().out)
    assert unchanged["verified"] and not unchanged["restart_required"]
    assert installer.main(["restore"]) == 0
    assert state == original
    restored = json.loads(capsys.readouterr().out)
    assert restored["restart_required"] and restored["verified"]


def test_installer_patch_executes_bridge_and_native_fallback(monkeypatch):
    import sys

    installer = load_installer()
    monkeypatch.setitem(sys.modules, "ontolens_nexent_receipts", bridge)
    source = """def _wrap_tool_for_observer(tool, observer, agent_name):
    tool.native = True
"""
    managed = """class ManagedMCPToolCollection:
    def _call_tool(self, session, name, arguments=None):
        return call_future.result()
    def _wrap_tools(self, tools):
        return self.manager.submit("model-tool-io", spec, __forward, *args, **kwargs)
"""
    result = installer.patch_sources(source, managed)
    scope = {"_observer_call_arguments": bridge._arguments}
    exec(result["core"], scope)
    observer = Observer()
    subject = tool(lambda query: "value")
    scope["_wrap_tool_for_observer"](subject, observer, "")
    assert subject.forward("PRIVATE") == "value"
    assert [event["type"] for event in observer.events] == ["tool", "tool_result"]
    other = tool(lambda: 1, "other")
    scope["_wrap_tool_for_observer"](other, observer, "")
    assert other.native is True
