"""Input validation must stop invalid images before OCR or source persistence."""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")
pytest.importorskip("fastapi")
Image = pytest.importorskip("PIL.Image")

from fastapi.testclient import TestClient

from ontolens.web import create_app


ROOT = Path(__file__).resolve().parents[1]


def png_bytes(size=(8, 8)):
    output = BytesIO()
    Image.new("RGB", size, "white").save(output, format="PNG")
    return output.getvalue()


def bad_crc_png():
    raw = bytearray(png_bytes())
    chunk = raw.index(b"IDAT")
    length = int.from_bytes(raw[chunk - 4:chunk], "big")
    raw[chunk + 4 + length] ^= 1
    return bytes(raw)


@pytest.mark.parametrize(
    "filename,raw,detail",
    [
        pytest.param("bad-crc.png", bad_crc_png(), "OCR 无法读取图片内容", id="png-bad-crc"),
        pytest.param("truncated.png", png_bytes()[:40], "OCR 无法读取图片内容", id="png-truncated"),
        pytest.param("truncated.jpg", b"\xff\xd8\xff\xe0", "OCR 无法读取图片内容", id="jpeg-truncated"),
        pytest.param("wrong.png", b"not a PNG", "图片格式与文件内容不符", id="wrong-signature"),
        pytest.param(
            "oversized.png", png_bytes((4001, 3000)), "OCR 图片不能超过 1200 万像素",
            id="pixel-limit",
        ),
    ],
)
def test_invalid_image_returns_400_before_engine_or_persistence(tmp_path, monkeypatch, filename, raw, detail):
    engine_calls = []

    def forbidden_engine():
        engine_calls.append(True)
        pytest.fail("invalid image started the OCR engine")

    monkeypatch.setattr("ontolens.image_ocr._engine", forbidden_engine)
    app = create_app(ROOT, tmp_path / "invalid-image.sqlite3", seed_demo=True)
    with TestClient(app, raise_server_exceptions=False) as client:
        client.headers["X-OntoLens-Token"] = client.get("/api/status").json()["csrf_token"]
        before = client.get("/api/documents").json()
        active_id = client.get("/api/status").json()["active_id"]

        response = client.post(
            "/api/documents",
            data={"kind": "synthetic", "ocr": "true"},
            files={"file": (filename, raw)},
        )

        assert response.status_code == 400, response.text
        assert response.json() == {"detail": detail}
        assert engine_calls == []
        assert client.get("/api/documents").json() == before
        assert client.get("/api/status").json()["active_id"] == active_id


def test_ocr_keeps_pixel_geometry_confidence_and_engine_receipt(monkeypatch):
    from ontolens.image_ocr import extract_image_text
    output = SimpleNamespace(boxes=[[[1, 2], [7, 2], [7, 6], [1, 6]]], txts=["text"], scores=[0.92])
    monkeypatch.setattr("ontolens.image_ocr._engine", lambda: lambda raw: output)
    monkeypatch.setattr("ontolens.image_ocr._engine_info", lambda: {
        "engine": "synthetic-test-engine", "version": "test", "model_sha256": {}}, raising=False)
    chunk = extract_image_text(png_bytes())[0]
    assert chunk["box"] == [1, 2, 7, 6]
    assert chunk["image_size"] == [8, 8]
    assert chunk["confidence"] == 0.92
    assert chunk["ocr"]["engine"] == "synthetic-test-engine"
    assert chunk["ocr"]["elapsed_ms"] >= 0
    output.scores = None
    assert extract_image_text(png_bytes())[0]["confidence"] is None


def test_ocr_timeout_does_not_persist_source(tmp_path, monkeypatch):
    import asyncio

    async def slow(*args, **kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr("ontolens.web.run_in_threadpool", slow)
    monkeypatch.setattr("ontolens.web.OCR_TIMEOUT_SECONDS", 0.01, raising=False)
    app = create_app(ROOT, tmp_path / "timeout.sqlite3", seed_demo=True)
    with TestClient(app) as client:
        client.headers["X-OntoLens-Token"] = client.get("/api/status").json()["csrf_token"]
        before = client.get("/api/documents").json()
        response = client.post("/api/documents", data={"kind": "synthetic", "ocr": "true"},
                               files={"file": ("slow.png", png_bytes())})
        assert response.status_code == 504
        assert "超时" in response.json()["detail"]
        assert client.get("/api/documents").json() == before
