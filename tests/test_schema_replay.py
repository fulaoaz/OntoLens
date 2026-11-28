import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest

from ontolens.export_verification import verify_evidence_export
from ontolens.workspace import Workspace, WorkspaceError, encode
from tests.schema_fixtures import import_policy, training_csv, check_request

ROOT = Path(__file__).resolve().parents[1]


def test_schema_csv_confirmation_export_and_rollback_are_one_real_flow(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "replay.sqlite3")
    original = workspace.check(check_request())
    old_export = workspace.export(original["run_id"])
    source, delta = import_policy(workspace)
    candidate = workspace.propose_schema_delta({"parent_id": "demo-initial", "label": "TEST",
                                               "note": "TEST", "delta": delta})
    with pytest.raises(WorkspaceError):
        workspace.publish(candidate["id"], "demo-initial", "Missing review")
    changed = workspace.publish(candidate["id"], "demo-initial", "Confirmed test policy", review_confirmed=True)
    assert changed["snapshot"]["ontology"]["constraints"]
    missing = workspace.check(check_request())
    assert missing["decision"] is None
    missing_export = workspace.export(missing["run_id"])
    assert verify_evidence_export(missing_export)["passed"]
    csv_source = training_csv(workspace)
    facts = workspace.propose_training_facts(csv_source["id"], changed["id"], "Test CSV")
    trained = workspace.publish(facts["id"], changed["id"], "Confirmed test CSV", review_confirmed=True)
    allowed = workspace.check(check_request())
    assert allowed["decision"] == original["decision"]
    bundle = workspace.export(allowed["run_id"])
    assert verify_evidence_export(bundle)["passed"]
    ids = {item["id"] for item in bundle["sources"]}
    assert {source["id"], csv_source["id"]} <= ids
    assert csv_source["id"] in {row["id"] for row in workspace.search("stu01", version_id=trained["id"])}
    assert workspace.export(original["run_id"]) == old_export
    workspace.rollback("demo-initial", trained["id"], "Restore")
    assert workspace.check(check_request())["snapshot_hash"] == original["snapshot_hash"]
    assert verify_evidence_export(bundle)["passed"]
    assert verify_evidence_export(old_export)["passed"]
    assert workspace.export(missing["run_id"]) == missing_export

    changed_bundle = copy.deepcopy(bundle)
    changed_bundle["version"]["snapshot"]["training_records"]["tr-1"]["person_id"] = "stu02"
    new_hash = hashlib.sha256(encode(changed_bundle["version"]["snapshot"]).encode()).hexdigest()
    changed_bundle["version"]["sha256"] = new_hash
    changed_bundle["run"]["result"]["snapshot_hash"] = new_hash
    assert not verify_evidence_export(changed_bundle)["passed"]
    no_policy = copy.deepcopy(bundle)
    no_policy["sources"] = [row for row in no_policy["sources"] if row["id"] != source["id"]]
    assert not verify_evidence_export(no_policy)["passed"]


def test_schema_candidate_respects_active_version_compare_and_source_change(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "conflicts.sqlite3")
    source, delta = import_policy(workspace)
    request = {"parent_id": "demo-initial", "label": "TEST", "note": "TEST", "delta": delta}
    first = workspace.propose_schema_delta(request)
    stale = workspace.propose_schema_delta(request)
    published = workspace.publish(first["id"], "demo-initial", "Review", review_confirmed=True)
    with pytest.raises(WorkspaceError):
        workspace.publish(stale["id"], "demo-initial", "Stale", review_confirmed=True)
    assert workspace.active_id() == published["id"]
    with workspace.connect(write=True) as connection:
        connection.execute("UPDATE documents SET raw=? WHERE id=?", (b"changed", source["id"]))
    assert not workspace.preview(stale["id"])["structural_validation"]["accepted"]


def test_new_policy_mapping_requires_new_review_and_keeps_old_export(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "policy-revision.sqlite3")
    _, delta = import_policy(workspace)
    first = workspace.propose_schema_delta({"parent_id": "demo-initial", "label": "TEST",
                                            "note": "TEST", "delta": delta})
    active = workspace.publish(first["id"], "demo-initial", "Review", review_confirmed=True)
    before = workspace.check(check_request())
    frozen = workspace.export(before["run_id"])
    _, revision = import_policy(workspace, "合成制度第二版：易燃类别的培训前置条件维持，需要重新核对适用性。")
    revision["operations"] = []
    revision["alignment"]["document_version"] = "test-2"
    candidate = workspace.propose_schema_delta({"parent_id": active["id"], "label": "规范第二版",
                                                "note": "复核新版条款", "delta": revision})
    assert candidate["snapshot"]["schema_review"]["confirmed"] is False
    assert workspace.active_id() == active["id"]
    mapping = candidate["snapshot"]["ontology"]["alignments"]
    assert len(mapping) == 1 and mapping[0]["document_version"] == "test-2"
    assert mapping[0]["review_status"] == "proposed"
    with pytest.raises(WorkspaceError):
        workspace.publish(candidate["id"], active["id"], "未再次确认")
    current = workspace.publish(candidate["id"], active["id"], "重新核对适用性", review_confirmed=True)
    assert current["sha256"] != active["sha256"]
    assert verify_evidence_export(workspace.export(workspace.check(check_request())["run_id"]))["passed"]
    assert workspace.export(before["run_id"]) == frozen
    assert verify_evidence_export(frozen)["passed"]
    workspace.rollback(active["id"], current["id"], "恢复既有规范")
    assert workspace.ontology()["alignments"][0]["document_version"] == "test-1"


def test_publishing_rechecks_sources_after_preview(tmp_path, monkeypatch):
    workspace = Workspace(ROOT, tmp_path / "publish-race.sqlite3")
    source, delta = import_policy(workspace)
    candidate = workspace.propose_schema_delta({"parent_id": "demo-initial", "label": "TEST",
                                                "note": "TEST", "delta": delta})
    preview = workspace.preview

    def change_after_preview(candidate_id):
        result = preview(candidate_id)
        with workspace.connect(write=True) as connection:
            connection.execute("UPDATE documents SET raw=? WHERE id=?", (b"changed", source["id"]))
        return result

    monkeypatch.setattr(workspace, "preview", change_after_preview)
    with pytest.raises(WorkspaceError):
        workspace.publish(candidate["id"], "demo-initial", "Review", review_confirmed=True)
    assert workspace.active_id() == "demo-initial"


def test_operational_ledger_reimport_preserves_training_prerequisite(tmp_path):
    from ontolens.documents import parse_document
    from tests.test_ledger_import import activate, request

    workspace = Workspace(ROOT, tmp_path / "operational-schema.sqlite3", seed_demo=False)
    manifest, files, _, _, active = activate(workspace)
    _, delta = import_policy(workspace, kind="private")
    candidate = workspace.propose_schema_delta({"parent_id": active["id"], "label": "TEST",
                                               "note": "Local policy fixture", "delta": delta})
    policy = workspace.publish(candidate["id"], active["id"], "Local fixture review", review_confirmed=True)
    assert workspace.check(request())["decision"] is None
    reimport = workspace.import_ledger_bundle(manifest, files)
    assert reimport["snapshot"]["ontology"] == policy["snapshot"]["ontology"]
    published = workspace.publish(reimport["id"], policy["id"], "Reimport fixture ledgers")
    assert workspace.check(request())["decision"] is None
    raw = b"id,person_id,hazard_classes,valid_from,valid_until\ntr-1,operator_847,FLAMMABLE,2026-01-01,2026-12-31\n"
    media, chunks = parse_document("training.csv", raw)
    source = workspace.import_document("training.csv", media, raw, chunks, "private")
    facts = workspace.propose_training_facts(source["id"], published["id"], "Private fixture CSV")
    workspace.publish(facts["id"], published["id"], "Local CSV review", review_confirmed=True)
    final = workspace.check(request())
    assert final["decision"]["action"] == "ALLOW" and final["mode"] == "imported_workspace"
    assert verify_evidence_export(workspace.export(final["run_id"]))["passed"]
