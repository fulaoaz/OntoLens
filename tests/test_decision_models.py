import copy
import json

import httpx
import pytest

from ontolens.decision_models import DecisionModelService


def candidates():
    return [{"source_id": "source-a", "id": "source-a", "locator": "L1", "sha256": "a" * 64,
             "title": "Synthetic evidence", "text": "The synthetic record covers FLAMMABLE.",
             "kind": "synthetic", "external_model_allowed": True},
            {"source_id": "source-b", "id": "source-b", "locator": "L2", "sha256": "b" * 64,
             "title": "Synthetic unrelated text", "text": "Unrelated maintenance schedule.",
             "kind": "synthetic", "external_model_allowed": True}]


@pytest.fixture
def structured(monkeypatch):
    monkeypatch.setenv("ONTOLENS_DECISION_PROVIDER", "structured")
    monkeypatch.setenv("ONTOLENS_DECISION_BASE_URL", "https://model.invalid/v1")
    monkeypatch.setenv("ONTOLENS_DECISION_MODEL", "fixture-structured-model")
    monkeypatch.setenv("ONTOLENS_DECISION_API_KEY", "fixture-token")
    monkeypatch.setenv("ONTOLENS_DECISION_PROTOCOL", "responses")


def response(scores, *, tokens=80):
    return httpx.Response(200, json={"model": "fixture-resolved", "output_text": json.dumps({"scores": scores}),
                                    "usage": {"input_tokens": 120, "output_tokens": tokens}})


def scores():
    return [{"index": 0, "support_score": 0.9, "contradiction_score": 0.0},
            {"index": 1, "support_score": 0.1, "contradiction_score": 0.0}]


def test_structured_model_is_readonly_and_scores_are_not_probabilities(structured):
    original = candidates()
    before = copy.deepcopy(original)

    def handle(request):
        body = json.loads(request.content)
        assert body["model"] == "fixture-structured-model"
        assert body["max_output_tokens"] <= 1600
        return response(scores())

    result = DecisionModelService(transport=httpx.MockTransport(handle)).rerank("training evidence", original, allow_live=True)
    assert result["status"] == "ready" and result["request_count"] == 1
    assert result["provider"] == "structured" and result["resolved_model"] == "fixture-resolved"
    assert result["score_kind"] == "uncalibrated_model_score"
    assert result["candidates"][0]["support_score"] == 0.9
    assert all("jev_probability" not in row for row in result["candidates"])
    assert original == before and result["review_required"] is True
    assert "fixture-token" not in json.dumps(result)


@pytest.mark.parametrize("mutation,live", [
    (lambda rows: rows[0].update(kind="private"), True),
    (lambda rows: rows[0].update(external_model_allowed=False), True),
    (lambda rows: rows[0].update(external_model_allowed=1), True),
    (lambda rows: rows[0].update(kind="unknown"), True),
    (lambda rows: None, False),
])
def test_permissions_and_live_choice_are_checked_before_request(structured, mutation, live):
    rows = candidates(); mutation(rows)
    def forbidden(request):
        pytest.fail("unapproved data was sent to a model")
    result = DecisionModelService(transport=httpx.MockTransport(forbidden)).rerank("query", rows, allow_live=live)
    assert result["request_count"] == 0 and result["fallback"] is True
    assert result["candidates"] == rows


@pytest.mark.parametrize("mutation", [
    lambda rows: rows.pop(),
    lambda rows: rows[1].update(index=0),
    lambda rows: rows[1].update(index=7),
    lambda rows: rows[0].update(support_score=float("nan")),
    lambda rows: rows[0].update(support_score=True),
    lambda rows: rows[0].update(support_score=1.1),
    lambda rows: rows[0].update(action="ALLOW"),
])
def test_invalid_answer_keeps_original_candidates(structured, mutation):
    rows = scores(); mutation(rows)
    result = DecisionModelService(transport=httpx.MockTransport(lambda request: response(rows))).rerank("query", candidates(), allow_live=True)
    assert result["status"] == "error" and result["fallback"] is True
    assert result["candidates"] == candidates()


@pytest.mark.parametrize("status", [302, 401, 500])
def test_http_failures_are_bounded_and_do_not_expose_response_body(structured, status):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://other.invalid"}, text="fixture-token provider body")
    result = DecisionModelService(transport=httpx.MockTransport(handle)).rerank("query", candidates(), allow_live=True)
    assert len(calls) == 1 and result["status"] == "error"
    assert "fixture-token" not in json.dumps(result)


@pytest.mark.parametrize("payload", [[], None, "provider-text", 42])
def test_non_object_provider_json_degrades_to_original_candidates(structured, payload):
    result = DecisionModelService(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, content=json.dumps(payload)))).rerank("query", candidates(), allow_live=True)
    assert result["status"] == "error" and result["candidates"] == candidates()
    assert result["request_count"] == 1 and result["fallback"] is True


@pytest.mark.parametrize("protocol", ["responses", "chat_completions", "messages"])
def test_structured_provider_supports_each_existing_protocol(structured, monkeypatch, protocol):
    monkeypatch.setenv("ONTOLENS_DECISION_PROTOCOL", protocol)
    answer = json.dumps({"scores": scores()})
    envelopes = {"responses": {"output_text": answer},
                 "chat_completions": {"choices": [{"message": {"content": answer}}]},
                 "messages": {"content": [{"type": "text", "text": answer}]}}
    result = DecisionModelService(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json=envelopes[protocol]))).rerank("query", candidates(), allow_live=True)
    assert result["status"] == "ready" and result["request_count"] == 1


def test_timeout_and_token_overrun_are_failures_not_partial_rankings(structured):
    def timeout(request):
        raise httpx.ReadTimeout("private provider error", request=request)
    for handler in (timeout, lambda request: response(scores(), tokens=1601)):
        result = DecisionModelService(transport=httpx.MockTransport(handler)).rerank("query", candidates(), allow_live=True)
        assert result["status"] == "error" and result["candidates"] == candidates()
        assert result["request_count"] == 1
        assert "private provider error" not in json.dumps(result)


def test_explicit_jev_adapter_reports_its_own_probability_semantics(monkeypatch):
    class FakeJev:
        def configuration(self):
            return {"model": "jev-fixture", "key_present": True, "sdk_installed": True}
        def rerank(self, query, rows, limit, **kwargs):
            return {"model": "jev-fixture", "status": "ready", "resolved_model": "jev-fixture",
                    "candidates": [{**rows[0], "jev_probability": 0.8, "jev_review_priority": "high"}],
                    "review_required": True}
    result = DecisionModelService(provider="jev", jev_factory=FakeJev).rerank("query", candidates(), allow_live=True)
    assert result["provider"] == "jev" and result["score_kind"] == "provider_support_probability"
    assert result["candidates"][0]["support_score"] == 0.8
    assert result["project_calibrated"] is False


def test_unknown_provider_never_falls_through_to_another_online_service(monkeypatch):
    service = DecisionModelService(provider="typo-provider")
    result = service.rerank("query", candidates(), allow_live=True)
    assert result["status"] == "unavailable" and result["code"] == "unsupported_provider"
    assert result["request_count"] == 0


@pytest.mark.parametrize("purpose", ["citation_review", "change_review", "relation_review"])
def test_other_review_purposes_require_synthetic_claim(structured, purpose):
    result = DecisionModelService().rerank("query", candidates(), allow_live=True, purpose=purpose)
    assert result["request_count"] == 0 and result["code"] == "claim_not_authorized"
