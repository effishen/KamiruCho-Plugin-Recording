"""Build a dual-signed, source-only plugin envelope with offline publisher keys."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile

FILES = ("kamirucho.json", "worker.py", "storage.py", "capture.py", "library.py")
root = Path(__file__).resolve().parent


def build(keys, output):
    sources = {name: (root / name).read_text() for name in FILES}
    payload = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode("utf-8")
    envelope = {"payload": base64.b64encode(payload).decode("ascii")}
    with tempfile.NamedTemporaryFile(dir=output.parent) as tmp:
        tmp.write(payload)
        tmp.flush()
        for alg in ("ed25519", "mldsa65"):
            signature = subprocess.check_output([
                "openssl", "pkeyutl", "-sign", "-rawin", "-inkey",
                str(keys / ("publisher-" + alg + ".key")), "-in", tmp.name
            ], stderr=subprocess.DEVNULL)
            envelope[alg] = base64.b64encode(signature).decode("ascii")
    with output.open("x") as f:
        json.dump(envelope, f, separators=(",", ":"))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Supply the publisher key directory and a new output file.")
    build(Path(sys.argv[1]), Path(sys.argv[2]))
