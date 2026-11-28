"""Check submission bytes and recorded gates offline; never upload or infer consent."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import stat
import zlib
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

try:
    from . import check_source_release as release
except ImportError:  # Direct script execution.
    import check_source_release as release

MAX_BYTES = 512 * 1024 * 1024
GATES = frozenset({
    "team_and_identity_verified", "critical_findings_closed", "schema_evolution_verified",
    "ocr_review_verified", "current_nexent_flow_verified", "evaluation_scope_audited",
    "design_and_materials_current", "frozen_source_validation_passed",
    "final_package_reproduced", "official_template_complete",
    "secrets_and_data_rights_checked", "actual_portal_constraints_checked",
})
COMPONENTS = {
    "official_word": "materials/official-design.docx",
    "data_inventory": "materials/data-inventory.json",
    "evidence_inventory": "materials/evidence-inventory.json",
    "reproduction_record": "materials/reproduction.json",
    "gate_record": "materials/gates.json",
}
WORD_SECTIONS = (
    ("队伍基础信息", "团队基本信息", "团队基础信息", "团队信息"),
    ("团队合照",), ("团队协作说明", "团队分工", "团队协作"),
    ("作品简介",),
    ("1.1", "智能体设计背景、应用场景、数据来源（必填）"),
    ("1.2", "agent设计（必填）"),
    ("1.3", "相关MCP及Skills设计（必填）"),
    ("代码说明",), ("参考资料",),
)


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def json_value(payload: bytes) -> object:
    """Parse any JSON asset while rejecting ambiguous duplicate object keys."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key: " + key)
            result[key] = value
        return result
    return json.loads(payload.decode("utf-8-sig"), object_pairs_hook=unique)


def json_bytes(payload: bytes) -> dict:
    """Submission records require objects; general source assets may be arrays."""
    value = json_value(payload)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def relative_name(name: str) -> str:
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or any(ord(char) < 32 for char in name)):
        raise ValueError("Unsafe package path")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in name.split("/")):
        raise ValueError("Unsafe package path: " + name)
    # Windows must not normalize two distinct archive entries to one target.
    if any(part.endswith((" ", ".")) or re.fullmatch(
            r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part, re.I)
           for part in path.parts):
        raise ValueError("Unsafe Windows package path: " + name)
    return name


def archive_entries(payload: bytes) -> dict[str, bytes]:
    files = {}
    seen = set()
    total = 0
    with ZipFile(io.BytesIO(payload)) as archive:
        if len(archive.infolist()) > 20000:
            raise ValueError("Archive entry limit exceeded")
        for row in archive.infolist():
            name = relative_name(row.filename.removesuffix("/") if row.is_dir() else row.filename)
            key = name.casefold()
            if key in seen:
                raise ValueError("Duplicate archive entry: " + name)
            seen.add(key)
            mode = row.external_attr >> 16
            if (stat.S_ISLNK(mode) or row.external_attr & 0x400
                    or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}):
                raise ValueError("Links and special archive entries are forbidden")
            if row.flag_bits & 1:
                raise ValueError("Encrypted archives are forbidden")
            total += row.file_size
            if total > MAX_BYTES:
                raise ValueError("Archive size limit exceeded")
            if not row.is_dir():
                files[name] = archive.read(row)
    for name in files:
        if any(str(parent) in files for parent in PurePosixPath(name).parents):
            raise ValueError("Conflicting archive file and directory")
    return files


def screen_payload(name: str, payload: bytes, *, archive_allowed: bool = False) -> None:
    relative_name(name)
    path = PurePosixPath(name)
    lowered = path.name.lower()
    if (any(part.lower() in {".runtime", ".git", ".venv", "__pycache__", "node_modules"}
            for part in path.parts)
            or re.search(r"(?:credentials?|secrets?|id_rsa|id_ed25519)", lowered)
            or path.suffix.lower() in release.PRIVATE_SUFFIXES
            or (lowered.startswith(".env") and lowered != ".env.example")
            or (lowered.endswith(".env") and not lowered.endswith(".env.example"))):
        raise ValueError("Sensitive file is forbidden: " + name)
    release.scan_bytes(payload, name)
    if path.suffix.lower() == ".json":
        json_value(payload)
        release.screen_configuration(payload, "artifacts/" + name)
    elif lowered.endswith(".env.example"):
        release.screen_configuration(payload, name)
    if path.suffix.lower() in release.ARCHIVE_SUFFIXES and not archive_allowed:
        raise ValueError("Archive not explicitly allowed: " + name)
    if path.suffix.lower() in {".docx", ".pptx"}:
        for child, content in archive_entries(payload).items():
            screen_payload(child, content)


def tree_entries(payload: bytes, oid_bytes: int) -> list[tuple[str, str, str]]:
    rows = []
    cursor = 0
    while cursor < len(payload):
        end = payload.find(b"\0", cursor)
        if end < 0 or end + 1 + oid_bytes > len(payload):
            raise ValueError("Malformed Git tree proof")
        mode, name = payload[cursor:end].split(b" ", 1)
        rows.append((mode.decode("ascii"), name.decode("utf-8"),
                     payload[end + 1:end + 1 + oid_bytes].hex()))
        cursor = end + 1 + oid_bytes
    return rows


def git_object_oid(kind: str, payload: bytes, algorithm: str) -> str:
    return hashlib.new(algorithm, kind.encode() + b" " + str(len(payload)).encode()
                       + b"\0" + payload).hexdigest()


def verify_provenance(proof: dict, source_commit: str) -> dict[str, tuple[str, str]]:
    algorithm = proof.get("object_format")
    if algorithm not in {"sha1", "sha256"}:
        raise ValueError("Unsupported Git object format")
    commit = base64.b64decode(proof["commit"], validate=True)
    if git_object_oid("commit", commit, algorithm) != source_commit:
        raise ValueError("Source commit proof mismatch")
    first = commit.split(b"\n", 1)[0]
    if not first.startswith(b"tree "):
        raise ValueError("Source commit lacks a tree")
    objects = {}
    for oid, encoded in proof["trees"].items():
        raw = base64.b64decode(encoded, validate=True)
        if git_object_oid("tree", raw, algorithm) != oid:
            raise ValueError("Git tree proof hash mismatch")
        objects[oid] = raw
    files = {}
    visited = set()
    def walk(oid, prefix="", stack=()):
        if oid in stack or len(stack) > 64:
            raise ValueError("Cyclic or deep Git tree")
        visited.add(oid)
        for mode, basename, child in tree_entries(objects[oid], len(source_commit) // 2):
            relative_name(basename)
            if "/" in basename:
                raise ValueError("Invalid Git tree basename")
            name = prefix + basename
            relative_name(name)
            if name.casefold() in files:
                raise ValueError("Duplicate Git tree path")
            if mode == "40000":
                walk(child, name + "/", (*stack, oid))
            else:
                files[name] = (mode, child)
    walk(first[5:].decode("ascii"))
    if visited != set(objects):
        raise ValueError("Unreferenced Git tree proof")
    return files


def source_paths(tree: dict, policy: dict, payloads: dict) -> set[str]:
    names = set()
    for name in policy["root_files"] + policy["evidence_files"]:
        relative_name(name)
        if name in tree:
            names.add(name)
    for specification in policy["trees"]:
        base = relative_name(specification["path"]) + "/"
        for name in tree:
            path = PurePosixPath(name)
            if not name.startswith(base) or release.SKIP_PARTS.intersection(path.parts):
                continue
            if any(".pre-" in part or ".backup" in part for part in path.parts):
                continue
            if tree[name][0] not in {"100644", "100755"}:
                raise ValueError("Source tree symlink or special file: " + name)
            if path.suffix.lower() in release.ARCHIVE_SUFFIXES:
                raise ValueError("Accidental archive in source tree: " + name)
            if path.suffix.lower() in specification["suffixes"] or path.name in specification.get("names", []):
                names.add(name)
    report_name = "artifacts/local-validation-report.json"
    if report_name in names:
        report = json_bytes(payloads[report_name])
        for row in report.get("checks", []):
            name = relative_name(row["log"])
            if not name.startswith("artifacts/source-validation/") or not name.endswith(".log"):
                raise ValueError("Validation logs must be frozen source-validation snapshots")
            names.add(name)
    missing = set(policy["required_files"]) - names
    if missing:
        raise ValueError("Required source files missing: " + ", ".join(sorted(missing)))
    return names


def verify_source(files: dict[str, bytes], manifest: dict) -> None:
    source = {name[7:]: payload for name, payload in files.items() if name.startswith("source/")}
    proof = json_bytes(files["source-provenance.json"])
    tree = verify_provenance(proof, manifest["source_commit"])
    policy = json_bytes(source["scripts/source-release-policy.json"])
    expected = source_paths(tree, policy, source)
    if set(source) != expected:
        raise ValueError("Incomplete source allowlist or extra source files")
    for name, payload in source.items():
        mode, oid = tree[name]
        if mode not in {"100644", "100755"}:
            raise ValueError("Source symlink or special file: " + name)
        if git_object_oid("blob", payload, proof["object_format"]) != oid:
            raise ValueError("Source bytes differ from frozen Git commit: " + name)
        screen_payload(name, payload, archive_allowed=name in policy["allowed_archives"])
    if "artifacts/local-validation-report.json" in source:
        report = json_bytes(source["artifacts/local-validation-report.json"])
        for row in report.get("checks", []):
            if digest(source[row["log"]]) != row.get("log_sha256"):
                raise ValueError("Frozen validation log hash mismatch")
    config = json_bytes(source["nexent/agent.json"])
    skills = {skill for agent in config["agent_info"].values() for skill in agent.get("skill_names", [])}
    if not skills or not any(name.startswith("nexent/mcp") for name in source):
        raise ValueError("Missing reusable Skill or MCP configuration")
    agent = archive_entries(source["artifacts/ontolens-nexent-agent.zip"])
    if set(agent) != {"agent.json", *(f"skills/{skill}.zip" for skill in skills)}:
        raise ValueError("Incomplete Nexent Agent ZIP")
    if agent["agent.json"] != source["nexent/agent.json"]:
        raise ValueError("Agent ZIP differs from frozen template")
    for skill in skills:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill):
            raise ValueError("Unsafe Skill name")
        nested = archive_entries(agent[f"skills/{skill}.zip"])
        if (set(nested) != {"SKILL.md"}
                or nested["SKILL.md"] != source[f"nexent/skills/{skill}/SKILL.md"]):
            raise ValueError("Agent ZIP Skill differs from frozen source")


def verify_inventory(value: dict, files: dict, expected: set[str], commit: str, *, data: bool) -> None:
    if value.get("source_commit") != commit or not isinstance(value.get("items"), list):
        raise ValueError("Inventory is not bound to source commit")
    seen = set()
    for row in value["items"]:
        name = relative_name(row["path"])
        if name in seen or name not in expected or digest(files[name]) != row.get("sha256"):
            raise ValueError("Inventory duplicate, unexpected file or hash mismatch")
        seen.add(name)
        if data:
            if row.get("classification") not in {"synthetic", "public", "authorized_redacted"}:
                raise ValueError("Data classification or permission missing")
            if not isinstance(row.get("rights_reference"), str) or not row["rights_reference"].strip():
                raise ValueError("Data rights reference missing")
        elif not isinstance(row.get("scope"), str) or not row["scope"].strip():
            raise ValueError("Evidence scope missing")
    if seen != expected or not seen:
        raise ValueError("Incomplete data or evidence inventory")


def verify_contents(files: dict[str, bytes], manifest: dict) -> list[str]:
    screen_payload("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
    if manifest.get("format") != "ontolens-submission-1":
        raise ValueError("Unsupported submission format")
    for field in ("source_commit", "candidate_commit"):
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", manifest.get(field, "")):
            raise ValueError("Invalid " + field)
    components = manifest.get("components")
    if (not isinstance(components, dict) or set(components) != set(COMPONENTS)
            or any(components[key] != value for key, value in COMPONENTS.items()
                   if key != "official_word")):
        raise ValueError("Required package components missing")
    word_name = relative_name(components["official_word"])
    if (PurePosixPath(word_name).parent.as_posix() != "materials"
            or not word_name.lower().endswith(".docx")):
        raise ValueError("Official Word must have a safe DOCX basename under materials/")
    listed = {}
    for row in manifest["files"]:
        name = relative_name(row["path"])
        if name in listed:
            raise ValueError("Duplicate manifest entry")
        listed[name] = row
    if set(listed) != set(files) - {"manifest.json"}:
        raise ValueError("Manifest does not match actual package files")
    for name, row in listed.items():
        if digest(files[name]) != row["sha256"] or len(files[name]) != row["bytes"]:
            raise ValueError("File hash or size mismatch: " + name)
        if not (name.startswith(("source/", "evidence/", "data/", "materials/"))
                or name == "source-provenance.json"):
            raise ValueError("Unexpected package component: " + name)
        if not name.startswith("source/"):
            screen_payload(name, files[name])
    if not set(components.values()).issubset(files):
        raise ValueError("Missing required materials")
    verify_source(files, manifest)
    word = archive_entries(files[components["official_word"]])
    if "[Content_Types].xml" not in word or "word/document.xml" not in word:
        raise ValueError("Official Word package is incomplete")
    text = "".join(ElementTree.fromstring(word["word/document.xml"]).itertext())
    if any(not any(option in text for option in alternatives) for alternatives in WORD_SECTIONS):
        raise ValueError("Official Word required sections missing")
    for key, prefix in (("data_inventory", ("source/data/", "data/")),
                        ("evidence_inventory", ("source/artifacts/", "evidence/"))):
        expected = {name for name in files if name.startswith(prefix)
                    and name != "source/artifacts/ontolens-nexent-agent.zip"}
        verify_inventory(json_bytes(files[components[key]]), files, expected,
                         manifest["source_commit"], data=key == "data_inventory")
    gate = json_bytes(files[components["gate_record"]])
    if (gate.get("source_commit") != manifest["source_commit"]
            or gate.get("candidate_commit") != manifest["candidate_commit"]):
        raise ValueError("Gate record commit identity mismatch")
    template = manifest.get("official_template_sha256", "")
    if (not re.fullmatch(r"[0-9a-f]{64}", template)
            or gate.get("official_requirements", {}).get("word_template_sha256") != template):
        raise ValueError("Official template hash record mismatch")
    gates = gate.get("gates")
    if not isinstance(gates, dict) or not GATES.issubset(gates) or any(type(v) is not bool for v in gates.values()):
        raise ValueError("Required gate fields missing or not boolean")
    blockers = ["gate:" + name for name, value in gates.items() if value is not True]
    reproduction = json_bytes(files[components["reproduction_record"]])
    if (reproduction.get("source_commit") != manifest["source_commit"]
            or reproduction.get("status") not in {"pending", "failed", "passed"}
            or not isinstance(reproduction.get("command"), str) or not reproduction["command"].strip()):
        raise ValueError("Invalid reproduction record")
    if (reproduction["status"] != "passed"
            or not isinstance(reproduction.get("evidence_reference"), str)
            or not reproduction["evidence_reference"].strip()):
        blockers.append("final_package_reproduction_record")
    return sorted(blockers)


def check_submission(package: Path, approval: Path | None = None) -> dict:
    """Validate integrity; can_submit means recorded gates match, never consent authentication."""
    result = {
        "passed": False, "can_submit": False, "errors": [], "blockers": [],
        "approval_record_matches": False,
        "scope": "Offline byte and record checks only; no consent authentication or upload.",
    }
    try:
        if release.is_link(package):
            raise ValueError("Package symlinks are forbidden")
        payload = package.read_bytes()
        result["package_sha256"] = digest(payload)
        files = archive_entries(payload)
        manifest = json_bytes(files["manifest.json"])
        blockers = verify_contents(files, manifest)
        result.update(source_commit=manifest["source_commit"], candidate_commit=manifest["candidate_commit"])
        if approval is None:
            blockers.append("user_approval_required")
        else:
            if release.is_link(approval):
                raise ValueError("Approval symlinks are forbidden")
            record = json_bytes(approval.read_bytes())
            matches = (
                record.get("approved") is True
                and record.get("approved_commit") == manifest["candidate_commit"]
                and record.get("approved_source_commit") == manifest["source_commit"]
                and record.get("approved_package_sha256") == result["package_sha256"]
                and isinstance(record.get("evidence_reference"), str)
                and bool(record["evidence_reference"].strip())
            )
            result["approval_record_matches"] = matches
            if not matches:
                blockers.append("user_approval_record_mismatch")
        result.update(passed=True, blockers=blockers, can_submit=not blockers)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile,
            ElementTree.ParseError, RuntimeError, zlib.error) as exc:
        result["errors"].append(str(exc))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    result = check_submission(args.package, args.approval)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
