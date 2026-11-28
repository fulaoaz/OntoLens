"""Build an offline submission candidate from frozen Git bytes and explicit local inputs.

Input JSON paths are relative to its directory and may not traverse or follow links:
candidate_commit, package_name (optional), official_word, official_template_sha256,
data_inventory, evidence_inventory, reproduction_record, gate_record, and optional
extra_files [{path, package_path}] under data/ or evidence/. No environment is read.
Inventories use {source_commit, items:[{path, sha256, classification, rights_reference}]}
for data; evidence rows replace classification/rights_reference with scope.
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

try:
    from . import check_submission as checker
    from . import check_source_release as release
except ImportError:
    import check_submission as checker
    import check_source_release as release

ROOT = Path(__file__).resolve().parents[1]


def git(repository: Path, *arguments: str) -> bytes:
    return subprocess.run(["git", *arguments], cwd=repository, check=True,
                          capture_output=True).stdout


def frozen_tree(repository: Path, commit: str) -> tuple[dict, dict]:
    algorithm = git(repository, "rev-parse", "--show-object-format").decode().strip()
    raw_commit = git(repository, "cat-file", "commit", commit)
    proof = {"object_format": algorithm, "commit": base64.b64encode(raw_commit).decode(),
             "trees": {}}
    def walk(oid):
        if oid in proof["trees"]:
            return
        raw = git(repository, "cat-file", "tree", oid)
        proof["trees"][oid] = base64.b64encode(raw).decode()
        for mode, _, child in checker.tree_entries(raw, len(commit) // 2):
            if mode == "40000":
                walk(child)
    walk(raw_commit.split(b"\n", 1)[0][5:].decode())
    return checker.verify_provenance(proof, commit), proof


def local_input(base: Path, name: str) -> bytes:
    checker.relative_name(name)
    path = release.safe_path(base, name)
    if not path.is_file():
        raise ValueError("Required local submission input missing: " + name)
    payload = path.read_bytes()
    checker.screen_payload(name, payload)
    return payload


def encode(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def build_submission(source_commit: str, private_metadata: Path, output_dir: Path,
                     *, repository: Path | None = None) -> Path:
    """Return a new deterministic ZIP; repository is optional for isolated fixtures."""
    repository = (repository or ROOT).resolve()
    # Resolve only commits, preventing revision/path expressions or Git option injection.
    if not isinstance(source_commit, str) or not source_commit or source_commit.startswith("-"):
        raise ValueError("Invalid source_commit")
    source_commit = git(repository, "rev-parse", "--verify", source_commit + "^{commit}").decode().strip()
    if release.is_link(private_metadata):
        raise ValueError("Input metadata symlinks are forbidden")
    inputs = checker.json_bytes(private_metadata.read_bytes())
    candidate_input = inputs["candidate_commit"]
    if not isinstance(candidate_input, str) or not candidate_input or candidate_input.startswith("-"):
        raise ValueError("Invalid candidate_commit")
    candidate = git(repository, "rev-parse", "--verify", candidate_input + "^{commit}").decode().strip()
    git(repository, "merge-base", "--is-ancestor", source_commit, candidate)
    changed = git(repository, "diff", "--name-only", "-z", source_commit, candidate).decode().split("\0")
    # Subsequent candidates may edit prose/materials/receipts; runtime inputs stay frozen.
    if any(name and not name.startswith(("docs/", "submission/", "artifacts/", "design/"))
           for name in changed):
        raise ValueError("Candidate executable or runtime inputs differ from source_commit")
    tree, proof = frozen_tree(repository, source_commit)
    def blob(name):
        if name not in tree or tree[name][0] not in {"100644", "100755"}:
            raise ValueError("Source path missing or a link: " + name)
        return git(repository, "cat-file", "blob", tree[name][1])
    policy_name = "scripts/source-release-policy.json"
    policy = checker.json_bytes(blob(policy_name))
    # source_paths only requires the validation report bytes before selecting frozen logs.
    probe = {}
    if "artifacts/local-validation-report.json" in tree:
        probe["artifacts/local-validation-report.json"] = blob("artifacts/local-validation-report.json")
    names = checker.source_paths(tree, policy, probe)
    files = {"source/" + name: blob(name) for name in sorted(names)}
    files["source-provenance.json"] = encode(proof)
    base = private_metadata.resolve().parent
    components = dict(checker.COMPONENTS)
    components["official_word"] = "materials/" + Path(inputs["official_word"]).name
    for key, destination in components.items():
        files[destination] = local_input(base, inputs[key])
    for row in inputs.get("extra_files", []):
        destination = checker.relative_name(row["package_path"])
        if not destination.startswith(("data/", "evidence/")) or destination in files:
            raise ValueError("Extra files must use unique data/ or evidence/ paths")
        files[destination] = local_input(base, row["path"])
    manifest = {
        "format": "ontolens-submission-1",
        "scope": "Frozen source bytes plus submitted records; approval and upload are separate.",
        "source_commit": source_commit, "candidate_commit": candidate,
        "official_template_sha256": inputs["official_template_sha256"],
        "components": components,
        "files": [{"path": name, "bytes": len(payload), "sha256": checker.digest(payload)}
                  for name, payload in sorted(files.items())],
    }
    checker.verify_contents(files, manifest)
    files["manifest.json"] = encode(manifest)
    name = checker.relative_name(inputs.get("package_name", "ontolens-submission.zip"))
    if "/" in name or not name.lower().endswith(".zip"):
        raise ValueError("package_name must be a ZIP basename")
    # Check all inputs before creating output. Never overwrite an earlier review package.
    if output_dir.exists() and release.is_link(output_dir):
        raise ValueError("Output directory symlinks are forbidden")
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = release.safe_path(output_dir.resolve(), name)
    with destination.open("xb") as stream:
        with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
            for filename, payload in sorted(files.items()):
                row = ZipInfo(filename, (2020, 1, 1, 0, 0, 0))
                row.create_system = 3
                row.external_attr = 0o100644 << 16
                row.compress_type = ZIP_DEFLATED
                archive.writestr(row, payload)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--private-metadata", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        package = build_submission(args.source_commit, args.private_metadata, args.output_dir)
        print(json.dumps({"package": str(package), "sha256": checker.digest(package.read_bytes()),
                          "can_submit": False}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"passed": False, "can_submit": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
