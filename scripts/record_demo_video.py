"""Record a 1280x720 offline synthetic walkthrough video of the OntoLens workbench.

No external credentials or live model calls are used (ONTOLENS_LOAD_ENV=false).
Outputs a non-empty .webm (and .mp4 if ffmpeg is on PATH) under .runtime/demo-video/.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ontolens.export_verification import verify_evidence_export_file  # noqa: E402


def _has_local_ocr() -> bool:
    try:
        from PIL import Image  # noqa: F401
        import rapidocr  # noqa: F401
        return True
    except ImportError:
        return False


def _free_loopback_port() -> int:
    for _ in range(128):
        with socket.socket() as listener:
            try:
                listener.bind(("127.0.0.1", 12000 + secrets.randbelow(48000)))
            except OSError:
                continue
            return listener.getsockname()[1]
    raise RuntimeError("Unable to allocate a free loopback port")


def _clean_env(db_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(("ONTOLENS_", "TYPESAFE_", "MODEL_", "NEXENT_", "OPENAI_", "ANTHROPIC_")):
            env.pop(key)
    env.update({
        "ONTOLENS_ROOT": str(ROOT),
        "ONTOLENS_DB": str(db_path),
        "ONTOLENS_WORKSPACE_MODE": "synthetic",
        "ONTOLENS_LOAD_ENV": "false",
        "PYTHONPATH": f"{SRC_DIR}{os.pathsep}{ROOT}",
        "PYTHONIOENCODING": "utf-8",
    })
    return env


def _wait_ready(url: str, server: subprocess.Popen[str]) -> None:
    with httpx.Client(trust_env=False, timeout=1.0) as client:
        for _ in range(100):
            try:
                if client.get(url + "/api/status").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if server.poll() is not None:
                raise RuntimeError("Temporary workbench server exited unexpectedly")
            time.sleep(0.2)
    raise RuntimeError("Temporary workbench server did not become ready in time")


def record_demo(output_dir: Path | None = None) -> dict:
    output_dir = (output_dir or (ROOT / ".runtime" / "demo-video")).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    port = _free_loopback_port()
    url = f"http://127.0.0.1:{port}"
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    ocr_enabled = _has_local_ocr()

    with tempfile.TemporaryDirectory(prefix="ontolens-demo-video-") as tmp:
        tmp_path = Path(tmp)
        raw_video_dir = tmp_path / "raw-video"
        raw_video_dir.mkdir(parents=True, exist_ok=True)
        db_path = tmp_path / "demo.sqlite3"
        server_log = tmp_path / "server.log"
        env = _clean_env(db_path)

        with server_log.open("w", encoding="utf-8") as log_handle:
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "ontolens.web:create_app",
                    "--factory",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=ROOT,
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
            try:
                _wait_ready(url, server)
                browsers_path = ROOT / ".runtime/playwright-browsers"
                if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ and browsers_path.is_dir():
                    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_path)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 720},
                        record_video_dir=str(raw_video_dir),
                        record_video_size={"width": 1280, "height": 720},
                        accept_downloads=True,
                    )
                    page = context.new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))

                    # 1. Dashboard
                    page.goto(url, wait_until="networkidle")
                    expect(page.locator("#active-version")).to_have_text("demo-initial")
                    page.wait_for_timeout(500)

                    # 2. ALLOW check + source citation
                    page.locator('[data-preset="allow"]').click()
                    page.locator("#as-of").fill("2026-09-23")
                    page.get_by_role("button", name="核验并记录证据").click()
                    expect(page.locator("#decision-action")).to_have_text("允许领用")
                    page.wait_for_timeout(500)
                    page.locator("#evidence-chain .source-link").first.click()
                    expect(page.locator("#source-dialog")).to_be_visible()
                    expect(page.locator("#dialog-chunks")).to_contain_text("FLAMMABLE")
                    page.wait_for_timeout(600)
                    page.locator("#close-dialog").click()
                    expect(page.locator("#source-dialog")).not_to_be_visible()

                    # 3. OCR / asset view (plus synthetic training policy source for step 4)
                    page.locator('[data-view="sources"]').click()
                    expect(page.locator("#view-sources")).to_be_visible()
                    policy_bytes = (
                        "合成制度：人员领用易燃类别前须有覆盖类别且仍有效的培训完成记录。\n".encode("utf-8")
                    )
                    page.locator("#source-file").set_input_files({
                        "name": "demo-training-policy.txt",
                        "mimeType": "text/plain",
                        "buffer": policy_bytes,
                    })
                    page.get_by_role("button", name="导入并保留来源").click()
                    expect(page.locator("#notice")).to_contain_text("已导入 demo-training-policy.txt")
                    policy_source = next(
                        doc for doc in page.request.get(url + "/api/documents").json()
                        if doc["title"] == "demo-training-policy.txt"
                    )

                    page.locator("#source-file").set_input_files(str(ROOT / "data/demo/synthetic-asset-label.png"))
                    if ocr_enabled:
                        page.locator("#source-ocr").check()
                    else:
                        page.locator("#transcript").fill(
                            "批次 ID：lot_eth\n资产类别：FLAMMABLE\n来源：演示图片\n人工摘录，未使用 OCR。"
                        )
                    page.get_by_role("button", name="导入并保留来源").click()
                    expect(page.locator("#notice")).to_contain_text(
                        "已导入 synthetic-asset-label.png",
                        timeout=45000 if ocr_enabled else 10000,
                    )
                    image_card = page.locator("#source-list .list-card").filter(has_text="synthetic-asset-label.png")
                    image_card.get_by_role("button", name="查看原文").click()
                    expect(page.locator("#source-dialog")).to_be_visible()
                    expect(page.locator("#dialog-image")).to_be_visible()
                    page.wait_for_timeout(600)
                    page.locator("#close-dialog").click()
                    image_card.get_by_role("button", name="识别资产").click()
                    expect(page.locator("#source-dialog")).to_be_visible()
                    expect(page.locator("#dialog-chunks")).to_contain_text("FLAMMABLE")
                    page.wait_for_timeout(600)
                    page.locator("#close-dialog").click()

                    # 4. Schema candidate preview
                    page.locator('[data-view="versions"]').click()
                    expect(page.locator("#view-versions")).to_be_visible()
                    page.locator("#schema-evolution-details summary").first.click()
                    delta = {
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
                            {"op": "add_constraint", "identifier": "valid_training_required",
                             "kind": "requires_valid_training", "record_type": "TrainingRecord",
                             "person_relation": "completed_training", "class_relation": "covers_class",
                             "valid_from_property": "training_valid_from", "valid_until_property": "training_valid_until",
                             "hazard_classes": ["FLAMMABLE"], "valid_from": "2026-01-01", "valid_until": "2026-12-31"},
                        ],
                        "evidence_refs": [
                            {"source_id": policy_source["id"], "locator": "L1", "sha256": policy_source["sha256"]}
                        ],
                        "alignment": {
                            "authority": "SYNTHETIC DEVELOPMENT POLICY",
                            "document_version": "demo-1",
                            "clause_locator": "L1",
                            "local_element": "valid_training_required",
                            "mapping_kind": "prerequisite_only",
                            "scope": "合成研发实验室",
                            "review_status": "proposed",
                        },
                    }
                    page.locator("#schema-label").fill("合成易燃品培训前置条件")
                    page.locator("#schema-note").fill("演示受约束本体增量候选与影响预览")
                    page.locator("#schema-delta").fill(json.dumps(delta, ensure_ascii=False, indent=2))
                    page.locator("#schema-candidate-submit").click()
                    expect(page.locator("#impact-result")).to_be_visible()
                    expect(page.locator("#impact-result")).to_contain_text("影响预览")
                    page.wait_for_timeout(700)

                    # 5. Version history
                    page.locator("#version-list").scroll_into_view_if_needed()
                    expect(page.locator("#version-list")).to_contain_text("demo-initial")
                    page.locator("#version-list").get_by_role("button", name="查看冻结本体").first.click()
                    page.wait_for_timeout(500)

                    # 6. Evidence export
                    page.locator('[data-view="check"]').click()
                    expect(page.locator("#export-link")).to_be_visible()
                    with page.expect_download() as download_info:
                        page.locator("#export-link").click()
                    export_path = tmp_path / "exported-evidence.json"
                    download_info.value.save_as(str(export_path))
                    verification = verify_evidence_export_file(export_path)
                    if not verification.get("passed"):
                        raise RuntimeError(f"Export verification failed: {verification}")
                    page.wait_for_timeout(500)

                    assert not errors, f"Browser page errors observed: {errors}"
                    video_handle = page.video
                    context.close()
                    browser.close()
                    recorded_path = Path(video_handle.path())
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)

        webm_target = output_dir / "ontolens-demo.webm"
        shutil.copyfile(recorded_path, webm_target)
        final_path = webm_target
        transcoded_mp4 = None

        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            mp4_target = output_dir / "ontolens-demo.mp4"
            result = subprocess.run(
                [ffmpeg, "-y", "-i", str(webm_target), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4_target)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode == 0 and mp4_target.is_file() and mp4_target.stat().st_size > 0:
                transcoded_mp4 = mp4_target
                final_path = mp4_target

    payload = final_path.read_bytes()
    return {
        "status": "passed",
        "video_path": str(final_path),
        "webm_path": str(webm_target),
        "mp4_path": str(transcoded_mp4) if transcoded_mp4 else None,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "ocr_engine_used": ocr_enabled,
        "export_verified": True,
    }


def main() -> int:
    result = record_demo()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
