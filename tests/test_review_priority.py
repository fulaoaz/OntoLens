"""排序只能消费可核实影响信息，不能偷看决定标签。"""
import copy

import pytest


def test_rank_uses_risk_then_unique_impact_then_gap_then_stable_identity():
    from ontolens.review_priority import rank_review_queue

    candidates = [{"id": value, "risk_tier": risk} for value, risk in
                  [("z", "high"), ("b", "critical"), ("a", "critical"),
                   ("c", "critical"), ("d", "critical")]]
    impact = {
        "z": {"affected_request_ids": ["1", "2", "3"]},
        "a": {"affected_request_ids": ["1", "1"], "evidence_gap_ids": ["x"]},
        "b": {"affected_request_ids": ["1"], "evidence_gap_ids": ["x"]},
        "c": {"affected_request_ids": ["1"], "evidence_gap_ids": ["x", "y"]},
        "d": {"affected_request_ids": ["1", "2"]},
    }
    before = copy.deepcopy((candidates, impact))
    ranked = rank_review_queue(candidates, impact, {})
    assert [row["id"] for row in ranked] == ["d", "c", "a", "b", "z"]
    assert ranked[0]["priority"]["affected_request_count"] == 2
    assert ranked[1]["priority"]["evidence_gap_count"] == 2
    assert len(ranked[0]["priority"]["configuration_sha256"]) == 64
    assert (candidates, impact) == before
    assert rank_review_queue(list(reversed(candidates)), impact, {}) == ranked


@pytest.mark.parametrize("where", ["candidate", "impact", "policy"])
def test_rank_rejects_decision_or_gold_fields_in_every_input(where):
    from ontolens.review_priority import rank_review_queue

    candidates = [{"id": "a", "risk_tier": "low"}]
    impact = {"a": {"affected_request_ids": []}}
    policy = {}
    {"candidate": candidates[0], "impact": impact["a"], "policy": policy}[where]["decision"] = "ALLOW"
    with pytest.raises(ValueError):
        rank_review_queue(candidates, impact, policy)


@pytest.mark.parametrize("candidates,impact", [
    ([{"id": "a", "risk_tier": "unknown"}], {"a": {}}),
    ([{"id": "a", "risk_tier": "low"}] * 2, {"a": {}}),
    ([{"id": "a", "risk_tier": "low"}], {}),
    ([{"id": "a", "risk_tier": "low"}], {"a": {"affected_request_ids": "123"}}),
])
def test_rank_rejects_ambiguous_or_missing_impact(candidates, impact):
    from ontolens.review_priority import rank_review_queue

    with pytest.raises(ValueError):
        rank_review_queue(candidates, impact, {})
