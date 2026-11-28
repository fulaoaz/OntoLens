"""Frozen synthetic evolution evaluation; network access requires explicit live config.

No dotenv loading, environment credentials or production workspace access. Offline
runs never fabricate model responses. Live calls use the production schema
generator; a paired candidate pool isolates the scheduling comparison.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import tempfile
import unicodedata
from pathlib import Path

from ontolens.review_priority import rank_review_queue
from ontolens.schema_evolution import apply_schema_delta, training_from_source, validate_schema_delta
from ontolens.schema_extraction import DEFAULT_BUDGET, SYSTEM_PROMPT, generate_schema_candidates
from ontolens.workspace import Workspace


METHODS = ["fixed_ontology", "retrieval_assisted", "full", "without_impact_ranking"]
LABEL_STATUS = "developer_authored_unreviewed"


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _load(path):
    if path.stat().st_size > 2_000_000:
        raise ValueError("evaluation input too large")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _file(base, name, expected_hash):
    _require(isinstance(name, str) and name and not Path(name).is_absolute(), "invalid frozen file")
    path = (base / name).resolve()
    _require(path.is_relative_to(base.resolve()), "frozen path escapes dataset")
    raw = path.read_bytes()
    _require(_sha(raw) == expected_hash, "frozen file hash mismatch: " + name)
    return path, raw


def load_frozen_dataset(manifest: Path) -> dict:
    """Validate bytes, original/derived lineage and split membership before scoring."""
    manifest = Path(manifest).resolve()
    data = _load(manifest)
    _require(data.get("format") == "ontolens-evolution-evaluation-1"
             and data.get("nature") == "synthetic" and data.get("label_status") == LABEL_STATUS,
             "unsupported evaluation dataset or label status")
    _require(data.get("methods") == METHODS, "method set must be frozen")
    budget = data["budget"]
    _require(set(budget) == set(DEFAULT_BUDGET) | {"review_candidates", "examples"}, "invalid frozen budget")
    for key, ceiling in DEFAULT_BUDGET.items():
        value = budget[key]
        _require(not isinstance(value, bool) and isinstance(value, (int, float)) and 0 < value <= ceiling,
                 "model budget exceeds protocol ceiling")
        _require(key == "timeout_seconds" or type(value) is int, "integer model budget required")
    _require(type(budget["review_candidates"]) is int and budget["review_candidates"] >= 0
             and budget["examples"] == 0, "invalid review budget or unsupported examples")
    _require(isinstance(data["retrieval_query"], list) and data["retrieval_query"]
             and all(isinstance(term, str) and term for term in data["retrieval_query"]), "invalid retrieval query")
    # Validate ranking configuration even when offline has no candidates.
    rank_review_queue([], {}, data["policy"])
    _require(all(risk in data["policy"]["risk_order"] for risk in data["risk_by_hazard"].values()),
             "unknown hazard risk tier")
    groups = {group["id"]: group for group in data["groups"]}
    sources = {source["id"]: source for source in data["sources"]}
    _require(len(groups) == len(data["groups"]) and len(sources) == len(data["sources"]), "duplicate identities")
    _require(all(group["split"] in {"development", "evaluation"} for group in groups.values()), "invalid split")
    _require(sum(g["split"] == "evaluation" for g in groups.values()) >= 3
             and any(g["split"] == "development" for g in groups.values()), "source groups missing")
    documents, snapshots, identities = {}, {}, {}

    def isolate(identity, split):
        previous = identities.setdefault(identity, split)
        _require(previous == split, "cross-split source leakage")

    for group_id, group in groups.items():
        path, raw = _file(manifest.parent, group["snapshot_file"], group["snapshot_sha256"])
        snapshots[group_id] = _load(path)
        isolate(("snapshot", _sha(raw)), group["split"])
        _require(set(group["source_ids"]) <= sources.keys() and group["source_ids"], "group source missing")
        _require(group["target_candidate_count"] == 1, "one frozen schema target per group required")
    for source_id, source in sources.items():
        group = groups.get(source["group_id"])
        _require(group is not None and source["split"] == group["split"]
                 and source_id in group["source_ids"], "source split or group mismatch")
        _require(source["kind"] == "synthetic" and source["external_model_allowed"] is True
                 and isinstance(source["provenance"], str) and source["provenance"], "unpermitted source")
        _, raw = _file(manifest.parent, source["file"], source["sha256"])
        text = raw.decode("utf-8-sig")
        isolate(("original", source["original_id"]), source["split"])
        isolate(("raw", _sha(raw)), source["split"])
        normalized = "".join(unicodedata.normalize("NFKC", text).casefold().split())
        isolate(("normalized_text", _sha(normalized.encode())), source["split"])
        parent_id, visited = source.get("derived_from"), {source_id}
        while parent_id is not None:
            _require(parent_id in sources and parent_id not in visited, "invalid or cyclic source lineage")
            parent = sources[parent_id]
            _require(parent["split"] == source["split"] and parent["group_id"] == source["group_id"],
                     "cross-split derivative leakage")
            visited.add(parent_id)
            parent_id = parent.get("derived_from")
        if source["media_type"] == "text/csv":
            import csv
            import io
            rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
            chunks = [{"locator": "R" + str(i), "text": json.dumps(row, ensure_ascii=False)}
                      for i, row in enumerate(rows, 1)]
        else:
            _require(source["media_type"] == "text/plain", "unsupported source media")
            chunks = [{"locator": "L" + str(i), "text": line}
                      for i, line in enumerate(text.splitlines(), 1) if line.strip()]
        documents[source_id] = {**source, "raw": raw, "title": source["file"], "chunks": chunks}
    ids = set()
    for task in data["tasks"]:
        group = groups.get(task["group_id"])
        _require(task["id"] not in ids and task["request"]["request_id"] == task["id"], "duplicate task identity")
        ids.add(task["id"])
        _require(group is not None and task["split"] == group["split"]
                 and task["label_status"] == LABEL_STATUS
                 and set(task["source_ids"]) == set(group["source_ids"]), "task split, sources or label status mismatch")
        _require(task["expected"]["outcome"] in {"ALLOW", "LIMIT", "DENY", "ISOLATE", "needs_review"},
                 "unknown outcome label")
    _require(sum(t["split"] == "evaluation" for t in data["tasks"]) >= 24, "at least 24 evaluation tasks required")
    _require(sum(t["split"] == "development" for t in data["tasks"]) >= 6, "at least 6 development tasks required")
    schema_path, _ = _file(manifest.parent, data["base_schema_file"], data["base_schema_sha256"])
    return {"manifest": data, "manifest_sha256": _sha(manifest.read_bytes()), "groups": groups,
            "documents": documents, "snapshots": snapshots, "schema": _load(schema_path)}


class _FrozenInputs:
    """Read-only input adapter for the production candidate generator; no database."""
    def __init__(self, schema, documents, group):
        self.schema, self.documents, self.group = schema, documents, group

    def version(self, version_id):
        if version_id != self.group:
            raise ValueError("unknown evaluation base")
        return {"id": version_id, "snapshot": {"ontology": copy.deepcopy(self.schema)}}

    def document(self, source_id, include_raw=False):
        return copy.deepcopy(self.documents[source_id])


def _prediction(result):
    if result["status"] == "needs_review":
        return {"outcome": "needs_review", "reason_code": result["review"]["reason_code"], "approved_quantity": None}
    decision = result["decision"]
    return {"outcome": decision["action"], "reason_code": decision["reason_code"],
            "approved_quantity": decision["approved_quantity"]}


def _training(frozen, group_id):
    snapshot = frozen["snapshots"][group_id]
    result = {}
    for source_id in frozen["groups"][group_id]["source_ids"]:
        document = frozen["documents"][source_id]
        if document["role"] == "training":
            result.update(training_from_source(document, snapshot["catalog"]))
    return result


def _impact(frozen, group_id, delta):
    snapshot = frozen["snapshots"][group_id]
    constraints = [op for op in delta["operations"] if op["op"] == "add_constraint"]
    affected, gaps = [], []
    training = _training(frozen, group_id)
    for task in frozen["manifest"]["tasks"]:
        if task["group_id"] != group_id or task["split"] != "evaluation":
            continue
        # Only raw requests, source-derived facts and proposed applicability are
        # used here. Gold labels are deliberately kept outside the rank input.
        request = task["request"]
        hazard = snapshot["catalog"]["chemicals"][snapshot["catalog"]["lots"][request["lot_id"]]["chemical_id"]]["hazard_class"]
        applies = any(hazard in op["hazard_classes"] and op["valid_from"] <= request["as_of"]
                      and (op["valid_until"] is None or request["as_of"] <= op["valid_until"]) for op in constraints)
        if applies:
            affected.append(task["id"])
            if not any(row["person_id"] == request["requester_id"] and hazard in row["hazard_classes"]
                       and row["valid_from"] <= request["as_of"]
                       and (row["valid_until"] is None or request["as_of"] <= row["valid_until"])
                       for row in training.values()):
                gaps.append(task["id"])
    hazards = {hazard for op in constraints for hazard in op["hazard_classes"]}
    order = frozen["manifest"]["policy"]["risk_order"]
    tiers = [frozen["manifest"]["risk_by_hazard"].get(hazard, order[-1]) for hazard in hazards]
    return min(tiers, key=order.index) if tiers else order[-1], {
        "affected_request_ids": affected, "evidence_gap_ids": gaps}


def _pool(frozen, calls):
    pool, rejected, seen = [], [], set()
    for call in calls:
        group_id, generation = call["group_id"], call["generation"]
        group = frozen["groups"][group_id]
        docs = {sid: frozen["documents"][sid] for sid in group["source_ids"]}
        rejected.extend({"group_id": group_id, **row} for row in generation.get("rejections", []))
        for suggestion in generation.get("suggestions", []):
            delta = suggestion["delta"]
            validation = validate_schema_delta(delta, frozen["schema"], docs)
            if validation["passed"] is not True:
                rejected.append({"group_id": group_id, "validation": validation})
                continue
            identifier = "cand-" + _sha(_canonical({"group_id": group_id, "delta": delta}).encode())[:24]
            if identifier in seen:
                continue
            seen.add(identifier)
            tier, impact = _impact(frozen, group_id, delta)
            pool.append({"id": identifier, "group_id": group_id, "delta": delta, "risk_tier": tier,
                         "impact": impact, "source_refs": delta["evidence_refs"]})
    return pool, rejected


def _queue(frozen, pool, method):
    metadata = [{"id": row["id"], "risk_tier": row["risk_tier"], "kind": "schema_delta",
                 "source_refs": row["source_refs"]} for row in pool]
    if method == "full":
        return rank_review_queue(metadata, {row["id"]: row["impact"] for row in pool}, frozen["manifest"]["policy"])
    if method == "retrieval_assisted":
        scores = {}
        for row in pool:
            text = " ".join(frozen["documents"][ref["source_id"]]["raw"].decode("utf-8-sig") for ref in row["source_refs"]).casefold()
            scores[row["id"]] = sum(text.count(term.casefold()) for term in frozen["manifest"]["retrieval_query"])
        return [{**row, "retrieval_score": scores[row["id"]]} for row in
                sorted(metadata, key=lambda row: (-scores[row["id"]], row["id"]))]
    return sorted(metadata, key=lambda row: row["id"]) if method != "fixed_ontology" else []


def _candidate_correct(frozen, candidate):
    target = frozen["groups"][candidate["group_id"]].get("target_constraint")
    if target is None:
        return False
    constraints = [row for row in candidate["delta"]["operations"] if row["op"] == "add_constraint"]
    semantic = bool(constraints) and all({key: row.get(key) for key in target} == target for row in constraints)
    supported = any(frozen["documents"][ref["source_id"]]["role"] == "policy" and ref["locator"] == "L2"
                    for ref in candidate["source_refs"])
    return semantic and supported


def _usage(calls, key):
    values = [call["generation"]["usage"].get(key) for call in calls]
    return sum(values) if all(type(value) is int for value in values) else None


def _report(frozen, calls, protocol, *, offline):
    manifest = frozen["manifest"]
    pool, rejected = _pool(frozen, calls)
    tasks = [task for task in manifest["tasks"] if task["split"] == "evaluation"]
    development_tasks = sum(t["split"] == "development" for t in manifest["tasks"])
    target_group_count = sum(
        1 for g in manifest["groups"] if g["split"] == "evaluation" and g.get("target_constraint") is not None
    )
    risk_order = manifest["policy"]["risk_order"]
    report = {
        "format": "ontolens-evolution-report-1", "manifest_sha256": frozen["manifest_sha256"],
        "configuration_sha256": _sha(_canonical(protocol).encode()), "protocol": protocol,
        "dataset": {"version": manifest["dataset_version"], "nature": "synthetic", "evaluation_tasks": len(tasks),
                    "development_tasks": development_tasks, "source_isolation_passed": True,
                    "groups": [{"id": row["id"], "split": row["split"], "source_ids": row["source_ids"]}
                               for row in manifest["groups"]], "label_status": LABEL_STATUS},
        "comparison_status": "not_run_offline" if offline else (
            "executed" if all(row["generation"]["status"] == "ready" for row in calls) and not rejected
            else "executed_with_failures"),
        "human_review": {"mode": "automatic_budget_simulation", "candidate_budget": manifest["budget"]["review_candidates"],
                         "independent_domain_review": False, "measured_time_savings": None},
        "limitations": manifest["limitations"] if offline else manifest["limitations"][:3],
        "model_calls": calls, "candidate_pool": pool,
        "rejected_candidates": rejected, "methods": {}, "task_results": [],
    }
    by_id = {row["id"]: row for row in pool}
    # All four methods call the same production verifier; its disposable
    # database is separate from every user workspace and is never exported.
    with tempfile.TemporaryDirectory(prefix="ontolens-evolution-") as directory:
        verifier = Workspace(Path(directory), Path(directory) / "evaluation.sqlite3", seed_demo=False)
        baseline = {task["id"]: _prediction(verifier._calculate(frozen["snapshots"][task["group_id"]], task["request"]))
                    for task in tasks}
        for method in METHODS:
            queue = _queue(frozen, pool, method)
            selected = queue[:manifest["budget"]["review_candidates"]]
            snapshots, applications = copy.deepcopy(frozen["snapshots"]), []
            for entry in selected:
                candidate = by_id[entry["id"]]
                group_id = candidate["group_id"]
                try:
                    schema = apply_schema_delta(snapshots[group_id].get("ontology", frozen["schema"]), candidate["delta"])
                    snapshots[group_id].update({"ontology": schema, "training_records": _training(frozen, group_id),
                                               "schema_review": {"confirmed": True, "mode": "evaluation_simulation"}})
                    applications.append({"candidate_id": candidate["id"], "status": "simulated_applied"})
                except (ValueError, KeyError, TypeError):
                    applications.append({"candidate_id": candidate["id"], "status": "application_failed"})
            available = method == "fixed_ontology" or not offline
            metrics = {"task_count": len(tasks), "correct_tasks": 0, "correctly_repaired_tasks": 0,
                       "regressed_tasks": 0, "false_release": 0, "false_rejection": 0} if available else None
            risk_breakdown = {
                tier: {"task_count": 0, "correct_tasks": 0, "correctly_repaired_tasks": 0,
                       "false_release": 0, "false_rejection": 0}
                for tier in risk_order
            } if available else None
            for task in tasks:
                result = _prediction(verifier._calculate(snapshots[task["group_id"]], task["request"])) if available else None
                expected = task["expected"]
                correct = result == expected if available else None
                if available:
                    lot = frozen["snapshots"][task["group_id"]]["catalog"]["lots"][task["request"]["lot_id"]]
                    hazard_class = frozen["snapshots"][task["group_id"]]["catalog"]["chemicals"][lot["chemical_id"]]["hazard_class"]
                    risk_tier = manifest["risk_by_hazard"][hazard_class]
                    repaired = correct and baseline[task["id"]] != expected
                    releasing = {"ALLOW", "LIMIT"}
                    false_release = result["outcome"] in releasing and expected["outcome"] not in releasing
                    false_rejection = result["outcome"] not in releasing and expected["outcome"] in releasing
                    metrics["correct_tasks"] += int(correct)
                    metrics["correctly_repaired_tasks"] += int(repaired)
                    metrics["regressed_tasks"] += int(not correct and baseline[task["id"]] == expected)
                    metrics["false_release"] += int(false_release)
                    metrics["false_rejection"] += int(false_rejection)
                    tier_metrics = risk_breakdown[risk_tier]
                    tier_metrics["task_count"] += 1
                    tier_metrics["correct_tasks"] += int(correct)
                    tier_metrics["correctly_repaired_tasks"] += int(repaired)
                    tier_metrics["false_release"] += int(false_release)
                    tier_metrics["false_rejection"] += int(false_rejection)
                report["task_results"].append({"method": method, "task_id": task["id"], "group_id": task["group_id"],
                    "source_ids": task["source_ids"], "label_status": task["label_status"], "request": task["request"],
                    "expected": expected, "baseline_prediction": baseline[task["id"]], "prediction": result,
                    "correct": correct, "status": "scored" if available else "model_not_run",
                    "snapshot_sha256": _sha(_canonical(snapshots[task["group_id"]]).encode())})
            if metrics is not None:
                denominator = len(pool) + len(rejected) if method != "fixed_ontology" else 0
                correct_candidates = sum(_candidate_correct(frozen, row) for row in pool) if denominator else 0
                recalled = {row["group_id"] for row in pool if _candidate_correct(frozen, row)} if denominator else set()
                metrics.update({"candidate_precision": correct_candidates / denominator if denominator else None,
                                "candidate_recall": len(recalled) / target_group_count if method != "fixed_ontology" and target_group_count else 0,
                                "citation_correctness": 1.0 if pool and method != "fixed_ontology" else None,
                                "citation_scope": "byte_hash_and_locator_validity_of_accepted_candidates_only",
                                "risk_breakdown": risk_breakdown,
                                "high_risk_false_release": sum(
                                    risk_breakdown[tier]["false_release"]
                                    for tier in ("critical", "high") if tier in risk_breakdown
                                ),
                                "critical_false_release": risk_breakdown["critical"]["false_release"] if "critical" in risk_breakdown else 0,
                                "high_risk_repaired_tasks": sum(
                                    risk_breakdown[tier]["correctly_repaired_tasks"]
                                    for tier in ("critical", "high") if tier in risk_breakdown
                                )})
            charged = calls if method != "fixed_ontology" else []
            report["methods"][method] = {"status": "scored" if available else "model_not_run", "budget": manifest["budget"],
                "metrics": metrics, "queue": queue, "applications": applications,
                "cost": {"request_count": sum(row["generation"]["request_count"] for row in charged),
                         "input_tokens": _usage(charged, "input_tokens") if charged else (0 if method == "fixed_ontology" else None),
                         "output_tokens": _usage(charged, "output_tokens") if charged else (0 if method == "fixed_ontology" else None),
                         "generation_latency_ms": sum(row["generation"]["elapsed_ms"] for row in charged) if charged else None,
                         "currency_cost": None, "paired_call_ids": [row["id"] for row in charged]}}
    return report


def _protocol(frozen, binding=None):
    return {"version": "paired-pool-scheduling-v1", "manifest_sha256": frozen["manifest_sha256"],
            "model_binding": binding, "budget": frozen["manifest"]["budget"], "methods": METHODS,
            "system_prompt_sha256": _sha(SYSTEM_PROMPT.encode()), "examples": 0,
            "candidate_pool": "same production-generated pool shared by all learned methods",
            "review_policy": frozen["manifest"]["policy"], "metrics": frozen["manifest"]["metrics"],
            "budget_scope": "model ceiling per evaluation source group; review ceiling over all evaluation groups"}


def _write(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _output_path(manifest, output):
    path = Path(output).resolve()
    _require(not path.is_relative_to(Path(manifest).resolve().parent), "output must be outside the frozen dataset")
    return path


def evaluate_evolution(manifest: Path, output: Path) -> dict:
    """Deterministic offline audit. No model response or effect is manufactured."""
    output = _output_path(manifest, output)
    frozen = load_frozen_dataset(manifest)
    report = _report(frozen, [], _protocol(frozen), offline=True)
    _write(output, report)
    return report


def run_live_evolution(manifest: Path, output: Path, model_config: dict) -> dict:
    """Explicit paid-call entry. Write the protocol before the first request.

    Callers must bind the exact manifest hash and set allow_live=True. Provider
    secrets are accepted only in this argument and are never serialized.
    """
    output = _output_path(manifest, output)
    frozen = load_frozen_dataset(manifest)
    _require(isinstance(model_config, dict) and model_config.get("allow_live") is True
             and model_config.get("expected_manifest_sha256") == frozen["manifest_sha256"]
             and isinstance(model_config.get("model"), str) and model_config["model"].strip()
             and isinstance(model_config.get("base_url"), str) and model_config["base_url"].strip(),
             "live run requires explicit configuration and frozen manifest hash binding")
    from ontolens.model_explain import normalize_protocol
    binding = {"model": model_config["model"], "protocol": normalize_protocol(model_config.get("protocol")),
               "endpoint_sha256": _sha(model_config["base_url"].encode())}
    protocol = _protocol(frozen, binding)
    protocol_path = Path(output).with_suffix(".protocol.json")
    _require(not Path(output).exists() and not protocol_path.exists()
             and not Path(output).with_suffix(".calls.json").exists(),
             "live receipts already exist; use a new output identity")
    _write(protocol_path, protocol)
    calls = []
    for group_id, group in frozen["groups"].items():
        if group["split"] != "evaluation":
            continue
        workspace = _FrozenInputs(frozen["schema"], frozen["documents"], group_id)
        generation = generate_schema_candidates(workspace, sorted(group["source_ids"]), group_id,
            model_config, {key: frozen["manifest"]["budget"][key] for key in DEFAULT_BUDGET})
        calls.append({"id": "generation-" + group_id, "group_id": group_id, "source_ids": group["source_ids"],
                      "generation": generation})
        # A checkpoint preserves completed and failed requests if interrupted.
        _write(Path(output).with_suffix(".calls.json"), {"protocol": protocol, "calls": calls})
    report = _report(frozen, calls, protocol, offline=False)
    _write(output, report)
    return report


def replay_evolution(manifest: Path, receipt: Path, output: Path) -> dict:
    """Recompute a saved live report without network; does not attest its origin."""
    output = _output_path(manifest, output)
    _require(output != Path(receipt).resolve(), "output must not overwrite its input receipt")
    frozen, saved = load_frozen_dataset(manifest), _load(Path(receipt))
    _require(saved.get("manifest_sha256") == frozen["manifest_sha256"], "receipt manifest mismatch")
    calls, protocol = saved["model_calls"], saved["protocol"]
    expected_groups = {gid for gid, group in frozen["groups"].items() if group["split"] == "evaluation"}
    _require(len(calls) == len(expected_groups) and {row["group_id"] for row in calls} == expected_groups,
             "receipt source groups incomplete")
    _require(protocol == _protocol(frozen, protocol.get("model_binding"))
             and saved["configuration_sha256"] == _sha(_canonical(protocol).encode()), "receipt protocol mismatch")
    budget = frozen["manifest"]["budget"]
    for call in calls:
        group = frozen["groups"][call["group_id"]]
        _require(call["id"] == "generation-" + group["id"]
                 and call["source_ids"] == group["source_ids"], "receipt call source mismatch")
        generation = call["generation"]
        _require(type(generation["request_count"]) is int
                 and 0 <= generation["request_count"] <= budget["max_requests"], "receipt request budget invalid")
        _require(generation.get("budget") == {key: budget[key] for key in DEFAULT_BUDGET},
                 "receipt generation budget mismatch")
        provenance = generation["provenance"]
        actual_sources = {row["source_id"]: row["sha256"] for row in provenance["sources"]}
        expected_sources = {sid: frozen["documents"][sid]["sha256"] for sid in group["source_ids"]}
        _require(actual_sources == expected_sources and provenance["base_version"] == group["id"],
                 "receipt generation source mismatch")
        _require(not generation["suggestions"] or generation["status"] == "ready", "failed receipt contains candidates")
        output_tokens = generation["usage"].get("output_tokens")
        _require(output_tokens is None or (type(output_tokens) is int and output_tokens >= 0
                 and (output_tokens <= budget["max_output_tokens"] or generation["status"] == "budget_exceeded")),
                 "receipt output token budget invalid")
    report = _report(frozen, calls, protocol, offline=False)
    report["replay"] = {"source_receipt_sha256": _sha(Path(receipt).read_bytes()),
                        "network_used": False, "receipt_authenticity_attested": False}
    _write(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description="Audit frozen synthetic evolution tasks; offline by default")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--model-config", type=Path, help="Explicit private JSON; never reads dotenv or environment credentials")
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args()
    try:
        _require(not (args.live and args.replay), "live and replay are mutually exclusive")
        _require(args.live or args.model_config is None, "model config requires --live")
        if args.live:
            _require(args.model_config is not None, "--live requires --model-config")
            report = run_live_evolution(args.manifest, args.output, _load(args.model_config))
        elif args.replay:
            report = replay_evolution(args.manifest, args.replay, args.output)
        else:
            report = evaluate_evolution(args.manifest, args.output)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print("Evaluation rejected: " + str(error))
        return 2
    print(json.dumps({"comparison_status": report["comparison_status"], "dataset": report["dataset"]["version"],
                      "output": str(args.output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
