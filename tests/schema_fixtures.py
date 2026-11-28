"""Explicitly invented training-policy fixtures for software contracts."""
import copy
from ontolens.documents import parse_document


def import_policy(workspace, text="合成制度：人员领用易燃类别前须有覆盖类别且仍有效的培训完成记录。", **options):
    raw = text.encode("utf-8")
    media, chunks = parse_document("synthetic-training-policy.txt", raw)
    source = workspace.import_document("synthetic-training-policy.txt", media, raw, chunks,
                                       options.get("kind", "synthetic"), options.get("allow", False))
    reference = {"source_id": source["id"], "locator": "L1", "sha256": source["sha256"]}
    return source, {
        "operations": [
            {"op": "add_type", "identifier": "TrainingRecord", "label": "培训记录", "description": "合成完成记录"},
            {"op": "add_relation", "identifier": "completed_training", "label": "完成培训",
             "subject_type": "Person", "object_type": "TrainingRecord", "description": "带来源的完成记录"},
            {"op": "add_relation", "identifier": "covers_class", "label": "覆盖类别",
             "subject_type": "TrainingRecord", "object_type": "HazardClass", "description": "培训覆盖类别"},
            {"op": "add_property", "identifier": "training_valid_from", "label": "生效日",
             "owner_type": "TrainingRecord", "value_type": "date", "required": True},
            {"op": "add_property", "identifier": "training_valid_until", "label": "有效至",
             "owner_type": "TrainingRecord", "value_type": "date", "required": True},
            {"op": "add_constraint", "identifier": "valid_training_required", "kind": "requires_valid_training",
             "record_type": "TrainingRecord", "person_relation": "completed_training",
             "class_relation": "covers_class", "valid_from_property": "training_valid_from",
             "valid_until_property": "training_valid_until", "hazard_classes": ["FLAMMABLE"],
             "valid_from": "2026-01-01", "valid_until": "2026-12-31"},
        ],
        "evidence_refs": [reference],
        "alignment": {"authority": "SYNTHETIC DEVELOPMENT POLICY", "document_version": "test-1",
                      "clause_locator": "L1", "local_element": "valid_training_required",
                      "mapping_kind": "prerequisite_only", "scope": "合成研发实验室",
                      "review_status": "proposed"},
    }


def training_csv(workspace, *, person="stu01", until="2026-12-31", hazard="FLAMMABLE"):
    raw = f"id,person_id,hazard_classes,valid_from,valid_until\ntr-1,{person},{hazard},2026-01-01,{until}\n".encode()
    media, chunks = parse_document("training.csv", raw)
    return workspace.import_document("training.csv", media, raw, chunks, "synthetic")


def check_request(**changes):
    return {"request_id": "TRAINING-FIXTURE", "requester_id": "stu01", "lot_id": "lot_eth",
            "destination_cabinet_id": "cab_flam", "quantity": 100, "unit": "mL",
            "as_of": "2026-11-26", **changes}
