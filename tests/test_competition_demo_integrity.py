"""The rehearsal must reject valid packages for the wrong observed run."""

from copy import deepcopy
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ontolens.export_verification import verify_evidence_export
from ontolens.web import create_app
from scripts.verify_competition_demo import REQUEST, run_demo


ROOT = Path(__file__).resolve().parents[1]


def changed_response(response, body):
    return httpx.Response(response.status_code, json=body, request=response.request)


class RehearsalProxy:
    """Change only the selected API boundary, keeping the real DB and verifier."""

    def __init__(self, client, case):
        self.client = client
        self.headers = client.headers
        self.case = case
        self.checks = 0
        self.first_export = None
        self.export_reads = {}
        self.valid_substitutions = []

    def post(self, path, **kwargs):
        response = self.client.post(path, **kwargs)
        if path == "/api/check":
            self.checks += 1
            body = response.json()
            if self.case.startswith("restore_") and self.checks == 3:
                if self.case == "restore_hash":
                    body["snapshot_hash"] = "e" * 64
                elif self.case == "restore_decision":
                    body["decision"]["approved_quantity"] = 99
                elif self.case == "restore_evidence":
                    body["evidence"] = []
                elif self.case == "restore_status":
                    body["status"] = "needs_review"
                elif self.case == "restore_run_id":
                    # A rollback must produce a new run, not replay a receipt.
                    body["run_id"] = self.first_run_id
                return changed_response(response, body)
            if self.checks == 1:
                self.first_run_id = body["run_id"]
            if self.case == f"{'before' if self.checks == 1 else 'after'}_snapshot_hash":
                body["snapshot_hash"] = "e" * 64
                return changed_response(response, body)
            if self.checks == 2 and self.case.startswith("after_decision_"):
                field = self.case.removeprefix("after_decision_")
                body["decision"][field] = {
                    "reason_code": "WRONG_REASON", "approved_quantity": 7,
                    "rule_version": "wrong-rule",
                }[field]
                return changed_response(response, body)
        return response

    def get(self, path, **kwargs):
        response = self.client.get(path, **kwargs)
        if not path.endswith("/export"):
            return response
        body = response.json()
        run_id = body["run"]["id"]
        self.export_reads[run_id] = self.export_reads.get(run_id, 0) + 1
        phase = "before" if body["run"]["version_id"] == "demo-initial" else "after"
        if self.case == "reuse_before_export":
            if self.first_export is None:
                self.first_export = response
            else:
                return self.first_export
        elif self.case == f"{phase}_different_run":
            other = self.client.post("/api/check", json=REQUEST)
            other.raise_for_status()
            response = self.client.get(f"/api/runs/{other.json()['run_id']}/export")
            body = response.json()
            self.valid_substitutions.append(body)
        elif self.case == f"{phase}_different_request":
            # request_id does not affect replay, so the package stays valid.
            body["run"]["request"]["request_id"] = "OTHER-REQUEST"
            self.valid_substitutions.append(body)
        elif self.case == "old_run_changed" and self.export_reads[run_id] > 1:
            body["run"]["created_at"] = "2026-01-01T00:00:00+00:00"
            self.valid_substitutions.append(body)
        return changed_response(response, body)


@pytest.fixture
def client(tmp_path):
    app = create_app(ROOT, tmp_path / "demo.sqlite3", seed_demo=True)
    with TestClient(app) as connection:
        yield connection


@pytest.mark.parametrize("case", [
    "reuse_before_export",
    "before_different_run", "after_different_run",
    "before_different_request", "after_different_request",
    "before_snapshot_hash", "after_snapshot_hash",
    "after_decision_reason_code", "after_decision_approved_quantity", "after_decision_rule_version",
    "restore_hash", "restore_decision", "restore_evidence", "restore_status", "restore_run_id",
    "old_run_changed",
])
def test_rehearsal_rejects_wrong_identity_or_changed_frozen_result(client, tmp_path, case):
    proxy = RehearsalProxy(client, case)

    with pytest.raises(RuntimeError):
        run_demo(proxy, tmp_path)

    # These negative fixtures pass the independent package check. Only binding
    # the package to the observed run can reject them.
    for bundle in proxy.valid_substitutions:
        assert verify_evidence_export(bundle)["passed"] is True


def test_rehearsal_preserves_both_frozen_runs_and_exact_rollback_result(client, tmp_path):
    proxy = RehearsalProxy(client, "normal")

    report = run_demo(proxy, tmp_path)

    assert report["passed"] is True
    before_id, after_id, restored_id = (run["run_id"] for run in report["runs"])
    assert len({before_id, after_id, restored_id}) == 3
    assert proxy.export_reads[before_id] >= 2
    assert proxy.export_reads[after_id] >= 2
    before = json.loads((tmp_path / "before.json").read_bytes())
    after = json.loads((tmp_path / "after.json").read_bytes())
    actual_runs = {run["id"]: run for run in client.get("/api/runs").json()}
    assert before["run"] == actual_runs[before_id]
    assert after["run"] == actual_runs[after_id]
    original_result = deepcopy(actual_runs[before_id]["result"])
    restored_result = deepcopy(actual_runs[restored_id]["result"])
    original_result.pop("run_id")
    restored_result.pop("run_id")
    assert original_result == restored_result
