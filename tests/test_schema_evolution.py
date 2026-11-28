import copy
from pathlib import Path

import pytest

from ontolens.ontology import schema
from ontolens.schema_evolution import apply_schema_delta, validate_schema_delta, validate_evolved_snapshot
from ontolens.workspace import Workspace
from tests.schema_fixtures import import_policy

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fixture(tmp_path):
    workspace = Workspace(ROOT, tmp_path / "schema.sqlite3")
    source, delta = import_policy(workspace)
    return workspace, source, delta, {source["id"]: workspace.document(source["id"], include_raw=True)}


def test_valid_schema_delta_is_immutable_source_bound_and_hashed(fixture):
    workspace, source, delta, sources = fixture
    original = schema()
    before = copy.deepcopy(original)
    report = validate_schema_delta(delta, original, sources)
    assert report["passed"], report
    assert original == before
    evolved = report["schema"]
    assert evolved["content_hash"] and evolved["version"] != original["version"]
    assert any(row["identifier"] == "TrainingRecord" for row in evolved["types"])
    assert evolved["evidence_refs"] == delta["evidence_refs"]
    assert evolved["alignments"][0]["review_status"] == "proposed"
    assert workspace.active_id() == "demo-initial"
    assert apply_schema_delta(original, delta) == evolved


@pytest.mark.parametrize("mutation", [
    lambda d: d["operations"][0].update(op="execute_code"),
    lambda d: d["operations"][0].update(identifier="Person"),
    lambda d: d["operations"][1].update(subject_type="Unknown"),
    lambda d: d["operations"][3].update(value_type="python"),
    lambda d: d["operations"][-1].update(kind="eval"),
    lambda d: d["operations"][-1].update(person_relation="lot_of"),
    lambda d: d["operations"][-1].update(valid_until="2025-12-31"),
    lambda d: d["evidence_refs"].clear(),
    lambda d: d["evidence_refs"][0].update(locator="L999"),
    lambda d: d["evidence_refs"][0].update(sha256="0" * 64),
    lambda d: d["alignment"].update(mapping_kind="equivalent"),
    lambda d: d["alignment"].update(review_status="approved"),
    lambda d: d["alignment"].update(local_element="unknown"),
    lambda d: d.update(code="arbitrary-code"),
])
def test_invalid_operations_references_dates_and_alignment_fail(fixture, mutation):
    _, _, delta, sources = fixture
    mutation(delta)
    report = validate_schema_delta(delta, schema(), sources)
    assert not report["passed"] and report["issues"]


def test_source_bytes_are_checked_even_if_metadata_hash_is_unchanged(fixture):
    _, source, delta, sources = fixture
    sources[source["id"]]["raw"] = b"changed source"
    assert not validate_schema_delta(delta, schema(), sources)["passed"]


def test_evolved_snapshot_rejects_tampered_schema_even_with_outer_hash_recomputed(fixture):
    workspace, _, delta, sources = fixture
    snapshot = copy.deepcopy(workspace.version()["snapshot"])
    snapshot["ontology"] = apply_schema_delta(schema(), delta)
    snapshot["training_records"] = {}
    snapshot["schema_review"] = {"confirmed": True, "actor": "synthetic-test", "note": "contract fixture"}
    assert validate_evolved_snapshot(snapshot, sources)["passed"]
    snapshot["ontology"]["constraints"][0]["hazard_classes"] = ["GENERAL"]
    assert not validate_evolved_snapshot(snapshot, sources)["passed"]


def test_empty_delta_is_not_a_schema_change_without_an_existing_mapping(fixture):
    _, _, delta, sources = fixture
    delta["operations"] = []
    assert not validate_schema_delta(delta, schema(), sources)["passed"]


def test_repeated_same_mapping_is_not_a_revision(fixture):
    _, _, delta, sources = fixture
    evolved = apply_schema_delta(schema(), delta)
    delta["operations"] = []
    assert not validate_schema_delta(delta, evolved, sources)["passed"]
