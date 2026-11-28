import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ontolens.access import authorize
from ontolens.decision_models import DecisionModelService
from ontolens.web import create_app
from tests.test_decision_models import structured

ROOT = Path(__file__).resolve().parents[1]


def test_neutral_endpoint_uses_selected_model_and_legacy_endpoint_stays_explicit(structured, monkeypatch, tmp_path):
    calls = []
    def handle(request):
        calls.append(request)
        state = json.loads(json.loads(request.content)["input"][1]["content"][0]["text"])
        rows = [{"index": p["index"], "support_score": 0.6, "contradiction_score": 0} for p in state["passages"]]
        return httpx.Response(200, json={"output_text": json.dumps({"scores": rows}), "model": "fixture-structured-model"})
    monkeypatch.setattr("ontolens.workspace.DecisionModelService", lambda provider=None, **kwargs:
                        DecisionModelService(provider=provider, transport=httpx.MockTransport(handle)))
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    app = create_app(ROOT, tmp_path / "model-http.sqlite3", seed_demo=True)
    with TestClient(app) as client:
        state = client.get("/api/status").json()
        assert state["decision_model"]["provider"] == "structured"
        request = {"query": "FLAMMABLE", "limit": 2, "live": True}
        assert client.post("/api/evidence/review", json=request).status_code == 403
        client.headers["X-OntoLens-Token"] = state["csrf_token"]
        result = client.post("/api/evidence/review", json=request)
        assert result.status_code == 200, result.text
        assert result.json()["provider"] == "structured" and result.json()["status"] == "ready"
        assert len(calls) == 1
        assert client.get("/api/status").json()["active_id"] == state["active_id"]
        legacy = client.post("/api/evidence/jev", json=request)
        assert legacy.json()["provider"] == "jev" and legacy.json()["request_count"] == 0
        assert len(calls) == 1
        assert client.post("/api/evidence/review", json={**request, "base_url": "https://injected.invalid"}).status_code == 422


@pytest.mark.parametrize("role,expected", [("admin", True), ("operator", True), ("reviewer", True), ("viewer", False)])
def test_neutral_endpoint_keeps_review_role_permissions(role, expected):
    assert authorize(role, "/api/evidence/review", "POST") is expected


def test_named_jev_probe_does_not_use_selected_generic_provider(structured, monkeypatch, tmp_path, capsys):
    import scripts.verify_jev as probe
    from ontolens.workspace import Workspace
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "Workspace", lambda root, database: Workspace(ROOT, database))
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr("sys.argv", ["verify_jev", "--task", "citation_review", "--database", str(tmp_path / "cli.sqlite3")])
    assert probe.main() == 0
    result = json.loads(capsys.readouterr().out)["result"]
    assert result["provider"] == "jev" and result["request_count"] == 0
