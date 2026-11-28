"""Append-only transcript evidence with verifiable links to original images."""
from __future__ import annotations

import copy
import hashlib
import json

MEDIA_TYPE = "application/vnd.ontolens.transcript+json"
SCHEMA = "ontolens-transcript-revision-1"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _require(value, message):
    if not value:
        raise ValueError(message)


def _correct(chunks, corrections):
    _require(isinstance(chunks, list) and chunks, "缺少可核对的原片段")
    indexed = {item["locator"]: item for item in chunks}
    _require(len(indexed) == len(chunks), "原片段定位重复")
    _require(isinstance(corrections, list) and 1 <= len(corrections) <= 1000, "请选择需要更正的片段")
    changed = {}
    for item in corrections:
        _require(isinstance(item, dict) and set(item) == {"locator", "text"}, "更正字段无效")
        locator, text = item["locator"], item["text"]
        _require(isinstance(locator, str) and locator in indexed and locator not in changed, "更正定位不存在或重复")
        _require(isinstance(text, str) and text.strip() and len(text) <= 150_000, "更正文字为空或超限")
        _require(text != indexed[locator]["text"], "更正文字没有变化")
        changed[locator] = text
    result = copy.deepcopy(chunks)
    for item in result:
        if item["locator"] in changed:
            item["text"] = changed[item["locator"]]
            item["confidence"] = None  # OCR confidence does not apply to edited text.
            item["transcription_status"] = "human_corrected_unverified"
    _require(sum(len(item["text"]) for item in result) <= 150_000, "更正后的全文超限")
    return result


def make_revision(parent, payload, actor, created_at):
    _require(isinstance(payload, dict) and set(payload) == {"expected_source_sha256", "note", "corrections"},
             "更正请求字段无效")
    _require(parent["media_type"] in {"image/png", "image/jpeg", MEDIA_TYPE}, "仅图片文字可追加更正")
    _require(hashlib.sha256(parent["raw"]).hexdigest() == parent["sha256"] == payload["expected_source_sha256"],
             "原始来源已改变，请重新打开并核对")
    note = payload["note"]
    _require(isinstance(note, str) and note.strip() and len(note) <= 600, "请填写更正原因")
    chunks = _correct(parent["chunks"], payload["corrections"])
    record = {"schema": SCHEMA, "parent_source_id": parent["id"], "parent_sha256": parent["sha256"],
              "parent_chunks_sha256": hashlib.sha256(canonical(parent["chunks"])).hexdigest(),
              "note": note, "corrections": payload["corrections"], "actor": actor,
              "created_at": created_at, "professional_review_verified": False}
    return canonical(record), chunks


def read_revision(source):
    if source.get("media_type") != MEDIA_TYPE:
        return None
    record = json.loads(source["raw"])
    _require(isinstance(record, dict) and record.get("schema") == SCHEMA, "更正记录格式无效")
    return record


def validate_revision_sources(sources):
    """Validate complete chains using only the supplied bytes and metadata."""
    for source in sources.values():
        seen = set()
        current = source
        while current.get("media_type") == MEDIA_TYPE:
            _require(current["id"] not in seen and len(seen) < 32, "更正来源链循环或过深")
            seen.add(current["id"])
            _require(hashlib.sha256(current["raw"]).hexdigest() == current["sha256"], "更正记录字节已改变")
            record = read_revision(current)
            parent = sources.get(record["parent_source_id"])
            _require(parent is not None, "更正记录缺少原始来源")
            _require(parent["sha256"] == record["parent_sha256"]
                     and hashlib.sha256(parent["raw"]).hexdigest() == parent["sha256"], "原始来源字节已改变")
            _require(hashlib.sha256(canonical(parent["chunks"])).hexdigest() == record["parent_chunks_sha256"],
                     "原始片段已改变")
            raw, chunks = make_revision(parent, {"expected_source_sha256": record["parent_sha256"],
                "note": record["note"], "corrections": record["corrections"]}, record["actor"], record["created_at"])
            _require(raw == current["raw"] and chunks == current["chunks"], "更正记录与片段不一致")
            _require(current["kind"] == parent["kind"]
                     and bool(current["external_model_allowed"]) == bool(parent["external_model_allowed"]),
                     "更正记录不能改变来源性质或外发权限")
            current = parent
