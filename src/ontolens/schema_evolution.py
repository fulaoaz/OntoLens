"""Finite schema changes and source-bound training facts; never executes code."""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import re
from datetime import date

from ontolens.catalog import HAZARD_CLASSES


_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,79}")
_HASH = re.compile(r"[a-f0-9]{64}")
_FIELDS = ("types", "relations", "properties", "constraints", "evidence_refs", "alignments")
_TRAINING_FIELDS = {"id", "person_id", "hazard_classes", "valid_from", "valid_until"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value, label, limit=500):
    _require(isinstance(value, str) and bool(value.strip()) and len(value) <= limit, label + " invalid")
    return value


def _id(value):
    _require(isinstance(value, str) and _ID.fullmatch(value), "identifier invalid")
    return value


def _exact(value, required, optional=()):
    _require(isinstance(value, dict) and set(required) <= value.keys()
             and value.keys() <= set(required) | set(optional), "unexpected or missing fields")


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _date(value):
    _require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "ISO date required")
    return date.fromisoformat(value)


def _dates(start, end):
    first = _date(start)
    last = None if end is None else _date(end)
    _require(last is None or first <= last, "date interval reversed")


def _classes(values):
    _require(isinstance(values, list) and 1 <= len(values) <= len(HAZARD_CLASSES)
             and all(isinstance(value, str) and value in HAZARD_CLASSES for value in values)
             and len(set(values)) == len(values), "hazard classes invalid")


def seal_schema(schema: dict) -> dict:
    value = copy.deepcopy(schema)
    value.pop("version", None)
    value.pop("content_hash", None)
    digest = hashlib.sha256(_json(value).encode()).hexdigest()
    return {**value, "version": "ontolens-schema-" + digest[:16], "content_hash": digest}


def _normalized(schema):
    _require(isinstance(schema, dict), "schema must be an object")
    value = copy.deepcopy(schema)
    for key in _FIELDS:
        value.setdefault(key, [])
        _require(isinstance(value[key], list) and len(value[key]) <= 256, "schema list invalid")
    return value


def _index(rows):
    result = {}
    for row in rows:
        _require(isinstance(row, dict), "schema member invalid")
        identifier = _id(row.get("identifier"))
        _require(identifier not in result, "duplicate schema identifier")
        result[identifier] = row
    return result


def _check_schema(schema):
    types, relations, properties, constraints = (_index(schema[name]) for name in _FIELDS[:4])
    for relation in relations.values():
        _require(relation.get("subject_type") in types and relation.get("object_type") in types,
                 "relation endpoint type missing")
    for prop in properties.values():
        _require(prop.get("owner_type") in types and prop.get("value_type") in {"date", "string", "string_set"}
                 and type(prop.get("required")) is bool, "property type invalid")
    for constraint in constraints.values():
        _exact(constraint, {"identifier", "kind", "record_type", "person_relation", "class_relation",
                            "valid_from_property", "valid_until_property", "hazard_classes",
                            "valid_from", "valid_until"})
        _require(constraint["kind"] == "requires_valid_training"
                 and constraint["record_type"] == "TrainingRecord" and "TrainingRecord" in types,
                 "unsupported constraint")
        person = relations.get(constraint["person_relation"], {})
        classes = relations.get(constraint["class_relation"], {})
        _require((person.get("subject_type"), person.get("object_type")) == ("Person", "TrainingRecord")
                 and (classes.get("subject_type"), classes.get("object_type")) == ("TrainingRecord", "HazardClass"),
                 "training relations have incompatible types")
        for field in ("valid_from_property", "valid_until_property"):
            prop = properties.get(constraint[field], {})
            _require(prop.get("owner_type") == "TrainingRecord" and prop.get("value_type") == "date"
                     and prop.get("required") is True, "training date property missing")
        _classes(constraint["hazard_classes"])
        _dates(constraint["valid_from"], constraint["valid_until"])


def _reference(ref, sources):
    _exact(ref, {"source_id", "locator", "sha256"})
    _text(ref["source_id"], "source_id", 80)
    _text(ref["locator"], "locator", 200)
    _require(isinstance(ref["sha256"], str) and _HASH.fullmatch(ref["sha256"]), "source hash invalid")
    document = sources.get(ref["source_id"])
    _require(isinstance(document, dict), "source missing")
    raw = document.get("raw")
    _require(isinstance(raw, bytes) and hashlib.sha256(raw).hexdigest() == ref["sha256"]
             and document.get("sha256") == ref["sha256"], "source bytes or hash changed")
    chunks = [c for c in document.get("chunks", []) if c.get("locator") == ref["locator"]]
    _require(len(chunks) == 1 and isinstance(chunks[0].get("text"), str)
             and bool(chunks[0]["text"].strip()), "source locator missing or ambiguous")


def apply_schema_delta(schema: dict, delta: dict) -> dict:
    _exact(delta, {"operations", "evidence_refs", "alignment"})
    _require(isinstance(delta["operations"], list) and len(delta["operations"]) <= 32,
             "at most 32 schema operations required")
    _require(isinstance(delta["evidence_refs"], list) and 1 <= len(delta["evidence_refs"]) <= 16,
             "source references required")
    _require(len({_json(ref) for ref in delta["evidence_refs"]}) == len(delta["evidence_refs"]),
             "duplicate source reference")
    current = _normalized(schema)
    groups = {"add_type": "types", "add_relation": "relations",
              "add_property": "properties", "add_constraint": "constraints"}
    for operation in delta["operations"]:
        _require(isinstance(operation, dict) and operation.get("op") in groups, "unknown schema operation")
        op = operation["op"]
        required = {
            "add_type": {"op", "identifier", "label", "description"},
            "add_relation": {"op", "identifier", "label", "description", "subject_type", "object_type"},
            "add_property": {"op", "identifier", "label", "owner_type", "value_type", "required"},
            "add_constraint": {"op", "identifier", "kind", "record_type", "person_relation", "class_relation",
                               "valid_from_property", "valid_until_property", "hazard_classes",
                               "valid_from", "valid_until"},
        }[op]
        _exact(operation, required)
        _id(operation["identifier"])
        for key in ("label", "description"):
            if key in operation:
                _text(operation[key], key)
        group = groups[op]
        _require(operation["identifier"] not in _index(current[group]), "schema identifier already exists")
        current[group].append({key: copy.deepcopy(value) for key, value in operation.items() if key != "op"})
    _check_schema(current)
    alignment = delta["alignment"]
    _exact(alignment, {"authority", "document_version", "clause_locator", "local_element",
                       "mapping_kind", "scope", "review_status"}, {"source_id"})
    for key in ("authority", "document_version", "clause_locator", "scope"):
        _text(alignment[key], key)
    _require(alignment["mapping_kind"] == "prerequisite_only" and alignment["review_status"] == "proposed",
             "alignment must be a proposed prerequisite")
    identifiers = {item["identifier"] for name in _FIELDS[:4] for item in current[name]}
    _require(alignment["local_element"] in identifiers, "alignment element missing")
    refs = [ref for ref in delta["evidence_refs"] if isinstance(ref, dict)
            and ref.get("locator") == alignment["clause_locator"]
            and ("source_id" not in alignment or ref.get("source_id") == alignment["source_id"])]
    _require(len(refs) == 1, "alignment source must be unambiguous")
    mapping = {**copy.deepcopy(alignment), "source_ref": copy.deepcopy(refs[0])}
    # A new edition may reaffirm the same prerequisite without adding a type.
    # Replace only the matching mapping in this *candidate*; the published
    # snapshot and its review stay frozen until a separate explicit approval.
    matching = [item for item in current["alignments"] if all(
        item[key] == alignment[key] for key in ("authority", "scope", "local_element"))]
    _require(len(matching) <= 1, "ambiguous previous alignment")
    if matching:
        previous = matching[0]
        _require(previous["document_version"] != mapping["document_version"]
                 or previous["source_ref"] != mapping["source_ref"], "alignment unchanged")
        current["alignments"].remove(previous)
    else:
        _require(bool(delta["operations"]), "empty delta needs an existing alignment")
    current["alignments"].append(mapping)
    for ref in delta["evidence_refs"]:
        if ref not in current["evidence_refs"]:
            current["evidence_refs"].append(copy.deepcopy(ref))
    _require(all(len(current[key]) <= 256 for key in _FIELDS), "schema size limit")
    return seal_schema(current)


def validate_schema_delta(delta: dict, schema: dict, sources: dict) -> dict:
    try:
        proposed = apply_schema_delta(schema, delta)
        for ref in proposed["evidence_refs"]:
            _reference(ref, sources)
        return {"passed": True, "issues": [], "schema": proposed,
                "professional_review_verified": False}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {"passed": False, "issues": ["schema_or_evidence_invalid"], "schema": None,
                "professional_review_verified": False}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def training_from_source(document: dict, catalog: dict) -> dict:
    raw = document["raw"]
    _require(isinstance(raw, bytes) and 0 < len(raw) <= 4 * 1024 * 1024
             and hashlib.sha256(raw).hexdigest() == document["sha256"], "training source hash mismatch")
    text = raw.decode("utf-8-sig")
    _require(len(text) <= 150_000, "training source too large")
    csv_input = document["media_type"] == "text/csv" or document["title"].lower().endswith(".csv")
    if csv_input:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        _require(reader.fieldnames is not None and len(reader.fieldnames) == len(set(reader.fieldnames))
                 and set(reader.fieldnames) == _TRAINING_FIELDS, "training CSV fields invalid")
        rows = list(reader)
        locators = ["R" + str(index + 2) for index in range(len(rows))]
    else:
        _require(document["title"].lower().endswith(".json"), "training source must be CSV or JSON")
        decoder = json.JSONDecoder(object_pairs_hook=_unique,
                                   parse_constant=lambda value: (_ for _ in ()).throw(ValueError("non-finite JSON")))
        rows = decoder.decode(text)
        _require(isinstance(rows, list), "training JSON must be an array")
        position = text.index("[") + 1
        locators = []
        for _ in rows:
            while position < len(text) and text[position] in " \r\n\t,":
                position += 1
            locators.append("L" + str(text.count("\n", 0, position) + 1))
            _, position = decoder.raw_decode(text, position)
    _require(1 <= len(rows) <= 1000, "one to 1000 training records required")
    records = {}
    for row, locator in zip(rows, locators, strict=True):
        _exact(row, _TRAINING_FIELDS)
        record = copy.deepcopy(row)
        identifier = _id(record["id"])
        _require(identifier not in records, "duplicate training record")
        _require(record["person_id"] in catalog["people"], "unknown training person")
        if csv_input:
            record["hazard_classes"] = record["hazard_classes"].split("|")
            record["valid_until"] = record["valid_until"] or None
        _classes(record["hazard_classes"])
        _dates(record["valid_from"], record["valid_until"])
        record["evidence_ref"] = {"source_id": document["id"], "locator": locator,
                                  "sha256": document["sha256"]}
        _reference(record["evidence_ref"], {document["id"]: document})
        records[identifier] = record
    return records


def evolved_references(snapshot: dict) -> list[dict]:
    refs = list(snapshot.get("ontology", {}).get("evidence_refs", []))
    refs.extend(row["evidence_ref"] for row in snapshot.get("training_records", {}).values())
    return refs


def validate_evolved_snapshot(snapshot: dict, sources: dict) -> dict:
    if "ontology" not in snapshot:
        return {"passed": "training_records" not in snapshot, "issues": []}
    try:
        ontology = snapshot["ontology"]
        _require(isinstance(ontology, dict) and all(key in ontology for key in _FIELDS), "schema structure invalid")
        _check_schema(ontology)
        sealed = seal_schema(ontology)
        _require(ontology.get("content_hash") == sealed["content_hash"]
                 and ontology.get("version") == sealed["version"], "schema hash mismatch")
        _require(isinstance(ontology["alignments"], list), "alignment list invalid")
        for alignment in ontology["alignments"]:
            _require(alignment["mapping_kind"] == "prerequisite_only" and alignment["review_status"] == "proposed",
                     "alignment semantics invalid")
            _require(alignment["source_ref"] in ontology["evidence_refs"], "alignment reference missing")
        records = snapshot.get("training_records", {})
        _require(isinstance(records, dict) and len(records) <= 5000, "training records invalid")
        for ref in evolved_references(snapshot):
            _reference(ref, sources)
        parsed = {}
        for identifier, record in records.items():
            source_id = record["evidence_ref"]["source_id"]
            if source_id not in parsed:
                parsed[source_id] = training_from_source(sources[source_id], snapshot["catalog"])
            _require(record == parsed[source_id].get(identifier), "training fact differs from original")
        return {"passed": True, "issues": [], "professional_review_verified": False}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, UnicodeError, csv.Error):
        return {"passed": False, "issues": ["schema_or_training_evidence_invalid"],
                "professional_review_verified": False}


def evaluate_schema_requirements(snapshot: dict, request: dict) -> dict:
    if "ontology" not in snapshot:
        return {"passed": True, "reason_code": None, "evidence_refs": []}
    try:
        ontology = snapshot["ontology"]
        _check_schema(ontology)
        _require(seal_schema(ontology) == ontology, "schema hash mismatch")
        if snapshot.get("schema_review", {}).get("confirmed") is not True:
            return {"passed": False, "reason_code": "SCHEMA_REVIEW_REQUIRED", "evidence_refs": ontology["evidence_refs"]}
        lot = snapshot["catalog"]["lots"][request["lot_id"]]
        hazard = snapshot["catalog"]["chemicals"][lot["chemical_id"]]["hazard_class"]
        at = _date(request["as_of"])
        used = []
        for constraint in ontology["constraints"]:
            if hazard not in constraint["hazard_classes"] or at < _date(constraint["valid_from"]):
                continue
            if constraint["valid_until"] and at > _date(constraint["valid_until"]):
                return {"passed": False, "reason_code": "POLICY_REVIEW_REQUIRED", "evidence_refs": ontology["evidence_refs"]}
            matches = [record for record in snapshot.get("training_records", {}).values()
                       if record["person_id"] == request["requester_id"]
                       and hazard in record["hazard_classes"]
                       and _date(record["valid_from"]) <= at
                       and (record["valid_until"] is None or at <= _date(record["valid_until"]))]
            if not matches:
                return {"passed": False, "reason_code": "TRAINING_EVIDENCE_REQUIRED", "evidence_refs": ontology["evidence_refs"]}
            used.extend(record["evidence_ref"] for record in matches)
        return {"passed": True, "reason_code": None, "evidence_refs": ontology["evidence_refs"] + used}
    except (ValueError, TypeError, KeyError, AttributeError):
        return {"passed": False, "reason_code": "SCHEMA_INVALID", "evidence_refs": []}
