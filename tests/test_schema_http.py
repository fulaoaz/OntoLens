"""HTTP schema boundaries with disposable sources and an in-memory provider."""
from contextlib import contextmanager
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from ontolens.access import update_account
from ontolens.web import create_app
from tests.schema_fixtures import import_policy, training_csv

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "SCHEMA-HTTP-FIXTURE-only-4892"
PATHS = ("/api/schema-candidates", "/api/training-fact-candidates", "/api/schema-suggestions")


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("ONTOLENS_", "TYPESAFE_", "MODEL_", "NEXENT_", "OPENAI_", "ANTHROPIC_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ONTOLENS_LOAD_ENV", "false")

    def no_external_request(*args, **kwargs):
        pytest.fail("schema HTTP tests must not contact an external provider")

    monkeypatch.setattr(httpx.Client, "stream", no_external_request)


@pytest.fixture
def app_factory(tmp_path, monkeypatch):
    def factory(auth=False):
        if auth:
            accounts = tmp_path / "accounts.json"
            for role in ("admin", "operator", "reviewer", "viewer"):
                update_account(accounts, role, role=role, password=PASSWORD, create=True)
            monkeypatch.setenv("ONTOLENS_AUTH_FILE", str(accounts))
            monkeypatch.setenv("ONTOLENS_SESSION_DB", str(tmp_path / "access.sqlite3"))
        return create_app(ROOT, tmp_path / "schema-http.sqlite3", seed_demo=True)
    return factory


def headers(client, role=None):
    response = (client.post("/api/auth/login", json={"username": role, "password": PASSWORD})
                if role else client.get("/api/status"))
    assert response.status_code == 200, response.text
    return {"x-ontolens-token": response.json()["csrf_token"]}


def proposal(workspace):
    source, delta = import_policy(workspace, allow=True)
    return source, {"parent_id": workspace.active_id(), "label": "合成培训前置条件",
                    "note": "TEST human-edited schema", "delta": delta}


def test_schema_candidate_requires_csrf_then_explicit_human_review(app_factory):
    app = app_factory()
    workspace = app.state.workspace
    _, payload = proposal(workspace)
    original = workspace.active_id()
    with TestClient(app) as client:
        token = headers(client)
        assert client.post(PATHS[0], json=payload).status_code == 403
        assert client.post(PATHS[0], headers={**token, "origin": "https://other.invalid"},
                           json=payload).status_code == 403
        created = client.post(PATHS[0], headers=token, json=payload)
        assert created.status_code == 201, created.text
        assert "snapshot" not in created.json()
        candidate_id = created.json()["id"]
        assert workspace.active_id() == original
        assert client.get(f"/api/candidates/{candidate_id}/preview").status_code == 200
        switch = {"expected_active": original, "note": "TEST checked", "confirm_demo": True}
        rejected = client.post(f"/api/candidates/{candidate_id}/publish", headers=token, json=switch)
        assert rejected.status_code == 422, rejected.text
        assert workspace.active_id() == original
        published = client.post(f"/api/candidates/{candidate_id}/publish", headers=token,
                                json={**switch, "confirm_schema": True})
        assert published.status_code == 200, published.text
        assert "snapshot" not in published.json()
        active = client.get("/api/ontology").json()
        historical = client.get("/api/ontology", params={"version_id": original}).json()
        assert any(row["identifier"] == "TrainingRecord" for row in active["types"])
        assert not any(row["identifier"] == "TrainingRecord" for row in historical["types"])


def test_training_fact_candidate_uses_shared_review_gate(app_factory):
    app = app_factory()
    workspace = app.state.workspace
    _, payload = proposal(workspace)
    with TestClient(app) as client:
        token = headers(client)
        schema = client.post(PATHS[0], headers=token, json=payload)
        assert schema.status_code == 201, schema.text
        published = client.post(f"/api/candidates/{schema.json()['id']}/publish", headers=token,
                                json={"expected_active": workspace.active_id(), "note": "TEST review",
                                      "confirm_demo": True, "confirm_schema": True})
        assert published.status_code == 200, published.text
        source = training_csv(workspace)
        parent = workspace.active_id()
        created = client.post(PATHS[1], headers=token,
                              json={"source_id": source["id"], "parent_id": parent, "note": "TEST facts"})
        assert created.status_code == 201, created.text
        assert "snapshot" not in created.json()
        url = f"/api/candidates/{created.json()['id']}/publish"
        switch = {"expected_active": parent, "note": "TEST review", "confirm_demo": True}
        assert client.post(url, headers=token, json=switch).status_code == 422
        assert workspace.active_id() == parent
        result = client.post(url, headers=token, json={**switch, "confirm_schema": True})
        assert result.status_code == 200, result.text
        assert len(workspace.version()["snapshot"]["training_records"]) == 1


@pytest.mark.parametrize("role", ["admin", "operator", "reviewer", "viewer"])
def test_new_routes_require_authenticated_role_and_publish_stays_admin_only(app_factory, role):
    app = app_factory(auth=True)
    workspace = app.state.workspace
    source, payload = proposal(workspace)
    with TestClient(app) as client:
        assert client.post(PATHS[0], json=payload).status_code == 401
        token = headers(client, role)
        permitted = role in {"admin", "operator"}
        response = client.post(PATHS[0], headers=token, json=payload)
        assert response.status_code == (201 if permitted else 403), response.text
        suggestions = client.post(PATHS[2], headers=token,
                                  json={"parent_id": workspace.active_id(), "source_ids": [source["id"]], "live": True})
        assert suggestions.status_code == (200 if permitted else 403), suggestions.text
        # Invalid fields reach validation only for an authorized proposal role.
        training = client.post(PATHS[1], headers=token, json={})
        assert training.status_code == (422 if permitted else 403), training.text
        if role != "admin":
            assert client.post("/api/candidates/unused/publish", headers=token,
                               json={"expected_active": workspace.active_id(), "note": "TEST",
                                     "confirm_demo": True, "confirm_schema": True}).status_code == 403


@pytest.mark.parametrize("changes", [
    {}, {"live": False}, {"live": "true"}, {"live": True, "base_url": "https://user.invalid"},
    {"live": True, "model_config": {"base_url": "https://user.invalid"}},
    {"live": True, "budget": {"max_requests": 999}},
    {"live": True, "source_ids": ["source"] * 9},
])
def test_generation_requires_explicit_live_and_refuses_user_provider_configuration(app_factory, changes):
    app = app_factory()
    workspace = app.state.workspace
    source, _ = proposal(workspace)
    payload = {"parent_id": workspace.active_id(), "source_ids": [source["id"]], **changes}
    with TestClient(app) as client:
        result = client.post(PATHS[2], headers=headers(client), json=payload)
        assert result.status_code == 422, result.text
        assert workspace.candidates() == []


@pytest.mark.parametrize("kind,allow", [("private", False), ("public", False)])
def test_unpermitted_source_never_reaches_provider(app_factory, monkeypatch, kind, allow):
    monkeypatch.setenv("ONTOLENS_MODEL_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("ONTOLENS_MODEL_NAME", "fixture-model")
    app = app_factory()
    source, _ = import_policy(app.state.workspace, kind=kind, allow=allow)
    with TestClient(app) as client:
        result = client.post(PATHS[2], headers=headers(client),
                             json={"parent_id": app.state.workspace.active_id(),
                                   "source_ids": [source["id"]], "live": True})
        assert result.status_code == 200, result.text
        report = result.json()
        assert report["status"] == "rejected"
        assert report["provenance"]["source_text_sent"] is False
        assert report["request_count"] == 0 and report["suggestions"] == []


def test_generation_without_configuration_reports_unavailable(app_factory):
    app = app_factory()
    source, _ = proposal(app.state.workspace)
    with TestClient(app) as client:
        result = client.post(PATHS[2], headers=headers(client),
                             json={"parent_id": app.state.workspace.active_id(),
                                   "source_ids": [source["id"]], "live": True})
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "unavailable"
        assert result.json()["request_count"] == 0


def test_generation_returns_safe_review_only_report_using_server_configuration(app_factory, monkeypatch):
    monkeypatch.setenv("ONTOLENS_MODEL_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("ONTOLENS_MODEL_NAME", "fixture-model")
    monkeypatch.setenv("ONTOLENS_MODEL_API_KEY", "fixture-secret")
    app = app_factory()
    workspace = app.state.workspace
    source, payload = proposal(workspace)
    calls = []

    @contextmanager
    def provider(self, method, url, **kwargs):
        calls.append({"url": url, "method": method, **kwargs})
        yield httpx.Response(200, request=httpx.Request(method, url),
                             json={"choices": [{"message": {"content": json.dumps({"suggestions": [payload["delta"]]})}}],
                                   "usage": {"prompt_tokens": 100, "completion_tokens": 200}})

    monkeypatch.setattr(httpx.Client, "stream", provider)
    original = workspace.active_id()
    with TestClient(app) as client:
        response = client.post(PATHS[2], headers=headers(client),
                               json={"parent_id": original, "source_ids": [source["id"]], "live": True})
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["status"] == "ready" and len(report["suggestions"]) == 1
        assert report["usage"]["output_tokens"] == 200
        assert report["provenance"]["source_text_sent"] is True
        assert "fixture-secret" not in response.text
        assert workspace.active_id() == original and workspace.candidates() == []
        assert calls[0]["url"] == "https://fixture.invalid/v1/chat/completions"
        body = calls[0]["json"]
        assert body["model"] == "fixture-model" and body["max_tokens"] == 1600
        assert "tools" not in body and "tool_choice" not in body


@pytest.mark.parametrize("scenario,expected", [
    ("unsupported_operation", "invalid"), ("invalid_json", "failed"), ("excess_tokens", "budget_exceeded"),
])
def test_generation_preserves_failure_status_without_publishing(app_factory, monkeypatch, scenario, expected):
    monkeypatch.setenv("ONTOLENS_MODEL_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("ONTOLENS_MODEL_NAME", "fixture-model")
    app = app_factory()
    workspace = app.state.workspace
    source, payload = proposal(workspace)
    original = workspace.active_id()
    if scenario == "unsupported_operation":
        payload["delta"]["operations"][0]["op"] = "execute_code"
    content = ("provider private diagnostic is not JSON" if scenario == "invalid_json"
               else json.dumps({"suggestions": [payload["delta"]]}))

    @contextmanager
    def provider(self, method, url, **kwargs):
        yield httpx.Response(200, request=httpx.Request(method, url),
                             json={"choices": [{"message": {"content": content}}],
                                   "usage": {"completion_tokens": 1601 if scenario == "excess_tokens" else 200}})

    monkeypatch.setattr(httpx.Client, "stream", provider)
    with TestClient(app) as client:
        response = client.post(PATHS[2], headers=headers(client),
                               json={"parent_id": original, "source_ids": [source["id"]], "live": True})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == expected
        assert response.json()["suggestions"] == []
        assert "provider private diagnostic" not in response.text
        assert workspace.active_id() == original and workspace.candidates() == []


def test_unknown_ontology_version_is_not_silently_replaced_by_active(app_factory):
    with TestClient(app_factory()) as client:
        assert client.get("/api/ontology", params={"version_id": "missing"}).status_code == 404
