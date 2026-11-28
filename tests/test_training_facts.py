import json
from pathlib import Path

import pytest

from ontolens.documents import parse_document
from ontolens.workspace import Workspace, WorkspaceError
from tests.schema_fixtures import import_policy, training_csv, check_request

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workspace(tmp_path):
    return Workspace(ROOT, tmp_path / "training.sqlite3")


def publish_schema(workspace):
    source, delta = import_policy(workspace)
    candidate = workspace.propose_schema_delta({
        "parent_id": workspace.active_id(), "label": "SYNTHETIC TRAINING POLICY",
        "note": "Test fixture only", "delta": delta,
    })
    published = workspace.publish(candidate["id"], candidate["parent_id"], "Synthetic confirmation",
                                  review_confirmed=True)
    return source, candidate, published


def test_training_csv_is_pending_until_confirmed_and_changes_only_relevant_requests(workspace):
    _, _, published = publish_schema(workspace)
    missing = workspace.check(check_request())
    assert missing["status"] == "needs_review"
    assert missing["review"]["reason_code"] == "TRAINING_EVIDENCE_REQUIRED"
    source = training_csv(workspace)
    candidate = workspace.propose_training_facts(source["id"], published["id"], "Uploaded test training CSV")
    assert candidate["patch"]["type"] == "training_facts"
    assert workspace.active_id() == published["id"]
    preview = workspace.preview(candidate["id"])
    assert preview["structural_validation"]["accepted"]
    assert any(change["after"]["decision"]["action"] == "ALLOW" for change in preview["changes"])
    with pytest.raises(WorkspaceError):
        workspace.publish(candidate["id"], published["id"], "No explicit review")
    workspace.publish(candidate["id"], published["id"], "Reviewed original test CSV", review_confirmed=True)
    allowed = workspace.check(check_request())
    assert allowed["decision"]["action"] == "ALLOW"
    assert any(edge["source_id"] == source["id"] and edge["locator"] == "R2" for edge in allowed["evidence"])
    assert workspace.check(check_request(as_of="2027-01-01"))["status"] == "needs_review"
    unaffected = workspace.check(check_request(lot_id="lot_acid", destination_cabinet_id="cab_acid"))
    assert unaffected["status"] == "ready"


def test_pretty_json_training_records_keep_original_line_mapping(workspace):
    publish_schema(workspace)
    rows = [{"id": "tr-json", "person_id": "stu01", "hazard_classes": ["FLAMMABLE"],
             "valid_from": "2026-01-01", "valid_until": "2026-12-31"}]
    raw = json.dumps(rows, indent=2).encode()
    media, chunks = parse_document("records.json", raw)
    source = workspace.import_document("records.json", media, raw, chunks, "synthetic")
    candidate = workspace.propose_training_facts(source["id"], workspace.active_id(), "JSON test fixture")
    assert candidate["snapshot"]["training_records"]["tr-json"]["evidence_ref"]["locator"] == "L2"
    workspace.publish(candidate["id"], candidate["parent_id"], "Review JSON", review_confirmed=True)
    assert workspace.check(check_request())["decision"]["action"] == "ALLOW"


@pytest.mark.parametrize("changes", [
    {"person": "unknown-person"}, {"hazard": "UNKNOWN"}, {"until": "2025-01-01"},
])
def test_invalid_training_does_not_create_candidate_or_change_version(workspace, changes):
    publish_schema(workspace)
    source = training_csv(workspace, **changes)
    before = workspace.candidates(), workspace.active_id()
    with pytest.raises(WorkspaceError):
        workspace.propose_training_facts(source["id"], workspace.active_id(), "Invalid fixture")
    assert (workspace.candidates(), workspace.active_id()) == before


def test_training_requires_schema_and_source_revalidated_in_publish(workspace):
    source = training_csv(workspace)
    with pytest.raises(WorkspaceError):
        workspace.propose_training_facts(source["id"], workspace.active_id(), "No schema")
    publish_schema(workspace)
    candidate = workspace.propose_training_facts(source["id"], workspace.active_id(), "Test fixture")
    with workspace.connect(write=True) as connection:
        connection.execute("UPDATE documents SET raw=? WHERE id=?", (b"corrupted", source["id"]))
    assert not workspace.preview(candidate["id"])["structural_validation"]["accepted"]
    with pytest.raises(WorkspaceError):
        workspace.publish(candidate["id"], candidate["parent_id"], "Reject modified source", review_confirmed=True)


def test_conflicting_record_id_requires_a_new_id_not_silent_overwrite(workspace):
    publish_schema(workspace)
    source = training_csv(workspace)
    first = workspace.propose_training_facts(source["id"], workspace.active_id(), "First record")
    workspace.publish(first["id"], first["parent_id"], "First confirmation", review_confirmed=True)
    conflicting = training_csv(workspace, until="2026-12-01")
    with pytest.raises(WorkspaceError):
        workspace.propose_training_facts(conflicting["id"], workspace.active_id(), "Conflicting record")
