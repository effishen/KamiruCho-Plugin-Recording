"""One bounded recording storage request per process. See README for grants."""
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import time
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent))
import library
from storage import (ARCHIVE, LOCAL, INPUT, Fault, available, check_volume, copy,
                     directory, key, matches, metadata, pair, probe, require, segment_name, sync_dir)

MANIFEST = json.loads(Path(__file__).with_name("kamirucho.json").read_bytes())
API = 1


def log(action, result, ident="-"):
    print(f"[{int(time.time())}] recording.{action} id={ident} result={result}",
          file=sys.stderr, flush=True)


def integer(value, low, high):
    require(type(value) is int and low <= value <= high, "invalid_number")
    return value


def catalogue():
    directory(LOCAL)
    path = LOCAL / "catalogue.sqlite"
    require(not path.is_symlink(), "invalid_catalogue")
    db = sqlite3.connect(path, timeout=1, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS policy(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            hours INTEGER NOT NULL DEFAULT 168,
            reserve INTEGER NOT NULL DEFAULT 536870912,
            token TEXT NOT NULL, paired INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS clips(
            id TEXT PRIMARY KEY, camera TEXT NOT NULL,
            start INTEGER NOT NULL, end INTEGER NOT NULL,
            digest TEXT NOT NULL, bytes INTEGER NOT NULL,
            pinned INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'local',
            attempted INTEGER NOT NULL DEFAULT 0, fault TEXT
        );
        CREATE INDEX IF NOT EXISTS by_time ON clips(end,id);
        CREATE INDEX IF NOT EXISTS queue ON clips(state,attempted,end);
    """)
    db.executescript(library.SCHEMA)
    db.execute("INSERT OR IGNORE INTO policy(singleton,token) VALUES(1,?)",
               (secrets.token_hex(32),))
    return db


def clip(db, ident):
    require(isinstance(ident, str) and len(ident) == 64, "invalid_id")
    row = db.execute("SELECT * FROM library WHERE id=?", (ident,)).fetchone()
    require(row is not None, "unknown_segment")
    segment_name(row)
    return row


def ingest(db, cfg, req, source=INPUT):
    camera = UUID(req["camera"]).hex
    end = integer(req["end"], 1, int(time.time()) + (1 if source != INPUT else 0))
    start = integer(req["start"], 0, end - 1)
    start_ms = integer(req.get("startMs", start * 1000), start * 1000, start * 1000 + 999)
    end_ms = integer(req.get("endMs", end * 1000), start_ms + 1, end * 1000 + 999)
    fps = float(req.get("fps", 15))
    require(0 < fps <= 240, "invalid_timing")
    ident = key(camera, start_ms, end_ms) if "startMs" in req or "endMs" in req else key(camera, start, end)
    row = db.execute("SELECT * FROM library WHERE id=?", (ident,)).fetchone()
    if row is not None:
        matches(source, row["digest"], row["bytes"])
        if row["state"] != "archive":
            matches(LOCAL / segment_name(row), row["digest"], row["bytes"])
        else:
            check_volume(cfg["token"])
            matches(ARCHIVE / segment_name(row), row["digest"], row["bytes"])
            metadata(row)
        return {"id": ident, "state": row["state"]}
    digest, size = copy(source, LOCAL, ident + ".mp4", cfg["reserve"])
    library.index_clip(db, dict(id=ident, camera=camera, start=start, end=end,
                                digest=digest, bytes=size), start_ms, end_ms, fps)
    log("commit", "verified", ident)
    return {"id": ident, "state": "local"}


def reconcile(row, cfg, volume):
    name = segment_name(row)
    local, remote = LOCAL / name, ARCHIVE / name
    expected = row["digest"], row["bytes"]
    if not remote.exists():
        copy(local, ARCHIVE, name, cfg["reserve"], expected)
    else:
        matches(remote, *expected)
    metadata(row, create=True)
    sync_dir(ARCHIVE)
    log("archive", "verified", row["id"])
    require(check_volume(cfg["token"]) == volume, "volume_changed")
    # A crash between unlink and the database commit can leave an archive-only file.
    if not local.exists():
        return "archive"
    if not row["expire"]:
        return "both"
    checked = matches(local, *expected)
    require(os.path.samestat(checked, local.lstat()), "source_changed")
    require(check_volume(cfg["token"]) == volume, "volume_changed")
    local.unlink()
    library.remove_sidecar(row)
    sync_dir(LOCAL)
    log("evict", "verified", row["id"])
    return "archive"


def sweep(db, cfg, req):
    require(cfg["paired"], "unpaired")
    volume = check_volume(cfg["token"])
    limit = integer(req.get("limit", 64), 1, 256)
    rows = library.due(db, cfg, True, limit)
    result = {"checked": len(rows), "evicted": 0, "failed": 0}
    moved = []
    for row in rows:
        state, fault = row["state"], None
        try:
            state = reconcile(row, cfg, volume)
            if state == "archive":
                moved.append(row["id"])
                result["evicted"] += 1
        except (Fault, OSError) as exc:
            fault = str(exc) if isinstance(exc, Fault) else "storage_io"
            log("archive", fault, row["id"])
            result["failed"] += 1
        db.execute("UPDATE clips SET state=?,attempted=?,fault=? WHERE id=?",
                   (state, time.time_ns(), fault, row["id"]))
    if req.get("changes") is True:
        result["changed"] = moved
    if result["failed"]:
        return result | {"error": "archive_incomplete"}
    return result


def rotate(db, cfg, changes):
    # Local-only expiry requires explicit opt-in from the administrator.
    require(not cfg["paired"], "archive_required")
    removed = []
    for row in library.due(db, cfg, False, 128):
        path = LOCAL / segment_name(row)
        if path.exists():
            checked = matches(path, row["digest"], row["bytes"])
            require(os.path.samestat(checked, path.lstat()), "source_changed")
            path.unlink()
        library.remove_sidecar(row)
        sync_dir(LOCAL)
        db.execute("DELETE FROM clips WHERE id=?", (row["id"],))
        log("expire", "local", row["id"])
        removed.append(row["id"])
    result = {"evicted": len(removed)}
    if changes:
        result["changed"] = removed
    return result


def run(db, op, req):
    cfg = db.execute("SELECT * FROM policy").fetchone()
    if op == "check":
        import capture
        required = ("appsrc", "h264parse", "h265parse", "filesink", "taginject", "splitmuxsink", "mp4mux", "rtppcmadepay",
                    "alawdec", "audioconvert", "audioresample", "avenc_aac", "aacparse")
        require(all(capture.Gst.ElementFactory.find(name) for name in required), "codec_missing")
        return {"ready": True}
    if op == "status":
        return {"capacity": library.capacity(db), "hours": cfg["hours"], "reserveBytes": cfg["reserve"],
                "paired": bool(cfg["paired"]), "freeBytes": available(LOCAL),
                "counts": dict(db.execute("SELECT state,count(*) FROM clips GROUP BY state")),
                "faults": db.execute("SELECT count(*) FROM clips WHERE fault IS NOT NULL").fetchone()[0]}
    if op == "configure":
        hours = library.retention(req.get("hours", cfg["hours"]))
        reserve = integer(req.get("reserveBytes", cfg["reserve"]), 0, 2**63-1)
        library.configure(db, req, hours, reserve)
        return {"hours": hours, "reserveBytes": reserve}
    if op == "probe":
        result = probe(cfg["token"], cfg["paired"])
        require(result["freeBytes"] >= cfg["reserve"] + 64 * 1024**2, "space_low")
        return result
    if op == "pair":
        if cfg["paired"]:
            check_volume(cfg["token"])
        else:
            pair(cfg["token"])
            db.execute("UPDATE policy SET paired=1")
        return {"paired": True}
    if op == "ingest":
        return ingest(db, cfg, req)
    if op == "pin":
        row = clip(db, req["id"])
        require(type(req["value"]) is bool, "invalid_pin")
        require(row["state"] != "archive", "already_evicted")
        db.execute("UPDATE clips SET pinned=? WHERE id=?", (req["value"], row["id"]))
        return {"pinned": req["value"]}
    if op == "rotate":
        require(req.get("localOnly") is True, "confirmation_required")
        return rotate(db, cfg, req.get("changes") is True)
    if op == "open":
        row = clip(db, req["id"])
        name = segment_name(row)
        remote = row["state"] == "archive" or (
            row["state"] == "both" and not (LOCAL / name).is_file())
        if remote:
            check_volume(cfg["token"])
            metadata(row)
        return {"remote": remote, "camera": row["camera"], "start": row["start"], "end": row["end"],
                "startMs": row["startMs"], "endMs": row["endMs"], "fps": row["fps"],
                "digest": row["digest"], "bytes": row["bytes"]}
    if op == "sweep":
        return sweep(db, cfg, req)
    if op == "verify":
        row = clip(db, req["id"])
        name = segment_name(row)
        if row["state"] != "archive":
            matches(LOCAL / name, row["digest"], row["bytes"])
        if row["state"] != "local":
            check_volume(cfg["token"])
            matches(ARCHIVE / name, row["digest"], row["bytes"])
            metadata(row)
        return {"state": row["state"], "bytes": row["bytes"]}
    if op == "inventory":
        return library.inventory(db, req)
    if op in {"list", "timeline"}:
        return library.query(db, req, op == "timeline")
    if op == "rebuild":
        return library.rebuild(db, cfg, req.get("archive") is True, req.get("cursor", ""))
    if op == "incidents":
        return library.incidents(db)
    if op == "incident":
        return library.save_incident(db, req)
    if op == "release":
        return library.release_incident(db, req)
    if op == "owner":
        row = clip(db, req["id"])
        return {"camera": row["camera"]}
    if op == "delete":
        row = clip(db, req["id"])
        require(req.get("confirm") is True, "confirmation_required")
        require(row["state"] == "local", "archive_retained")
        require(not row["pinned"] and not db.execute(
            "SELECT 1 FROM holdings WHERE clip=?", (row["id"],)).fetchone(), "protected")
        path = LOCAL / segment_name(row)
        checked = matches(path, row["digest"], row["bytes"])
        require(os.path.samestat(checked, path.lstat()), "source_changed")
        path.unlink()
        library.remove_sidecar(row)
        sync_dir(LOCAL)
        db.execute("DELETE FROM clips WHERE id=?", (row["id"],))
        return {"removed": row["id"]}
    raise Fault("unknown_operation")


OPS = {"inventory", "probe", "timeline", "rebuild", "incidents", "incident", "release", "owner", "delete",
       "describe", "check", "pair", "configure", "ingest", "pin", "sweep", "rotate", "open", "list", "status", "verify"}


def dispatch(req):
    require(type(req) is dict and type(req.get("api")) is int and req["api"] == API, "incompatible")
    op = req.get("op")
    require(isinstance(op, str) and op in OPS, "unknown_operation")
    log(op, "started")
    if op == "describe":
        return {"id": MANIFEST["id"], "version": MANIFEST["version"]}
    # Slow archive operations cannot hold the ingest lock or a SQLite transaction.
    require(Path(__file__).resolve().parent == Path("/package"), "sandbox_required")
    db = catalogue()
    try:
        if op in {"inventory", "list", "timeline", "incidents", "owner", "status", "verify", "open", "check"}:
            return run(db, op, req)
        name = ".ingest.lock" if op == "ingest" else ".maintenance.lock"
        fd = os.open(LOCAL / name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return run(db, op, req)
        finally:
            os.close(fd)
    finally:
        db.close()


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536, "request_too_large")
        result = dispatch(json.loads(raw))
    except Fault as exc:
        result = {"error": str(exc)}
    except BlockingIOError:
        result = {"error": "busy"}
    except (sqlite3.Error, OSError):
        result = {"error": "storage_io"}
    except (TypeError, KeyError, ValueError, AttributeError, RecursionError):
        result = {"error": "invalid_request"}
    except Exception:
        result = {"error": "internal"}
    ok = "error" not in result
    log("request", result.get("error", "complete"))
    print(json.dumps({"api": API, "ok": ok, **result}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
