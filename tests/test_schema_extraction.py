"""Candidate generation boundaries; provider calls use an in-memory transport."""
from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import json
from types import SimpleNamespace

import httpx
import pytest


RAW = "所有人员须完成对应危害类别的培训。\n".encode()
SHA = hashlib.sha256(RAW).hexdigest()


def workspace():
    source = {
        "id": "doc_training", "title": "培训制度", "kind": "public",
        "external_model_allowed": True, "raw": RAW, "sha256": SHA,
        "chunks": [{"locator": "L1", "text": RAW.decode().strip()}],
    }
    version = {"id": "base-1", "snapshot": {"ontology": {
        "version": "schema-1", "types": [], "relations": [], "properties": [], "constraints": [],
    }}}
    return SimpleNamespace(
        source=source, frozen=version,
        document=lambda source_id, include_raw=False: source if source_id == source["id"] else None,
        version=lambda version_id: version if version_id == version["id"] else None,
    )


def delta():
    return {
        "operations": [{"op": "add_type", "identifier": "TrainingRecord",
                        "label": "培训记录", "description": "人员完成培训的证据"}],
        "evidence_refs": [{"source_id": "doc_training", "locator": "L1", "sha256": SHA}],
        "alignment": {
            "authority": "教学制度", "document_version": "2026",
            "clause_locator": "L1", "local_element": "TrainingRecord",
            "mapping_kind": "prerequisite_only", "scope": "教学演示",
            "review_status": "proposed",
        },
    }


def generate(ws=None, config=None, budget=None, ids=None, version="base-1"):
    spec = importlib.util.find_spec("ontolens.schema_extraction")
    assert spec is not None, "schema candidate generator is not implemented"
    fn = importlib.import_module("ontolens.schema_extraction").generate_schema_candidates
    return fn(ws or workspace(), ["doc_training"] if ids is None else ids, version,
              {} if config is None else config, {} if budget is None else budget)


def provider(text=None, status=200, protocol="chat_completions", usage=None, handler=None):
    calls = []
    content = json.dumps({"suggestions": [delta()]}, ensure_ascii=False) if text is None else text

    def respond(request):
        calls.append(request)
        if handler is not None:
            return handler(request)
        if protocol == "chat_completions":
            body = {"choices": [{"message": {"content": content}}]}
        elif protocol == "responses":
            body = {"output_text": content}
        else:
            body = {"content": [{"type": "text", "text": content}]}
        if usage is not None:
            body["usage"] = usage
        return httpx.Response(status, json=body)

    return {"base_url": "https://model.invalid/v1", "model": "test-model",
            "api_key": "never-expose-this-key", "protocol": protocol,
            "_transport": httpx.MockTransport(respond)}, calls


@pytest.fixture
def passing_gate(monkeypatch):
    """Only protocol tests substitute the gate while its implementation is concurrent."""
    import sys
    module = SimpleNamespace(validate_schema_delta=lambda delta, schema, sources:
                             {"passed": True, "issues": [], "schema": copy.deepcopy(schema)})
    monkeypatch.setitem(sys.modules, "ontolens.schema_evolution", module)


def test_missing_configuration_never_calls_provider():
    result = generate()
    assert result["status"] == "unavailable"
    assert result["request_count"] == 0
    assert result["suggestions"] == []


@pytest.mark.parametrize("change", [
    {"kind": "private"}, {"external_model_allowed": False},
    {"raw": b"changed original"}, {"sha256": "0" * 64},
])
def test_rejects_unapproved_or_tampered_sources_before_http(change):
    ws = workspace()
    ws.source.update(change)
    config, calls = provider()
    result = generate(ws, config)
    assert result["status"] == "rejected"
    assert result["request_count"] == 0
    assert calls == []


@pytest.mark.parametrize("ids, version", [
    (["doc_training", "doc_training"], "base-1"),
    (["doc_training"], "missing"), ([], "base-1"), (["missing"], "base-1"),
])
def test_rejects_invalid_source_selection_or_base_version(ids, version):
    config, calls = provider()
    result = generate(config=config, ids=ids, version=version)
    assert result["status"] == "rejected"
    assert result["request_count"] == 0
    assert calls == []


@pytest.mark.parametrize("protocol,path,token_key", [
    ("chat_completions", "/v1/chat/completions", "max_tokens"),
    ("responses", "/v1/responses", "max_output_tokens"),
    ("messages", "/v1/messages", "max_tokens"),
])
def test_protocol_request_and_validated_candidates(protocol, path, token_key, passing_gate):
    ws = workspace()
    before = copy.deepcopy(ws.frozen)
    config, calls = provider(protocol=protocol, usage={"input_tokens": 200, "output_tokens": 100})
    result = generate(ws, config, budget={"max_output_tokens": 500})
    assert result["status"] == "ready"
    assert result["request_count"] == 1
    assert result["suggestions"][0]["delta"] == delta()
    assert result["suggestions"][0]["validation"]["passed"] is True
    assert result["model"] == "test-model"
    assert result["usage"]["output_tokens"] == 100
    assert result["provenance"]["base_version"] == "base-1"
    assert result["provenance"]["sources"][0]["sha256"] == SHA
    assert len(result["input_digest"]) == 64
    assert result["elapsed_ms"] >= 0
    assert ws.frozen == before
    request = calls[0]
    assert request.url.path == path
    body = json.loads(request.content)
    assert body[token_key] == 500
    assert "L1" in request.content.decode()
    assert "never-expose-this-key" not in json.dumps(result)


@pytest.mark.parametrize("budget", [
    {"max_requests": 0}, {"max_requests": 3}, {"max_requests": True},
    {"max_input_chars": 5}, {"max_input_chars": 12001},
    {"max_output_tokens": 1601}, {"max_output_tokens": -1},
    {"timeout_seconds": 0}, {"timeout_seconds": 61}, {"timeout_seconds": float("nan")},
    {"unrecognized": 10}, {"max_requests": 10 ** 400},
])
def test_budget_is_enforced_before_http(budget):
    config, calls = provider()
    result = generate(config=config, budget=budget)
    assert result["status"] == "budget_exceeded"
    assert result["request_count"] == 0
    assert calls == []


@pytest.mark.parametrize("text", [
    "not JSON", "```json\n{\"suggestions\": []}\n```",
    '{"suggestions": [], "suggestions": []}', '{"suggestions": NaN}',
    '{"suggestions": "oops"}', '{"suggestions": [], "code": "eval(1)"}',
])
def test_rejects_noncanonical_model_envelope(text, passing_gate):
    config, calls = provider(text=text)
    result = generate(config=config)
    assert result["status"] == "failed"
    assert result["suggestions"] == []
    assert len(calls) == result["request_count"] == 1


@pytest.mark.parametrize("mutation", ["fake_source", "fake_hash", "fake_locator", "code", "unhashable_op"])
def test_rejects_fabricated_evidence_and_executable_operations(mutation, passing_gate):
    proposed = delta()
    if mutation == "fake_source":
        proposed["evidence_refs"][0]["source_id"] = "unselected"
    elif mutation == "fake_hash":
        proposed["evidence_refs"][0]["sha256"] = "0" * 64
    elif mutation == "fake_locator":
        proposed["evidence_refs"][0]["locator"] = "L999"
    elif mutation == "code":
        proposed["operations"] = [{"op": "execute_python", "code": "raise RuntimeError()"}]
    else:
        proposed["operations"][0]["op"] = []
    config, _ = provider(text=json.dumps({"suggestions": [proposed]}))
    result = generate(config=config)
    assert result["status"] == "invalid"
    assert result["suggestions"] == []
    assert len(result["rejections"]) == 1


def test_gate_failure_cannot_become_a_reviewable_suggestion(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "ontolens.schema_evolution", SimpleNamespace(
        validate_schema_delta=lambda *args: {"passed": False, "issues": ["dangling type"]}))
    config, _ = provider()
    result = generate(config=config)
    assert result["status"] == "invalid"
    assert result["suggestions"] == []
    assert result["rejections"][0]["validation"]["passed"] is False


@pytest.mark.parametrize("failure", ["timeout", "http", "redirect"])
def test_provider_failures_are_sanitized_and_redirects_not_followed(failure, passing_gate):
    def respond(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("never-expose-this-key private response")
        return httpx.Response(302 if failure == "redirect" else 500,
                              text="never-expose-this-key private response",
                              headers={"location": "https://other.invalid/v1"})
    config, calls = provider(handler=respond)
    result = generate(config=config)
    assert result["status"] == "failed"
    assert result["suggestions"] == []
    assert len(calls) == result["request_count"] == 1
    assert "never-expose-this-key" not in json.dumps(result)
    assert "private response" not in json.dumps(result)


def test_reported_output_budget_overrun_rejects_response(passing_gate):
    config, _ = provider(usage={"completion_tokens": 1601, "prompt_tokens": 200})
    result = generate(config=config)
    assert result["status"] == "budget_exceeded"
    assert result["suggestions"] == []
    assert result["request_count"] == 1


@pytest.mark.parametrize("config_change", [
    {"base_url": "https://user:password@model.invalid/v1"},
    {"base_url": "https://model.invalid/v1?secret=hidden"},
    {"protocol": 42},
    {"model": " "},
])
def test_invalid_provider_configuration_is_unavailable_without_http(config_change):
    config, calls = provider()
    config.update(config_change)
    result = generate(config=config)
    assert result["status"] == "unavailable"
    assert result["request_count"] == 0
    assert calls == []


def test_unknown_source_kind_is_rejected_without_http():
    ws = workspace()
    ws.source["kind"] = "unclassified"
    config, calls = provider()
    result = generate(ws, config)
    assert result["status"] == "rejected"
    assert calls == []


def test_provider_output_size_is_bounded(passing_gate):
    config, _ = provider(text="x" * 70000)
    result = generate(config=config)
    assert result["status"] == "budget_exceeded"
    assert result["suggestions"] == []


def test_input_budget_counts_system_prompt_as_well_as_source_text():
    config, calls = provider()
    result = generate(config=config, budget={"max_input_chars": len(RAW.decode()) + 200})
    assert result["status"] == "budget_exceeded"
    assert calls == []


def test_http_client_disables_environment_proxy_and_redirects(monkeypatch, passing_gate):
    real_client = httpx.Client
    observed = []

    def client(**kwargs):
        observed.append(kwargs)
        return real_client(**kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    config, _ = provider()
    result = generate(config=config)
    assert result["status"] == "ready"
    assert observed[0]["trust_env"] is False
    assert observed[0]["follow_redirects"] is False
    assert 0 < observed[0]["timeout"] <= 60


def test_elapsed_budget_includes_semantic_validation(monkeypatch):
    import sys
    module = importlib.import_module("ontolens.schema_extraction")
    now = [0.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])

    def slow_gate(*args):
        now[0] = 61.0
        return {"passed": True, "issues": [], "schema": {}}

    monkeypatch.setitem(sys.modules, "ontolens.schema_evolution", SimpleNamespace(
        validate_schema_delta=slow_gate))
    config, _ = provider()
    result = generate(config=config)
    assert result["status"] == "budget_exceeded"
    assert result["suggestions"] == []


def test_real_schema_gate_accepts_supported_delta_and_rejects_dangling_relation(tmp_path, monkeypatch):
    # This integration test uses the real semantic gate when its sibling module exists.
    pytest.importorskip("ontolens.schema_evolution")
    from pathlib import Path
    from ontolens.workspace import Workspace
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    from schema_fixtures import import_policy

    ws = Workspace(Path(__file__).resolve().parents[1], tmp_path / "generation.sqlite3")
    source, proposed = import_policy(ws, allow=True)
    frozen = ws.version()
    config, _ = provider(text=json.dumps({"suggestions": [proposed]}))
    result = generate(ws, config, ids=[source["id"]], version=frozen["id"])
    assert result["status"] == "ready"
    assert result["suggestions"][0]["validation"]["passed"] is True
    evolved = result["suggestions"][0]["validation"]["schema"]
    assert any(item["identifier"] == "TrainingRecord" for item in evolved["types"])
    assert any(item["kind"] == "requires_valid_training" for item in evolved["constraints"])
    assert ws.version() == frozen
    assert ws.candidates() == []
    proposed["operations"][1]["object_type"] = "MissingRecord"
    config, _ = provider(text=json.dumps({"suggestions": [proposed]}))
    result = generate(ws, config, ids=[source["id"]], version=frozen["id"])
    assert result["status"] == "invalid"
    assert result["suggestions"] == []


@pytest.mark.parametrize("historical_state", ["valid", "tampered", "borrowed_reference"])
def test_existing_schema_evidence_is_local_and_new_refs_are_selection_bound(historical_state):
    from ontolens.ontology import schema
    from ontolens.schema_evolution import apply_schema_delta

    ws = workspace()
    old_raw = b"LOCAL PRIVATE ORIGINAL MUST NOT LEAVE"
    old_hash = hashlib.sha256(old_raw).hexdigest()
    previous = delta()
    previous["operations"][0]["identifier"] = "PriorRecord"
    previous["alignment"]["local_element"] = "PriorRecord"
    previous["evidence_refs"][0].update(source_id="doc_previous", sha256=old_hash)
    ws.frozen["snapshot"]["ontology"] = apply_schema_delta(schema(), previous)
    old_source = {"id": "doc_previous", "raw": old_raw, "sha256": old_hash,
                  "kind": "public", "external_model_allowed": True,
                  "chunks": [{"locator": "L1", "text": old_raw.decode()}]}
    ws.document = lambda source_id, include_raw=False: {
        "doc_previous": old_source, "doc_training": ws.source,
    }[source_id]
    proposed = delta()
    if historical_state == "tampered":
        old_source["raw"] = b"changed"
    elif historical_state == "borrowed_reference":
        proposed["evidence_refs"] = previous["evidence_refs"]
    config, calls = provider(text=json.dumps({"suggestions": [proposed]}))
    result = generate(ws, config)
    if historical_state == "valid":
        assert result["status"] == "ready"
        assert len(result["suggestions"][0]["validation"]["schema"]["evidence_refs"]) == 2
        assert old_raw not in calls[0].content
        assert [item["source_id"] for item in result["provenance"]["sources"]] == ["doc_training"]
        content = json.loads(json.loads(calls[0].content)["messages"][1]["content"])
        projected = content["schema"]
        assert {"identifier": "PriorRecord"} in projected["types"]
        assert set(projected) == {"types", "relations", "properties", "constraints"}
        assert "label" not in json.dumps(projected)
        assert "description" not in json.dumps(projected)
    elif historical_state == "tampered":
        assert result["status"] == "rejected"
        assert calls == []
    else:
        assert result["status"] == "invalid"
        assert result["suggestions"] == []


@pytest.mark.parametrize("kind, allowed", [
    ("private", False), ("private", True), ("public", False), ("synthetic", False),
])
def test_private_or_unapproved_schema_derivatives_never_leave_workspace(kind, allowed):
    from ontolens.ontology import schema
    from ontolens.schema_evolution import apply_schema_delta

    ws = workspace()
    secret = "PRIVATE-SCHEMA-DERIVATION-DO-NOT-SEND"
    old_raw = ("historical original " + secret).encode()
    old_hash = hashlib.sha256(old_raw).hexdigest()
    previous = delta()
    previous["operations"][0].update(identifier="PrivateDerivedType",
                                      label=secret, description=secret)
    previous["alignment"].update(local_element="PrivateDerivedType", authority=secret, scope=secret)
    previous["evidence_refs"][0].update(source_id="doc_private", sha256=old_hash)
    ws.frozen["snapshot"]["ontology"] = apply_schema_delta(schema(), previous)
    historical = {"id": "doc_private", "kind": kind, "external_model_allowed": allowed,
                  "raw": old_raw, "sha256": old_hash,
                  "chunks": [{"locator": "L1", "text": old_raw.decode()}]}
    ws.document = lambda source_id, include_raw=False: {
        "doc_private": historical, "doc_training": ws.source,
    }[source_id]
    config, calls = provider()
    result = generate(ws, config)
    assert result["status"] == "rejected"
    assert result["reason"] == "base_schema_not_permitted"
    assert result["request_count"] == 0
    assert result["provenance"]["source_text_sent"] is False
    assert result["suggestions"] == []
    assert calls == []
    assert secret not in json.dumps(result)


def test_unknown_schema_identifiers_without_provenance_are_not_sent():
    ws = workspace()
    ws.frozen["snapshot"]["ontology"]["types"] = [{
        "identifier": "PrivateDerivedIdentifier", "label": "私有标签", "description": "私有描述",
    }]
    config, calls = provider()
    result = generate(ws, config)
    assert result["status"] == "rejected"
    assert result["reason"] == "base_schema_provenance_missing"
    assert result["request_count"] == 0
    assert calls == []


def test_builtin_structure_projection_omits_labels_and_untracked_metadata(passing_gate):
    from ontolens.ontology import schema
    ws = workspace()
    ws.frozen["snapshot"]["ontology"] = schema()
    secret = "DO-NOT-SEND-UNTRACKED-SCHEMA-TEXT"
    ws.frozen["snapshot"]["ontology"]["types"][0]["label"] = secret
    ws.frozen["snapshot"]["ontology"]["types"][0]["description"] = secret
    ws.frozen["snapshot"]["ontology"]["version"] = secret
    ws.frozen["snapshot"]["ontology"]["alignment"]["notice"] = secret
    config, calls = provider()
    result = generate(ws, config)
    assert result["status"] == "ready"
    assert secret not in calls[0].content.decode()
    content = json.loads(json.loads(calls[0].content)["messages"][1]["content"])
    assert {"identifier": "Person"} in content["schema"]["types"]


def test_model_mapping_only_revision_reaches_the_same_semantic_gate():
    from ontolens.ontology import schema
    from ontolens.schema_evolution import apply_schema_delta
    ws = workspace()
    first = delta()
    ws.frozen["snapshot"]["ontology"] = apply_schema_delta(schema(), first)
    revision = copy.deepcopy(first)
    revision["operations"] = []
    revision["alignment"]["document_version"] = "2027"
    config, _ = provider(text=json.dumps({"suggestions": [revision]}))
    report = generate(ws, config)
    assert report["status"] == "ready" and len(report["suggestions"]) == 1
    assert report["suggestions"][0]["delta"]["operations"] == []
    revision["alignment"]["document_version"] = "2026"
    config, _ = provider(text=json.dumps({"suggestions": [revision]}))
    assert generate(ws, config)["status"] == "invalid"
