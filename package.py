"""Prepare an API 1 worker. The server repeats validation before activation."""
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time


def emit(msg):
    print(f"[{int(time.time())}] extension.{msg}", flush=True)


def sources(root, modules):
    files = {}
    for name in ["kamirucho.json", "worker.py", *modules]:
        if name in files or (name != "kamirucho.json" and not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,59}\.py", name)):
            raise ValueError("invalid source name")
        path = root / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 380000:
            raise ValueError("source")
        files[name] = path.read_text(encoding="utf-8")
        if name.endswith(".py"):
            ast.parse(files[name])
    m = json.loads(files["kamirucho.json"])
    if not (m["entryPoint"] == "worker.py" and m["apiMin"] <= 1 <= m["apiMax"]
            and m["packageType"] in ("plugin", "driver")
            and m["id"].startswith(m["publisher"] + ".")
            and m["updateSource"].lower().startswith("https://github.com/" + m["publisher"] + "/")
            and isinstance(m["configuration"], dict)
            and isinstance(m["gui"], list)
            and isinstance(m["capabilities"], list)
            and isinstance(m["platforms"], list)
            and isinstance(m["dependencies"], list)
            and 5 <= m["resources"]["cpuPercent"] <= 100
            and 48 <= m["resources"]["memoryMiB"] <= 1536):
        raise ValueError("manifest")
    payload = json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > 380000 or len(files) > 24:
        raise ValueError("size")
    return payload


def build(root, modules, output):
    payload = sources(root, modules)
    digest = hashlib.sha256(payload).hexdigest()
    emit("checked payload sha256=" + digest)
    if output is None:
        return
    envelope = {"payload": base64.b64encode(payload).decode("ascii"), "sha256": digest}
    data = json.dumps(envelope, separators=(",", ":")).encode()
    if len(data) > 262144:
        raise ValueError("size")
    with output.open("xb") as dst:
        dst.write(data)
    emit("created file sha256=" + hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) != 2:
        raise SystemExit("Supply a new output file.")
    try:
        build(Path(__file__).resolve().parent, ["storage.py", "capture.py", "library.py"], Path(sys.argv[1]))
    except Exception:
        emit("failed check sources, manifest and new output file")
        sys.exit(1)
