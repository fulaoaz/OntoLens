"""Deterministic review scheduling from impact metadata, never decision labels."""
from __future__ import annotations

import copy
import hashlib
import json


DEFAULT_POLICY = {"version": "risk-impact-gap-id-v1", "risk_order": ["critical", "high", "medium", "low"]}


def _identifiers(value):
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError("impact identifiers must be a list of nonempty strings")
    return set(value)


def rank_review_queue(candidates: list[dict], impact: dict, policy: dict) -> list[dict]:
    """Rank by risk, distinct affected requests, distinct gaps, then stable ID.

    Candidates contain only ``id``, ``risk_tier`` and optional ``kind`` and
    ``source_refs``. Impact rows contain only ``affected_request_ids`` and
    ``evidence_gap_ids``. The narrow allowlist intentionally rejects labels,
    decisions and opaque caller metadata. Inputs are never modified.
    """
    if (not isinstance(candidates, list) or not isinstance(impact, dict)
            or not isinstance(policy, dict) or set(policy) - DEFAULT_POLICY.keys()):
        raise ValueError("invalid ranking input")
    effective = {**copy.deepcopy(DEFAULT_POLICY), **copy.deepcopy(policy)}
    order = effective["risk_order"]
    if (not isinstance(effective["version"], str) or not effective["version"].strip()
            or not isinstance(order, list) or not order
            or any(not isinstance(tier, str) or not tier.strip() for tier in order)
            or len(set(order)) != len(order)):
        raise ValueError("invalid ranking policy")
    configuration_hash = hashlib.sha256(json.dumps(effective, sort_keys=True, separators=(",", ":"),
                                                  ensure_ascii=False).encode()).hexdigest()
    rows, seen = [], set()
    for candidate in candidates:
        if (not isinstance(candidate, dict) or not {"id", "risk_tier"} <= candidate.keys()
                or set(candidate) - {"id", "risk_tier", "kind", "source_refs"}):
            raise ValueError("candidate must contain label-free ranking metadata only")
        identifier, tier = candidate["id"], candidate["risk_tier"]
        if not isinstance(identifier, str) or not identifier.strip() or identifier in seen or tier not in order:
            raise ValueError("duplicate identity or unknown risk tier")
        if "kind" in candidate and not isinstance(candidate["kind"], str):
            raise ValueError("invalid candidate kind")
        if "source_refs" in candidate:
            refs = candidate["source_refs"]
            if (not isinstance(refs, list) or any(not isinstance(ref, dict)
                    or set(ref) != {"source_id", "locator", "sha256"}
                    or any(not isinstance(value, str) or not value for value in ref.values()) for ref in refs)):
                raise ValueError("invalid source references")
        seen.add(identifier)
        row = impact.get(identifier)
        if not isinstance(row, dict) or set(row) - {"affected_request_ids", "evidence_gap_ids"}:
            raise ValueError("missing or invalid label-free impact metadata")
        affected = len(_identifiers(row.get("affected_request_ids", [])))
        gaps = len(_identifiers(row.get("evidence_gap_ids", [])))
        result = copy.deepcopy(candidate)
        result["priority"] = {"risk_tier": tier, "affected_request_count": affected,
                              "evidence_gap_count": gaps, "configuration_sha256": configuration_hash,
                              "reason": "risk_tier > affected_requests(desc) > evidence_gaps(desc) > id(asc)"}
        rows.append((order.index(tier), -affected, -gaps, identifier, result))
    if set(impact) != seen:
        raise ValueError("impact identities differ from candidate identities")
    return [{**row[-1], "priority": {**row[-1]["priority"], "position": index}}
            for index, row in enumerate(sorted(rows, key=lambda row: row[:4]), 1)]
