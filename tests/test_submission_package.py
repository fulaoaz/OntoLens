"""Offline package tests use a disposable Git repository and synthetic documents."""
import hashlib
import importlib
import io
import json
import stat
import subprocess
import warnings
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True
    ).stdout.decode().strip()


@pytest.fixture
def package_inputs(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Synthetic Test")
    git(repo, "config", "user.email", "synthetic@example.invalid")
    files = {
        "README.md": b"synthetic reproduction instructions",
        "src/ontolens/__init__.py": b"VALUE = 1\n",
        "src/ontolens/extra.py": b"EXTRA = True\n",
        "nexent/agent.json": json.dumps({
            "agent_info": {"1": {"skill_names": ["demo-skill"]}}
        }).encode(),
        "nexent/skills/demo-skill/SKILL.md": b"# Synthetic skill",
        "nexent/mcp-service.local.json": b'{"url":"http://127.0.0.1/mcp/"}',
        "data/demo.json": b'{"scope":"synthetic"}',
        "artifacts/report.json": b'{"passed":false,"scope":"synthetic"}',
    }
    skill = io.BytesIO()
    with ZipFile(skill, "w") as archive:
        archive.writestr("SKILL.md", files["nexent/skills/demo-skill/SKILL.md"])
    agent = io.BytesIO()
    with ZipFile(agent, "w") as archive:
        archive.writestr("agent.json", files["nexent/agent.json"])
        archive.writestr("skills/demo-skill.zip", skill.getvalue())
    files["artifacts/ontolens-nexent-agent.zip"] = agent.getvalue()
    policy = {
        "root_files": ["README.md"],
        "trees": [
            {"path": "src", "suffixes": [".py"], "names": []},
            {"path": "data", "suffixes": [".json"], "names": []},
            {"path": "nexent", "suffixes": [".json", ".md"], "names": []},
            {"path": "scripts", "suffixes": [".json"], "names": []},
        ],
        "evidence_files": ["artifacts/report.json", "artifacts/ontolens-nexent-agent.zip"],
        "allowed_archives": ["artifacts/ontolens-nexent-agent.zip"],
        "required_files": [
            "README.md", "src/ontolens/__init__.py",
            "scripts/source-release-policy.json", "artifacts/ontolens-nexent-agent.zip",
        ],
    }
    files["scripts/source-release-policy.json"] = json.dumps(policy).encode()
    for name, payload in files.items():
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Synthetic source")
    commit = git(repo, "rev-parse", "HEAD")
    private = tmp_path / "private"
    private.mkdir()
    with ZipFile(private / "official.docx", "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>"
            "队伍基础信息 团队合照 团队协作说明 作品简介 1.1 1.2 1.3 代码说明 参考资料"
            "</w:t></w:r></w:p></w:body></w:document>"
        ))
    write_json(private / "data.json", {
        "source_commit": commit,
        "items": [{"path": "source/data/demo.json",
                   "sha256": hashlib.sha256(files["data/demo.json"]).hexdigest(),
                   "classification": "synthetic", "rights_reference": "synthetic fixture"}],
    })
    write_json(private / "evidence.json", {
        "source_commit": commit,
        "items": [{"path": "source/artifacts/report.json",
                   "sha256": hashlib.sha256(files["artifacts/report.json"]).hexdigest(),
                   "scope": "synthetic failed evidence retained"}],
    })
    write_json(private / "reproduction.json", {
        "source_commit": commit, "status": "pending", "command": "python -m pytest",
        "evidence_reference": None,
    })
    gates = {
        "team_and_identity_verified": False, "critical_findings_closed": False,
        "schema_evolution_verified": False, "ocr_review_verified": False,
        "current_nexent_flow_verified": False, "evaluation_scope_audited": False,
        "design_and_materials_current": False, "frozen_source_validation_passed": False,
        "final_package_reproduced": False, "official_template_complete": False,
        "secrets_and_data_rights_checked": False, "actual_portal_constraints_checked": False,
    }
    write_json(private / "gate.json", {
        "source_commit": commit, "candidate_commit": commit, "gates": gates,
        "official_requirements": {"word_template_sha256": "a" * 64},
    })
    metadata = {
        "candidate_commit": commit, "package_name": "synthetic-submission.zip",
        "official_word": "official.docx", "official_template_sha256": "a" * 64,
        "data_inventory": "data.json", "evidence_inventory": "evidence.json",
        "reproduction_record": "reproduction.json", "gate_record": "gate.json",
    }
    write_json(private / "inputs.json", metadata)
    # Untracked local state must never be discovered or copied.
    (repo / ".env").write_text("PASSWORD=must-not-be-read", encoding="utf-8")
    (repo / "private.sqlite").write_bytes(b"private database")
    return repo, commit, private, metadata, files


def tools():
    return (importlib.import_module("scripts.build_submission").build_submission,
            importlib.import_module("scripts.check_submission").check_submission)


def build_fixture(inputs, tmp_path):
    build, _ = tools()
    repo, commit, private, _, _ = inputs
    return build(commit, private / "inputs.json", tmp_path / "output", repository=repo)


def mutate_zip(package, changes=None, drop=(), additional=()):
    changes = changes or {}
    with ZipFile(package) as archive:
        rows = [(row, archive.read(row)) for row in archive.infolist() if row.filename not in drop]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with ZipFile(package, "w") as archive:
            for row, payload in rows:
                archive.writestr(row, changes.get(row.filename, payload))
            for row, payload in additional:
                archive.writestr(row, payload)


def test_frozen_bytes_and_complete_inventory_without_approval(package_inputs, tmp_path):
    repo, commit, _, _, files = package_inputs
    (repo / "src/ontolens/extra.py").write_bytes(b"dirty local replacement")
    package = build_fixture(package_inputs, tmp_path)
    _, check = tools()
    result = check(package)
    assert result["passed"] is True
    assert result["can_submit"] is False
    assert result["source_commit"] == result["candidate_commit"] == commit
    assert result["package_sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    with ZipFile(package) as archive:
        assert archive.read("source/src/ontolens/extra.py") == files["src/ontolens/extra.py"]
        assert not any(".env" in name or ".sqlite" in name for name in archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        listed = {row["path"] for row in manifest["files"]}
        assert listed == set(archive.namelist()) - {"manifest.json"}
        assert manifest["components"]["official_word"].endswith(".docx")


def test_official_word_keeps_the_required_submission_basename(package_inputs, tmp_path):
    _, _, private, metadata, _ = package_inputs
    official_name = "赛题3-开发设计文档-合成学校-合成队-合成姓名-00000000000.docx"
    (private / official_name).write_bytes((private / "official.docx").read_bytes())
    metadata["official_word"] = official_name
    write_json(private / "inputs.json", metadata)
    package = build_fixture(package_inputs, tmp_path)
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["components"]["official_word"] == "materials/" + official_name
        assert archive.read("materials/" + official_name) == (private / official_name).read_bytes()


def test_json_array_assets_and_evidence_survive_package_roundtrip(package_inputs, tmp_path):
    repo, _, private, metadata, _ = package_inputs
    name = "docs/images/image_manifest.json"
    payload = b'[{"path":"synthetic.png","kind":"synthetic"}]'
    (repo / name).parent.mkdir(parents=True)
    (repo / name).write_bytes(payload)
    policy_path = repo / "scripts/source-release-policy.json"
    policy = json.loads(policy_path.read_bytes())
    policy["root_files"].append(name)
    write_json(policy_path, policy)
    git(repo, "add", name, "scripts/source-release-policy.json")
    git(repo, "commit", "-qm", "Synthetic array manifest")
    commit = git(repo, "rev-parse", "HEAD")
    metadata["candidate_commit"] = commit
    metadata["extra_files"] = [{"path": "layouts.json", "package_path": "evidence/layouts.json"}]
    (private / "layouts.json").write_bytes(payload)
    write_json(private / "inputs.json", metadata)
    for record_name in ("data.json", "evidence.json", "gate.json", "reproduction.json"):
        value = json.loads((private / record_name).read_bytes())
        value["source_commit"] = commit
        if record_name == "gate.json":
            value["candidate_commit"] = commit
        elif record_name == "evidence.json":
            value["items"].append({"path": "evidence/layouts.json", "sha256": hashlib.sha256(payload).hexdigest(),
                                   "scope": "synthetic array evidence"})
        write_json(private / record_name, value)
    build, check = tools()
    package = build(commit, private / "inputs.json", tmp_path / "output", repository=repo)
    assert check(package)["passed"] is True
    assert check(package)["can_submit"] is False
    with ZipFile(package) as archive:
        assert archive.read("source/" + name) == archive.read("evidence/layouts.json") == payload


@pytest.mark.parametrize("payload,message", [
    (b'[{"path":"a","path":"b"}]', "Duplicate JSON key"),
    (b'[{"nested":{"authorization":"synthetic-sensitive-value"}}]', "credential"),
])
def test_json_array_screen_retains_duplicate_and_nested_credential_guards(payload, message):
    checker = importlib.import_module("scripts.check_submission")
    with pytest.raises(ValueError, match=message):
        checker.screen_payload("evidence/array.json", payload)


def test_manifest_records_still_require_json_objects():
    checker = importlib.import_module("scripts.check_submission")
    with pytest.raises(ValueError, match="Expected a JSON object"):
        checker.json_bytes(b"[]")


def test_official_template_automatic_numbering_titles_are_required(package_inputs, tmp_path):
    checker = importlib.import_module("scripts.check_submission")
    titles = ["智能体设计背景、应用场景、数据来源（必填）", "agent设计（必填）", "相关MCP及Skills设计（必填）"]

    def official_word(omitted=None):
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            numbered = "".join(
                '<w:p><w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr></w:pPr>'
                f"<w:r><w:t>{title}</w:t></w:r></w:p>" for title in titles if title != omitted
            )
            archive.writestr("word/document.xml", (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                '<w:p><w:r><w:t>参赛队伍基础信息 团队合照 团队分工 参赛作品简介</w:t></w:r></w:p>'
                + numbered + '<w:p><w:r><w:t>第二章 代码说明 第三章 参考资料</w:t></w:r></w:p></w:body></w:document>'
            ))
            archive.writestr("word/numbering.xml", (
                '<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="1"><w:numFmt w:val="decimal"/>'
                '<w:lvlText w:val="%1.%2"/></w:lvl></w:abstractNum>'
                '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'
            ))
        return buffer.getvalue()

    private = package_inputs[2]
    (private / "official.docx").write_bytes(official_word())
    package = build_fixture(package_inputs, tmp_path)
    assert checker.check_submission(package)["passed"] is True
    contents = checker.archive_entries(package.read_bytes())
    manifest = checker.json_bytes(contents.pop("manifest.json"))
    word_name = manifest["components"]["official_word"]
    for omitted in titles:
        altered = dict(contents)
        altered[word_name] = official_word(omitted)
        changed_manifest = json.loads(json.dumps(manifest))
        row = next(row for row in changed_manifest["files"] if row["path"] == word_name)
        row.update(sha256=checker.digest(altered[word_name]), bytes=len(altered[word_name]))
        with pytest.raises(ValueError, match="required sections missing"):
            checker.verify_contents(altered, changed_manifest)


@pytest.mark.parametrize("problem", [
    "changed_bytes", "missing_agent", "omitted_optional_source", "duplicate",
    "traversal", "absolute", "backslash", "symlink", "credential", "database",
    "manifest_self_rewrite", "nested_agent_path",
])
def test_checker_rejects_corrupt_or_unsafe_packages(package_inputs, tmp_path, problem):
    package = build_fixture(package_inputs, tmp_path)
    target = "source/src/ontolens/extra.py"
    if problem == "changed_bytes":
        mutate_zip(package, {target: b"replacement"})
    elif problem in {"missing_agent", "omitted_optional_source", "manifest_self_rewrite"}:
        missing = ("source/artifacts/ontolens-nexent-agent.zip"
                   if problem == "missing_agent" else target)
        with ZipFile(package) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        if problem in {"omitted_optional_source", "manifest_self_rewrite"}:
            manifest["files"] = [row for row in manifest["files"] if row["path"] != missing]
        mutate_zip(package, {"manifest.json": json.dumps(manifest).encode()}, drop=[missing])
    elif problem == "nested_agent_path":
        nested = io.BytesIO()
        with ZipFile(nested, "w") as archive:
            archive.writestr("../escape", b"bad")
        mutate_zip(package, {"source/artifacts/ontolens-nexent-agent.zip": nested.getvalue()})
    else:
        name = {"duplicate": target, "traversal": "../escape", "absolute": "/escape",
                "backslash": "evidence\\escape.txt", "symlink": "evidence/link",
                "credential": "evidence/credentials.json", "database": "evidence/local.db"}[problem]
        row = ZipInfo(name)
        if problem == "symlink":
            row.create_system = 3
            row.external_attr = (stat.S_IFLNK | 0o777) << 16
        mutate_zip(package, additional=[(row, b"synthetic")])
    _, check = tools()
    result = check(package)
    assert result["passed"] is False
    assert result["can_submit"] is False
    assert result["errors"]


@pytest.mark.parametrize("problem", ["missing_word", "missing_section", "secret", "unsafe_input", "stale_data"])
def test_builder_rejects_missing_or_sensitive_inputs(package_inputs, tmp_path, problem):
    repo, commit, private, metadata, _ = package_inputs
    if problem == "missing_word":
        (private / "official.docx").unlink()
    elif problem == "missing_section":
        with ZipFile(private / "official.docx", "w") as archive:
            archive.writestr("word/document.xml", "<document>incomplete</document>")
    elif problem == "secret":
        (repo / "src/ontolens/leaked.py").write_bytes(b"key = 'sk-" + b"x" * 36 + b"'")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Synthetic bad input")
        commit = git(repo, "rev-parse", "HEAD")
        metadata["candidate_commit"] = commit
        write_json(private / "inputs.json", metadata)
    elif problem == "unsafe_input":
        metadata["official_word"] = "../outside.docx"
        write_json(private / "inputs.json", metadata)
    else:
        inventory = json.loads((private / "data.json").read_text())
        inventory["items"][0]["sha256"] = "0" * 64
        write_json(private / "data.json", inventory)
    build, _ = tools()
    with pytest.raises((ValueError, FileNotFoundError)):
        build(commit, private / "inputs.json", tmp_path / "output", repository=repo)
    assert not list((tmp_path / "output").glob("*.zip"))


def test_candidate_executable_changes_require_a_new_source_identity(package_inputs, tmp_path):
    repo, commit, private, metadata, _ = package_inputs
    (repo / "src/ontolens/extra.py").write_bytes(b"EXTRA = False\n")
    git(repo, "add", "src/ontolens/extra.py")
    git(repo, "commit", "-qm", "Different candidate executable")
    metadata["candidate_commit"] = git(repo, "rev-parse", "HEAD")
    write_json(private / "inputs.json", metadata)
    build, _ = tools()
    with pytest.raises(ValueError, match="candidate|Candidate"):
        build(commit, private / "inputs.json", tmp_path / "output", repository=repo)


def test_approval_is_hash_bound_and_does_not_override_unclosed_gates(package_inputs, tmp_path):
    _, _, private, _, _ = package_inputs
    build, check = tools()
    package = build_fixture(package_inputs, tmp_path)
    approval = private / "approval.json"
    result = check(package)
    record = {
        "approved": True, "approved_commit": result["candidate_commit"],
        "approved_source_commit": result["source_commit"],
        "approved_package_sha256": result["package_sha256"],
        "evidence_reference": "synthetic approval fixture; not actual user consent",
    }
    write_json(approval, record)
    assert check(package, approval)["can_submit"] is False
    gates = json.loads((private / "gate.json").read_text())
    gates["gates"] = dict.fromkeys(gates["gates"], True)
    write_json(private / "gate.json", gates)
    reproduction = json.loads((private / "reproduction.json").read_text())
    reproduction.update(status="passed", evidence_reference="synthetic clean extraction log")
    write_json(private / "reproduction.json", reproduction)
    repo, commit, _, _, _ = package_inputs
    ready = build(commit, private / "inputs.json", tmp_path / "ready", repository=repo)
    assert check(ready)["can_submit"] is False
    assert "user_approval_required" in check(ready)["blockers"]
    assert check(ready, approval)["can_submit"] is False
    record["approved_package_sha256"] = hashlib.sha256(ready.read_bytes()).hexdigest()
    write_json(approval, record)
    assert check(ready, approval)["can_submit"] is True
    record["evidence_reference"] = ""
    write_json(approval, record)
    assert check(ready, approval)["can_submit"] is False
    record["evidence_reference"] = "synthetic approval fixture"
    record["approved_commit"] = "0" * 40
    write_json(approval, record)
    assert check(ready, approval)["can_submit"] is False


def test_manifest_itself_cannot_carry_a_credential(package_inputs, tmp_path):
    package = build_fixture(package_inputs, tmp_path)
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    manifest["api_key"] = "synthetic-but-non-placeholder-credential"
    mutate_zip(package, {"manifest.json": json.dumps(manifest).encode()})
    _, check = tools()
    assert check(package)["passed"] is False


def test_windows_reparse_entry_is_rejected(package_inputs, tmp_path):
    package = build_fixture(package_inputs, tmp_path)
    with ZipFile(package) as archive:
        rows = [(row, archive.read(row)) for row in archive.infolist()]
    with ZipFile(package, "w") as archive:
        for row, payload in rows:
            if row.filename == "materials/reproduction.json":
                row.create_system = 0
                row.external_attr = 0x400
            archive.writestr(row, payload)
    _, check = tools()
    assert check(package)["passed"] is False


def test_damaged_compressed_bytes_return_a_rejection_instead_of_crashing(package_inputs, tmp_path):
    package = build_fixture(package_inputs, tmp_path)
    with ZipFile(package) as archive:
        row = archive.getinfo("source/src/ontolens/extra.py")
    payload = bytearray(package.read_bytes())
    cursor = row.header_offset
    name_length = int.from_bytes(payload[cursor + 26:cursor + 28], "little")
    extra_length = int.from_bytes(payload[cursor + 28:cursor + 30], "little")
    start = cursor + 30 + name_length + extra_length
    payload[start:start + row.compress_size] = b"\xff" * row.compress_size
    package.write_bytes(payload)
    _, check = tools()
    result = check(package)
    assert result["passed"] is False
    assert result["can_submit"] is False


def test_symlink_in_an_allowlisted_tree_is_rejected_even_for_an_ignored_suffix(package_inputs, tmp_path):
    repo, _, private, metadata, _ = package_inputs
    oid = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"], cwd=repo, input=b"../outside",
        capture_output=True, check=True,
    ).stdout.decode().strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{oid},src/ignored-link")
    git(repo, "commit", "-qm", "Synthetic ignored symlink")
    commit = git(repo, "rev-parse", "HEAD")
    metadata["candidate_commit"] = commit
    write_json(private / "inputs.json", metadata)
    for name in ("data.json", "evidence.json", "gate.json", "reproduction.json"):
        value = json.loads((private / name).read_text())
        value["source_commit"] = commit
        if name == "gate.json":
            value["candidate_commit"] = commit
        write_json(private / name, value)
    build, _ = tools()
    with pytest.raises(ValueError, match="link|Link"):
        build(commit, private / "inputs.json", tmp_path / "output", repository=repo)
