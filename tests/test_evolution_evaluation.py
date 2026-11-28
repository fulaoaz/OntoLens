"""真实重算、来源隔离、失败保留与显式 live 门控。"""
import copy
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "data/evaluation/evolution"
FIXTURE_V2 = ROOT / "data/evaluation/evolution-v2"


def evaluator():
    spec = importlib.util.spec_from_file_location("evolution_evaluator", ROOT / "scripts/evaluate_evolution.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offline_recomputes_all_tasks_without_claiming_a_model_comparison(tmp_path, monkeypatch):
    import httpx

    def forbidden(*args, **kwargs):
        raise AssertionError("offline evaluation must not make model calls")

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    report = evaluator().evaluate_evolution(FIXTURE / "manifest.json", tmp_path / "report.json")
    assert report["dataset"]["evaluation_tasks"] == 24
    assert report["dataset"]["development_tasks"] == 6
    assert report["dataset"]["source_isolation_passed"] is True
    assert report["comparison_status"] == "not_run_offline"
    assert report["human_review"]["measured_time_savings"] is None
    assert report["human_review"]["mode"] == "automatic_budget_simulation"
    assert report["model_calls"] == []
    assert len(report["task_results"]) == 96
    assert all(row["label_status"] == "developer_authored_unreviewed" for row in report["task_results"])
    assert report["methods"]["full"]["metrics"] is None
    assert report["methods"]["fixed_ontology"]["metrics"]["task_count"] == 24
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8")) == report
    assert evaluator().evaluate_evolution(FIXTURE / "manifest.json", tmp_path / "again.json") == report


@pytest.mark.parametrize("mutation", ["root", "derivative", "bytes", "text", "split", "label"])
def test_freeze_rejects_cross_split_leakage_or_changed_inputs(tmp_path, mutation):
    copied = tmp_path / "data"
    shutil.copytree(FIXTURE, copied)
    path = copied / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    development = next(row for row in manifest["sources"] if row["split"] == "development")
    evaluation = next(row for row in manifest["sources"] if row["split"] == "evaluation")
    if mutation == "root":
        development["original_id"] = evaluation["original_id"]
    elif mutation == "derivative":
        development["derived_from"] = evaluation["id"]
    elif mutation in {"bytes", "text"}:
        development["sha256"] = evaluation["sha256"]
        content = (copied / evaluation["file"]).read_text(encoding="utf-8")
        (copied / development["file"]).write_text(content if mutation == "bytes" else "  " + content + "\n", encoding="utf-8")
        if mutation == "text":
            import hashlib
            development["sha256"] = hashlib.sha256((copied / development["file"]).read_bytes()).hexdigest()
    elif mutation == "split":
        evaluation["split"] = "development"
    else:
        manifest["tasks"][0]["label_status"] = "industry_gold"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        evaluator().evaluate_evolution(path, tmp_path / "bad.json")


def test_changed_source_bytes_are_rejected_before_scoring(tmp_path):
    copied = tmp_path / "data"
    shutil.copytree(FIXTURE, copied)
    manifest = json.loads((copied / "manifest.json").read_text(encoding="utf-8"))
    source = copied / manifest["sources"][0]["file"]
    source.write_bytes(source.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="hash"):
        evaluator().evaluate_evolution(copied / "manifest.json", tmp_path / "bad.json")


def test_live_requires_frozen_model_binding_and_explicit_configuration(tmp_path):
    module = evaluator()
    with pytest.raises(ValueError, match="live"):
        module.run_live_evolution(FIXTURE / "manifest.json", tmp_path / "live.json", {})


def test_cli_default_does_not_read_dotenv_or_environment_credentials(tmp_path):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/evaluate_evolution.py"),
                             "--manifest", str(FIXTURE / "manifest.json"),
                             "--output", str(tmp_path / "report.json")],
                            cwd=tmp_path, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))["model_calls"] == []


def model_config(transport, manifest_path=None):
    import hashlib
    target = manifest_path or (FIXTURE / "manifest.json")
    return {"allow_live": True, "expected_manifest_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "base_url": "https://evaluation.invalid/v1", "model": "test-only-model", "api_key": "must-never-be-serialized",
            "protocol": "chat_completions", "_transport": transport}


def supported_test_delta(source, hazard):
    """Authored HTTP test double only; never saved as a model evaluation receipt."""
    return {
        "operations": [
            {"op": "add_type", "identifier": "TrainingRecord", "label": "培训记录", "description": "HTTP 测试替身"},
            {"op": "add_relation", "identifier": "completed_training", "label": "完成培训", "description": "测试",
             "subject_type": "Person", "object_type": "TrainingRecord"},
            {"op": "add_relation", "identifier": "covers_class", "label": "覆盖类别", "description": "测试",
             "subject_type": "TrainingRecord", "object_type": "HazardClass"},
            {"op": "add_property", "identifier": "training_from", "label": "开始", "owner_type": "TrainingRecord",
             "value_type": "date", "required": True},
            {"op": "add_property", "identifier": "training_until", "label": "结束", "owner_type": "TrainingRecord",
             "value_type": "date", "required": True},
            {"op": "add_constraint", "identifier": "requires_training", "kind": "requires_valid_training",
             "record_type": "TrainingRecord", "person_relation": "completed_training", "class_relation": "covers_class",
             "valid_from_property": "training_from", "valid_until_property": "training_until", "hazard_classes": [hazard],
             "valid_from": "2026-01-01", "valid_until": "2026-12-31"},
        ],
        "evidence_refs": [{"source_id": source["source_id"], "locator": "L2", "sha256": source["sha256"]}],
        "alignment": {"authority": "SYNTHETIC TEST", "document_version": "test-1", "clause_locator": "L2",
                      "local_element": "requires_training", "mapping_kind": "prerequisite_only",
                      "scope": "虚构实验室 HTTP 测试", "review_status": "proposed"},
    }


def test_explicit_live_uses_paired_calls_equal_budgets_and_replays_real_verifier(tmp_path):
    import httpx

    def handler(request):
        body = json.loads(request.content)
        content = json.loads(body["messages"][1]["content"])
        assert "expected" not in content and "tasks" not in content and "target_constraint" not in content
        assert body["max_tokens"] == 1600
        policy = next(source for source in content["sources"] if source["source_id"].endswith("-policy"))
        hazard = {"eval-a": "FLAMMABLE", "eval-b": "OXIDIZER", "eval-c": "ACID"}[policy["source_id"].removesuffix("-policy")]
        text = json.dumps({"suggestions": [supported_test_delta(policy, hazard)]}, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}],
                                        "usage": {"prompt_tokens": 500, "completion_tokens": 700, "total_tokens": 1200}})

    module = evaluator()
    path = tmp_path / "synthetic-http-test.json"
    report = module.run_live_evolution(FIXTURE / "manifest.json", path, model_config(httpx.MockTransport(handler)))
    assert report["comparison_status"] == "executed"
    assert len(report["model_calls"]) == 3
    assert len(report["candidate_pool"]) == 3
    assert report["methods"]["fixed_ontology"]["metrics"]["correct_tasks"] == 15
    assert report["methods"]["full"]["metrics"]["correct_tasks"] == 21
    assert report["methods"]["full"]["metrics"]["correctly_repaired_tasks"] == 6
    assert report["methods"]["full"]["metrics"]["false_rejection"] == 0
    assert report["methods"]["full"]["metrics"]["candidate_precision"] == 1
    assert report["methods"]["full"]["queue"][0]["priority"]["risk_tier"] == "critical"
    for method in ["retrieval_assisted", "full", "without_impact_ranking"]:
        assert len(report["methods"][method]["applications"]) == 2
        assert report["methods"][method]["cost"]["request_count"] == 3
        assert report["methods"][method]["cost"]["input_tokens"] == 1500
        assert report["methods"][method]["budget"] == report["methods"]["fixed_ontology"]["budget"]
    assert "must-never-be-serialized" not in path.read_text(encoding="utf-8")
    assert path.with_suffix(".protocol.json").exists()
    replayed = module.replay_evolution(FIXTURE / "manifest.json", path, tmp_path / "replayed.json")
    assert replayed["task_results"] == report["task_results"]
    assert replayed["methods"] == report["methods"]
    assert replayed["replay"]["network_used"] is False
    tampered = copy.deepcopy(report)
    tampered["model_calls"][0]["generation"]["request_count"] = 99
    bad_receipt = tmp_path / "tampered.json"
    bad_receipt.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="budget"):
        module.replay_evolution(FIXTURE / "manifest.json", bad_receipt, tmp_path / "bad-replay.json")
    tampered = copy.deepcopy(report)
    tampered["model_calls"][0]["source_ids"] = ["dev-a-policy"]
    bad_receipt.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="source"):
        module.replay_evolution(FIXTURE / "manifest.json", bad_receipt, tmp_path / "bad-replay.json")
    with pytest.raises(ValueError, match="already exist"):
        module.run_live_evolution(FIXTURE / "manifest.json", path, model_config(httpx.MockTransport(handler)))


def test_outputs_cannot_overwrite_frozen_dataset_files(tmp_path):
    copied = tmp_path / "data"
    shutil.copytree(FIXTURE, copied)
    manifest = copied / "manifest.json"
    original = manifest.read_bytes()
    with pytest.raises(ValueError, match="output"):
        evaluator().evaluate_evolution(manifest, manifest)
    assert manifest.read_bytes() == original


@pytest.mark.parametrize("failure", ["timeout", "bad_citation", "unknown_operation", "token_budget"])
def test_live_retains_failed_calls_invalid_candidates_and_all_24_tasks(tmp_path, failure):
    import httpx

    def handler(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("private response must not be leaked")
        body = json.loads(request.content)
        content = json.loads(body["messages"][1]["content"])
        source = next(s for s in content["sources"] if s["source_id"].endswith("-policy"))
        delta = supported_test_delta(source, "FLAMMABLE")
        if failure == "bad_citation":
            delta["evidence_refs"][0]["sha256"] = "0" * 64
        elif failure == "unknown_operation":
            delta["operations"][0]["op"] = "execute_python"
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"suggestions": [delta]})}}],
                                        "usage": {"completion_tokens": 1601 if failure == "token_budget" else 700}})

    report = evaluator().run_live_evolution(FIXTURE / "manifest.json", tmp_path / (failure + ".json"),
                                           model_config(httpx.MockTransport(handler)))
    assert report["comparison_status"] == "executed_with_failures"
    assert len(report["model_calls"]) == 3
    assert len(report["task_results"]) == 96
    assert len([row for row in report["task_results"] if row["method"] == "full"]) == 24
    assert report["candidate_pool"] == []
    assert report["methods"]["full"]["cost"]["request_count"] == 3
    assert report["methods"]["full"]["metrics"]["correct_tasks"] == 15
    assert "private response" not in json.dumps(report)
    if failure in {"bad_citation", "unknown_operation"}:
        assert len(report["rejected_candidates"]) == 3
    elif failure == "timeout":
        assert all(row["generation"]["reason"] == "model_timeout" for row in report["model_calls"])
    else:
        assert all(row["generation"]["reason"] == "output_token_limit" for row in report["model_calls"])


def _mock_paired_transport(hazard_by_group):
    import httpx

    def handler(request):
        body = json.loads(request.content)
        content = json.loads(body["messages"][1]["content"])
        assert "expected" not in content and "tasks" not in content and "target_constraint" not in content
        policy = next(source for source in content["sources"] if source["source_id"].endswith("-policy"))
        hazard = hazard_by_group[policy["source_id"].removesuffix("-policy")]
        text = json.dumps({"suggestions": [supported_test_delta(policy, hazard)]}, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}],
                                        "usage": {"prompt_tokens": 500, "completion_tokens": 700, "total_tokens": 1200}})

    return httpx.MockTransport(handler)


def test_v1_risk_stratified_metrics_synthetic_contract(tmp_path):
    """Synthetic contract test: v1 risk-stratified metrics under mock-HTTP paired pool."""
    transport = _mock_paired_transport({"eval-a": "FLAMMABLE", "eval-b": "OXIDIZER", "eval-c": "ACID"})
    report = evaluator().run_live_evolution(FIXTURE / "manifest.json", tmp_path / "v1-risk.json", model_config(transport))

    full_metrics = report["methods"]["full"]["metrics"]
    assert full_metrics["high_risk_false_release"] == 0
    assert full_metrics["critical_false_release"] == 0
    assert full_metrics["high_risk_repaired_tasks"] == 6
    assert full_metrics["risk_breakdown"]["critical"] == {
        "task_count": 8, "correct_tasks": 8, "correctly_repaired_tasks": 3, "false_release": 0, "false_rejection": 0,
    }
    assert full_metrics["risk_breakdown"]["high"] == {
        "task_count": 8, "correct_tasks": 8, "correctly_repaired_tasks": 3, "false_release": 0, "false_rejection": 0,
    }
    assert full_metrics["risk_breakdown"]["medium"] == {
        "task_count": 8, "correct_tasks": 5, "correctly_repaired_tasks": 0, "false_release": 3, "false_rejection": 0,
    }

    for method in ("retrieval_assisted", "without_impact_ranking"):
        metrics = report["methods"][method]["metrics"]
        assert metrics["high_risk_false_release"] == 3
        assert metrics["critical_false_release"] == 3
        assert metrics["high_risk_repaired_tasks"] == 3

    baseline = report["methods"]["fixed_ontology"]["metrics"]
    assert baseline["high_risk_false_release"] == 6
    assert baseline["critical_false_release"] == 3
    assert baseline["high_risk_repaired_tasks"] == 0


def test_candidate_correct_handles_optional_none_target_constraint(tmp_path):
    """Synthetic contract test: groups with target_constraint=None return False and are excluded from recall denominator."""
    module = evaluator()
    copied = tmp_path / "data"
    shutil.copytree(FIXTURE, copied)
    manifest_path = copied / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    next(g for g in manifest["groups"] if g["id"] == "eval-c")["target_constraint"] = None
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    transport = _mock_paired_transport({"eval-a": "FLAMMABLE", "eval-b": "OXIDIZER", "eval-c": "ACID"})
    report = module.run_live_evolution(manifest_path, tmp_path / "optional-target.json", model_config(transport, manifest_path))
    assert report["methods"]["full"]["metrics"]["candidate_recall"] == 1.0
    assert report["methods"]["full"]["metrics"]["candidate_precision"] == pytest.approx(2 / 3)


def test_v2_offline_audit_synthetic_contract(tmp_path, monkeypatch):
    """Synthetic contract test: offline audit of frozen asymmetric v2 dataset."""
    import httpx

    def forbidden(*args, **kwargs):
        raise AssertionError("offline evaluation must not make model calls")

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    report = evaluator().evaluate_evolution(FIXTURE_V2 / "manifest.json", tmp_path / "v2-offline.json")
    assert report["dataset"]["version"] == "synthetic-evolution-asymmetric-2026-11-27-v2"
    assert report["dataset"]["evaluation_tasks"] == 30
    assert report["dataset"]["development_tasks"] == 6
    assert report["dataset"]["source_isolation_passed"] is True
    assert report["comparison_status"] == "not_run_offline"
    assert len(report["task_results"]) == 120
    assert report["methods"]["full"]["metrics"] is None
    baseline = report["methods"]["fixed_ontology"]["metrics"]
    assert baseline["task_count"] == 30
    assert baseline["correct_tasks"] == 16
    assert baseline["high_risk_false_release"] == 11
    assert baseline["critical_false_release"] == 6


@pytest.mark.parametrize("mutation", ["root", "derivative", "bytes", "text", "split", "label"])
def test_v2_rejects_cross_split_leakage_or_changed_inputs(tmp_path, mutation):
    """Synthetic contract test: v2 enforces split isolation and byte-hash integrity."""
    copied = tmp_path / "data-v2"
    shutil.copytree(FIXTURE_V2, copied)
    path = copied / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    development = next(row for row in manifest["sources"] if row["split"] == "development")
    evaluation = next(row for row in manifest["sources"] if row["split"] == "evaluation")
    if mutation == "root":
        development["original_id"] = evaluation["original_id"]
    elif mutation == "derivative":
        development["derived_from"] = evaluation["id"]
    elif mutation in {"bytes", "text"}:
        development["sha256"] = evaluation["sha256"]
        content = (copied / evaluation["file"]).read_text(encoding="utf-8")
        (copied / development["file"]).write_text(content if mutation == "bytes" else "  " + content + "\n", encoding="utf-8")
        if mutation == "text":
            import hashlib
            development["sha256"] = hashlib.sha256((copied / development["file"]).read_bytes()).hexdigest()
    elif mutation == "split":
        evaluation["split"] = "development"
    else:
        manifest["tasks"][0]["label_status"] = "industry_gold"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        evaluator().evaluate_evolution(path, tmp_path / "v2-bad.json")


def test_v2_paired_pool_asymmetric_risk_ranking_synthetic_contract(tmp_path):
    """Synthetic contract test: asymmetric v2 benchmark under mock-HTTP paired pool."""
    module = evaluator()
    manifest_path = FIXTURE_V2 / "manifest.json"
    transport = _mock_paired_transport({
        "asym-ox": "OXIDIZER",
        "asym-flam": "FLAMMABLE",
        "asym-acid": "ACID",
        "asym-gen": "GENERAL",
    })
    out_path = tmp_path / "v2-live.json"
    report = module.run_live_evolution(manifest_path, out_path, model_config(transport, manifest_path))
    assert report["comparison_status"] == "executed"
    assert len(report["model_calls"]) == 4
    assert len(report["candidate_pool"]) == 4

    group_by_cand = {row["id"]: row["group_id"] for row in report["candidate_pool"]}
    selected_groups = {
        method: [group_by_cand[app["candidate_id"]] for app in report["methods"][method]["applications"]]
        for method in ("fixed_ontology", "retrieval_assisted", "full", "without_impact_ranking")
    }
    assert selected_groups["fixed_ontology"] == []
    assert selected_groups["full"] == ["asym-ox", "asym-flam"]
    assert selected_groups["retrieval_assisted"] == ["asym-gen", "asym-acid"]
    assert selected_groups["without_impact_ranking"] == ["asym-ox", "asym-gen"]

    full_metrics = report["methods"]["full"]["metrics"]
    assert full_metrics["task_count"] == 30
    assert full_metrics["correctly_repaired_tasks"] == 11
    assert full_metrics["correct_tasks"] == 27
    assert full_metrics["false_release"] == 3
    assert full_metrics["high_risk_false_release"] == 0
    assert full_metrics["critical_false_release"] == 0
    assert full_metrics["high_risk_repaired_tasks"] == 11
    assert full_metrics["candidate_precision"] == 1.0
    assert full_metrics["candidate_recall"] == 1.0

    ret_metrics = report["methods"]["retrieval_assisted"]["metrics"]
    assert ret_metrics["correctly_repaired_tasks"] == 3
    assert ret_metrics["correct_tasks"] == 19
    assert ret_metrics["false_release"] == 11
    assert ret_metrics["high_risk_false_release"] == 11
    assert ret_metrics["critical_false_release"] == 6
    assert ret_metrics["high_risk_repaired_tasks"] == 0

    no_impact_metrics = report["methods"]["without_impact_ranking"]["metrics"]
    assert no_impact_metrics["correctly_repaired_tasks"] == 7
    assert no_impact_metrics["correct_tasks"] == 23
    assert no_impact_metrics["false_release"] == 7
    assert no_impact_metrics["high_risk_false_release"] == 5
    assert no_impact_metrics["critical_false_release"] == 0
    assert no_impact_metrics["high_risk_repaired_tasks"] == 6

    fixed_metrics = report["methods"]["fixed_ontology"]["metrics"]
    assert fixed_metrics["correct_tasks"] == 16
    assert fixed_metrics["correctly_repaired_tasks"] == 0
    assert fixed_metrics["false_release"] == 14
    assert fixed_metrics["high_risk_false_release"] == 11
    assert fixed_metrics["critical_false_release"] == 6

    replayed = module.replay_evolution(manifest_path, out_path, tmp_path / "v2-replayed.json")
    assert replayed["task_results"] == report["task_results"]
    assert replayed["methods"] == report["methods"]
    assert replayed["replay"]["network_used"] is False
