"""Pinned Nexent receipt bridge installer; preflight is read-only by default.

No mode restarts services or invokes a model. Applied source is used only after
an independently authorized runtime restart. Backups stay under controlled
``.runtime`` and contain pinned SDK/bridge source snapshots, never Env/keys.
"""
from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parents[1]
SITE = "/opt/backend/.venv/lib/python3.11/site-packages"
CORE = f"{SITE}/nexent/core/agents/core_agent.py"
MANAGED = f"{SITE}/nexent/core/agents/managed_mcp.py"
OBSERVER = f"{SITE}/nexent/core/utils/observer.py"
MODULE = f"{SITE}/ontolens_nexent_receipts.py"
EXPECTED_CONTAINER = "474fcb2989d15d69f407f9ade7b688dc06f5e5324d8b210c1dc6e00a908a46ee"
EXPECTED_IMAGE = "sha256:3bff8b9d8af55d3e00743e3140e5f2f0c102abd159f0fb4abedbcf97d764d7c3"
EXPECTED_TAG = "ccr.ccs.tencentyun.com/nexent-hub/nexent:v2.6.0"
EXPECTED_HASHES = {
    CORE: "c80a78219fa887b4e6e48a3a31e4d6ba04f122523ae5f01cdeb27c2defe7f713",
    MANAGED: "b51c73be58c20bb3149fd528a4b89a2a2e34a9e1b3baaffc6ccac702163918dc",
    OBSERVER: "e82fba58f5c83aa851ea96ee0724e5ef8e41243fc85ef4906a1b9de82c8a18cb",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_identity(identity):
    expected = {"id": EXPECTED_CONTAINER, "image_id": EXPECTED_IMAGE,
                "image": EXPECTED_TAG, "running": True}
    if identity != expected:
        raise ValueError("container_identity_mismatch")


def validate_sources(files):
    if any(not isinstance(files.get(path), bytes) or digest(files[path]) != expected
           for path, expected in EXPECTED_HASHES.items()):
        raise ValueError("source_hash_mismatch")
    if files.get(MODULE) is not None:
        raise ValueError("bridge_module_already_exists")


def _function(source, name):
    matches = [node for node in ast.walk(ast.parse(source))
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    if len(matches) != 1:
        raise ValueError("patch_function_not_unique")
    return matches[0]


def patch_sources(core, managed):
    """Deterministic small edits; the caller checks exact original file hashes."""
    node = _function(core, "_wrap_tool_for_observer")
    lines = core.splitlines(keepends=True)
    first = node.body[0]
    after = first.end_lineno if (isinstance(first, ast.Expr)
                                and isinstance(first.value, ast.Constant)
                                and isinstance(first.value.value, str)) else first.lineno - 1
    lines.insert(after, "    from ontolens_nexent_receipts import wrap_tool_for_observer\n"
                 "    if wrap_tool_for_observer(tool, observer, agent_name,\n"
                 "                              argument_factory=_observer_call_arguments):\n"
                 "        return\n")
    core = "".join(lines)
    call = _function(managed, "_call_tool")
    lines = managed.splitlines(keepends=True)
    segment = "".join(lines[call.lineno - 1:call.end_lineno])
    target = "return call_future.result()"
    if segment.count(target) != 1:
        raise ValueError("patch_mcp_return_not_unique")
    segment, count = re.subn(
        r"(?m)^([ \t]*)return call_future\.result\(\)",
        lambda match: (match[1] + "from ontolens_nexent_receipts import inspect_mcp_result\n"
                       + match[1] + "return inspect_mcp_result(call_future.result())"),
        segment)
    if count != 1:
        raise ValueError("patch_mcp_return_not_unique")
    lines[call.lineno - 1:call.end_lineno] = [segment]
    managed = "".join(lines)
    wrapper = _function(managed, "_wrap_tools")
    lines = managed.splitlines(keepends=True)
    segment = "".join(lines[wrapper.lineno - 1:wrapper.end_lineno])
    # Explicit propagation also works if ThreadManager does not copy ContextVars.
    segment, count = re.subn(r"(?P<space>[ \t]*)__(?:forward)(?P<tail>,[ \t]*(?:\n| \*args))",
                            lambda match: match["space"] + "copy_context().run, __forward" + match["tail"],
                            segment)
    if count != 1:
        raise ValueError("patch_mcp_context_not_unique")
    lines[wrapper.lineno - 1:wrapper.end_lineno] = [segment]
    managed = "from contextvars import copy_context\n" + "".join(lines)
    # Preserve __future__ import placement.
    managed = managed.replace("from contextvars import copy_context\nfrom __future__ import annotations\n",
                              "from __future__ import annotations\nfrom contextvars import copy_context\n", 1)
    compile(core, CORE, "exec")
    compile(managed, MANAGED, "exec")
    return {"core": core, "managed": managed}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("mode", choices=("preflight", "apply", "restore", "upgrade"), nargs="?",
                        default="preflight")
    result.add_argument("--container", default="nexent-runtime", choices=("nexent-runtime",))
    result.add_argument("--wsl-distro", default=None,
                        help="Use the Docker engine in this WSL distribution, e.g. Ubuntu-24.04")
    return result


def _docker(args, command, *, stdin=None):
    prefix = ["wsl", "-d", args.wsl_distro, "--exec", "docker"] if args.wsl_distro else ["docker"]
    completed = subprocess.run(prefix + command, input=stdin, capture_output=True, timeout=60)
    if completed.returncode:
        # Docker diagnostics and returned Python tracebacks may include paths/data.
        raise RuntimeError("docker_command_failed")
    return completed.stdout


def identity(args):
    text = _docker(args, ["inspect", args.container, "--format",
                          "{{.Id}}|{{.Image}}|{{.Config.Image}}|{{.State.Running}}"]).decode().strip()
    parts = text.split("|")
    if len(parts) != 4:
        raise ValueError("container_identity_invalid")
    value = dict(zip(("id", "image_id", "image"), parts[:3]))
    value["running"] = parts[3] == "true"
    validate_identity(value)
    return value


def read_sources(args):
    code = ("import base64,json; from pathlib import Path; "
            f"paths={list(EXPECTED_HASHES) + [MODULE]!r}; "
            "print(json.dumps({p:base64.b64encode(Path(p).read_bytes()).decode() "
            "if Path(p).is_file() else None for p in paths}))")
    encoded = json.loads(_docker(args, ["exec", EXPECTED_CONTAINER, "python", "-c", code]))
    return {path: base64.b64decode(value, validate=True) if value is not None else None
            for path, value in encoded.items()}


def _transaction(args, old, new):
    """One guarded remote transaction; restore originals on an ordinary IO failure."""
    program = r'''
import base64, hashlib, json, os, sys, tempfile
from pathlib import Path
request = json.load(sys.stdin)
def current(path):
    return Path(path).read_bytes() if Path(path).is_file() else None
def decode(value):
    return base64.b64decode(value, validate=True) if value is not None else None
old = {p:decode(v) for p,v in request["old"].items()}
new = {p:decode(v) for p,v in request["new"].items()}
if any(current(p) != v for p,v in old.items()):
    raise RuntimeError("remote_source_changed")
for p,v in new.items():
    if v is not None:
        compile(v, p, "exec")
def write(p, data):
    if data is None:
        Path(p).unlink(missing_ok=True)
        return
    metadata = Path(p).stat() if Path(p).exists() else None
    fd, temporary = tempfile.mkstemp(prefix=".ontolens-receipt-", dir=str(Path(p).parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), metadata.st_mode & 0o777 if metadata else 0o644)
            if metadata:
                os.fchown(handle.fileno(), metadata.st_uid, metadata.st_gid)
        os.replace(temporary, p)
    finally:
        Path(temporary).unlink(missing_ok=True)
changed = []
try:
    for p,v in new.items():
        changed.append(p)
        write(p,v)
    if any(current(p) != v for p,v in new.items()):
        raise RuntimeError("post_write_mismatch")
except BaseException:
    for p in reversed(changed):
        write(p, old[p])
    raise
print(json.dumps({"verified": True}))
'''
    encode = lambda values: {p: base64.b64encode(v).decode() if v is not None else None
                             for p, v in values.items()}
    payload = json.dumps({"old": encode(old), "new": encode(new)}).encode()
    # Python program is an argument; payload enters stdin, never a shell command.
    return json.loads(_docker(args, ["exec", "-i", EXPECTED_CONTAINER, "python", "-c", program],
                              stdin=payload))


def main(argv=None):
    args = parser().parse_args(argv)
    observed_identity = identity(args)
    current = read_sources(args)
    backup = ROOT / ".runtime" / "submission-execution" / "nexent-receipts" / EXPECTED_CONTAINER
    manifest_path = backup / "manifest.json"
    if args.mode in {"restore", "upgrade"}:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("identity") != observed_identity:
            raise ValueError("backup_identity_mismatch")
        if set(manifest.get("installed_hashes", {})) != {CORE, MANAGED, MODULE}:
            raise ValueError("backup_manifest_invalid")
        if any(current.get(p) is None or digest(current[p]) != expected
               for p, expected in manifest["installed_hashes"].items()):
            raise ValueError("installed_source_changed")
        originals = {p: (backup / name).read_bytes()
                     for p, name in ((CORE, "core_agent.py"), (MANAGED, "managed_mcp.py"),
                                     (OBSERVER, "observer.py"))}
        validate_sources({**originals, MODULE: None})
        if current.get(OBSERVER) != originals[OBSERVER]:
            raise ValueError("observer_source_changed")
        if args.mode == "upgrade":
            updated = (ROOT / "src/ontolens/nexent_receipt_bridge.py").read_bytes()
            compile(updated, MODULE, "exec")
            previous = current[MODULE]
            changed = previous != updated
            if changed:
                record = backup / "bridge-upgrades" / (digest(previous) + "-" + digest(updated))
                record.mkdir(parents=True, exist_ok=False)
                (record / "previous-bridge.py").write_bytes(previous)
                (record / "previous-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                upgraded = {**manifest, "installed_hashes": {**manifest["installed_hashes"], MODULE: digest(updated)},
                            "bridge_upgraded_at": datetime.now(timezone.utc).isoformat()}
                pending = record / "upgraded-manifest.json"
                pending.write_text(json.dumps(upgraded, indent=2), encoding="utf-8")
                identity(args)
                _transaction(args, current, {MODULE: updated})
                try:
                    pending.replace(manifest_path)
                except OSError:
                    _transaction(args, {**current, MODULE: updated}, {MODULE: previous})
                    raise
            print(json.dumps({"mode": args.mode, "verified": True, "restart_required": changed,
                              "bridge_sha256": digest(updated)}))
            return 0
        _transaction(args, current, {CORE: originals[CORE], MANAGED: originals[MANAGED], MODULE: None})
        print(json.dumps({"mode": args.mode, "verified": True, "restart_required": True}))
        return 0
    validate_sources(current)
    bridge_source = (ROOT / "src/ontolens/nexent_receipt_bridge.py").read_bytes()
    compile(bridge_source, MODULE, "exec")
    patched = patch_sources(current[CORE].decode(), current[MANAGED].decode())
    new = {CORE: patched["core"].encode(), MANAGED: patched["managed"].encode(),
           MODULE: bridge_source}
    report = {"mode": args.mode, "identity": observed_identity, "source_hashes": EXPECTED_HASHES,
              "installed_hashes": {p: digest(v) for p, v in new.items()},
              "ready": True, "restart_required": args.mode == "apply"}
    if args.mode == "apply":
        # Refuse overwrite of an earlier backup: restoration must stay reproducible.
        backup.mkdir(parents=True, exist_ok=False)
        for path, name in ((CORE, "core_agent.py"), (MANAGED, "managed_mcp.py"),
                           (OBSERVER, "observer.py")):
            (backup / name).write_bytes(current[path])
        manifest_path.write_text(json.dumps({**report, "identity": observed_identity},
                                            indent=2), encoding="utf-8")
        identity(args)
        _transaction(args, current, new)
        report["verified"] = True
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        # Fixed diagnostic only; never dump arbitrary remote exceptions or Env.
        code = str(error) if type(error) in (ValueError, RuntimeError) else type(error).__name__
        print(json.dumps({"ready": False, "error": code}), file=sys.stderr)
        raise SystemExit(1)
