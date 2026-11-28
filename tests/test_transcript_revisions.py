"""Corrections append evidence; they never rewrite earlier citations."""
import copy
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
Image = pytest.importorskip("PIL.Image")

from ontolens.access import authorize
from ontolens.export_verification import verify_evidence_export
from ontolens.web import create_app
from ontolens.workspace import Workspace, WorkspaceError
from tests.schema_fixtures import check_request

ROOT = Path(__file__).resolve().parents[1]


def image_source(workspace, kind="synthetic", allow=False):
    output = BytesIO()
    Image.new("RGB", (400, 200), "white").save(output, format="PNG")
    return workspace.import_document("synthetic-record.png", "image/png", output.getvalue(), [
        {"locator": "OCR1 [10,10–300,40]（未核验）", "text": "stu01 FLAMMABE",
         "box": [10, 10, 300, 40], "image_size": [400, 200], "confidence": 0.81},
        {"locator": "OCR2 [10,50–300,80]（未核验）", "text": "2026-12-31",
         "box": [10, 50, 300, 80], "image_size": [400, 200], "confidence": None},
    ], kind, allow)


def payload(source, text="stu01 FLAMMABLE"):
    return {"expected_source_sha256": source["sha256"], "note": "对照合成原图纠正拼写",
            "corrections": [{"locator": source["chunks"][0]["locator"], "text": text}]}


def test_correction_appends_with_parent_identity_and_inherits_permissions(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "corrections.sqlite3")
    original = image_source(workspace, "private")
    before = workspace.document(original["id"], include_raw=True)
    revision = workspace.revise_transcript(original["id"], payload(original))
    corrected = revision["source"]
    assert corrected["id"] != original["id"]
    assert corrected["sha256"] != original["sha256"]
    assert corrected["kind"] == "private" and corrected["external_model_allowed"] is False
    assert revision["parent_source_id"] == original["id"]
    assert corrected["transcript_revision"]["parent_sha256"] == original["sha256"]
    assert corrected["chunks"][0]["text"] == "stu01 FLAMMABLE"
    assert corrected["chunks"][0]["box"] == original["chunks"][0]["box"]
    assert corrected["chunks"][0]["confidence"] is None
    assert corrected["chunks"][1] == original["chunks"][1]
    assert workspace.document(original["id"], include_raw=True) == before
    assert workspace.active_id() == "demo-initial"


def test_revision_chain_and_original_image_are_in_export_closure(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "chain.sqlite3")
    original = image_source(workspace)
    old_run = workspace.check(check_request())
    old_export = workspace.export(old_run["run_id"])
    first = workspace.revise_transcript(original["id"], payload(original))["source"]
    second = workspace.revise_transcript(first["id"], payload(first, "stu01 FLAMMABLE ACID"))["source"]
    candidate = workspace.propose({"parent_id": workspace.active_id(), "requester_id": "stu01",
        "classes": ["FLAMMABLE", "ACID"], "source_id": second["id"],
        "locator": second["chunks"][0]["locator"], "note": "合成资料核对",
        "valid_from": "2026-01-01", "valid_until": "2026-12-31"})
    workspace.publish(candidate["id"], "demo-initial", "合成资料核对")
    exported = workspace.export(workspace.check(check_request())["run_id"])
    assert {original["id"], first["id"], second["id"]} <= {s["id"] for s in exported["sources"]}
    assert verify_evidence_export(exported)["passed"]
    broken = copy.deepcopy(exported)
    broken["sources"] = [s for s in broken["sources"] if s["id"] != original["id"]]
    assert not verify_evidence_export(broken)["passed"]
    tampered = copy.deepcopy(exported)
    next(s for s in tampered["sources"] if s["id"] == second["id"])["chunks"][0]["text"] = "injected"
    assert not verify_evidence_export(tampered)["passed"]
    assert workspace.export(old_run["run_id"]) == old_export


def test_changed_ancestor_cannot_support_a_candidate(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "changed-ancestor.sqlite3")
    original = image_source(workspace)
    edited = workspace.revise_transcript(original["id"], payload(original))["source"]
    with workspace.connect(write=True) as connection:
        connection.execute("UPDATE documents SET raw=? WHERE id=?", (b"changed", original["id"]))
    with pytest.raises(WorkspaceError):
        workspace.propose({"parent_id": workspace.active_id(), "requester_id": "stu01",
            "classes": ["FLAMMABLE"], "source_id": edited["id"], "locator": edited["chunks"][0]["locator"],
            "note": "合成核对", "valid_from": "2026-01-01", "valid_until": "2026-12-31"})


def test_depth_limit_is_rejected_before_saving_an_unusable_revision(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "depth-limit.sqlite3")
    current = image_source(workspace)
    for index in range(32):
        current = workspace.revise_transcript(current["id"], payload(current, f"synthetic correction {index}"))["source"]
    before = workspace.documents()
    with pytest.raises(WorkspaceError, match="32"):
        workspace.revise_transcript(current["id"], payload(current, "unusable level 33"))
    assert workspace.documents() == before
    assert workspace._source_closure([current["id"]])[current["id"]]["chunks"] == current["chunks"]


@pytest.mark.parametrize("change", [
    lambda p: p.update(expected_source_sha256="0" * 64),
    lambda p: p.update(note=""),
    lambda p: p.update(corrections=[]),
    lambda p: p["corrections"][0].update(locator="missing"),
    lambda p: p["corrections"][0].update(text=""),
    lambda p: p["corrections"].append(dict(p["corrections"][0])),
    lambda p: p.update(external_model_allowed=True),
    lambda p: p.update(actor="forged-user"),
])
def test_invalid_corrections_do_not_insert_documents(tmp_path, change):
    workspace = Workspace(ROOT, tmp_path / "invalid.sqlite3")
    original = image_source(workspace)
    request = payload(original)
    change(request)
    before = workspace.documents()
    with pytest.raises(WorkspaceError):
        workspace.revise_transcript(original["id"], request)
    assert workspace.documents() == before


def test_revision_http_requires_csrf_and_preserves_server_identity(tmp_path):
    app = create_app(ROOT, tmp_path / "http.sqlite3", seed_demo=True)
    with TestClient(app) as client:
        token = client.get("/api/status").json()["csrf_token"]
        client.headers["X-OntoLens-Token"] = token
        output = BytesIO()
        Image.new("RGB", (20, 20), "white").save(output, format="PNG")
        original = client.post("/api/documents", data={"kind": "synthetic", "transcript": "stu01 FLAMMABE"},
                               files={"file": ("image.png", output.getvalue())}).json()
        client.headers.pop("X-OntoLens-Token")
        endpoint = f"/api/documents/{original['id']}/transcript-revisions"
        assert client.post(endpoint, json=payload(original)).status_code == 403
        client.headers["X-OntoLens-Token"] = token
        response = client.post(endpoint, json=payload(original))
        assert response.status_code == 201, response.text
        source = response.json()["source"]
        assert client.get(f"/api/documents/{source['id']}").json()["transcript_revision"]["note"]
        assert client.post(endpoint, json={**payload(original), "actor": "forged"}).status_code == 422


@pytest.mark.parametrize("role,allowed", [("admin", True), ("operator", True), ("reviewer", False), ("viewer", False)])
def test_only_document_edit_roles_can_correct(role, allowed):
    assert authorize(role, "/api/documents/source-id/transcript-revisions", "POST") is allowed
