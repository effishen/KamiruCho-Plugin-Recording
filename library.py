"""Clip indexing, storage accounting and investigation records."""
import json
import re
import time
from uuid import UUID, uuid4

from storage import (ARCHIVE, LOCAL, Fault, check_volume, key, matches, regular,
                     require, segment_name, write_bytes)

SCHEMA = """
    CREATE TABLE IF NOT EXISTS timing (
        id TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, fps REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS incidents (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, note TEXT NOT NULL,
        created INTEGER NOT NULL, updated INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS holdings (
        incident TEXT REFERENCES incidents(id) ON DELETE CASCADE,
        clip TEXT NOT NULL REFERENCES clips(id) ON DELETE RESTRICT,
        PRIMARY KEY(incident,clip)
    );
    CREATE INDEX IF NOT EXISTS by_clip ON holdings(clip);
    CREATE INDEX IF NOT EXISTS by_camera ON clips(camera, end, start);
    CREATE TABLE IF NOT EXISTS limits (
        camera TEXT PRIMARY KEY, hours INTEGER NOT NULL, quota INTEGER NOT NULL
    );
    CREATE VIEW IF NOT EXISTS library AS
        SELECT c.*,coalesce(t.start_ms,c.start*1000) AS startMs,
            coalesce(t.end_ms,c.end*1000) AS endMs,coalesce(t.fps,15.0) AS fps,
            EXISTS(SELECT 1 FROM holdings WHERE clip=c.id) AS held
        FROM clips c LEFT JOIN timing t ON c.id=t.id;
"""

FIELDS = "id,camera,start,end,startMs,endMs,fps,bytes,pinned,held,state,fault"


def clock():
    return int(time.time())


def number(value, low, high):
    require(type(value) is int and low <= value <= high, "invalid_number")
    return value


def cameras(req, key, maximum=64):
    values = req.get(key)
    if values is None:
        return None
    require(type(values) is list and len(values) <= maximum, "too_many_cameras")
    return list(dict.fromkeys(UUID(v).hex for v in values))


def index_clip(db, row, start_ms, end_ms, fps):
    name = segment_name(row)
    spec = {k: row[k] for k in ("id", "camera", "start", "end", "digest", "bytes")}
    spec.update(schema=1, startMs=start_ms, endMs=end_ms, fps=fps)
    write_bytes(LOCAL, name + ".json", (json.dumps(spec, sort_keys=True) + "\n").encode("ascii"))
    insert(db, spec, "local")


def insert(db, spec, state):
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""INSERT INTO clips(id,camera,start,end,digest,bytes,state)
                       VALUES(:id,:camera,:start,:end,:digest,:bytes,:state)""",
                   {**spec, "state": state})
        db.execute("INSERT INTO timing VALUES(:id,:startMs,:endMs,:fps)", spec)
        db.commit()
    except Exception:
        db.rollback()
        raise


def remove_sidecar(row):
    (LOCAL / (segment_name(row) + ".json")).unlink(missing_ok=True)


def rebuild(db, cfg, remote, cursor):
    """Incrementally reindex previously untracked files. Never replace known rows."""
    root = ARCHIVE if remote else LOCAL
    if remote:
        check_volume(cfg["token"])
    require(isinstance(cursor, str) and (not cursor or re.fullmatch("[0-9a-f]{64}", cursor)),
            "invalid_cursor")
    import heapq
    names = heapq.nsmallest(257, (p.name for p in root.glob("*.mp4")
                                  if re.fullmatch("[0-9a-f]{64}[.]mp4", p.name) and p.stem > cursor))
    added = failed = seen = 0
    last = ""
    started = time.monotonic()
    for name in names[:256]:
        last = name[:-4]
        if not db.execute("SELECT 1 FROM clips WHERE id=?", (last,)).fetchone():
            try:
                with regular(root / (name + ".json")) as f:
                    data = json.loads(f.read(4097))
                require(data["schema"] == 1 or (remote and data["schema"] == 2), "unknown_format")
                camera = UUID(data["camera"]).hex
                start = number(data["start"], 0, clock() + 60)
                end = number(data["end"], start + 1, start + 86400)
                size = number(data["bytes"], 1, 2**34)
                start_ms = number(data.get("startMs", start*1000), start*1000, start*1000+999)
                end_ms = number(data.get("endMs", end*1000), start_ms + 1, end*1000+999)
                fps = float(data.get("fps", 15))
                require(0 < fps <= 240 and camera == data["camera"], "invalid_timing")
                require(last == key(camera, start_ms, end_ms) or
                        (last == key(camera, start, end) and start_ms == start*1000 and end_ms == end*1000),
                        "id_mismatch")
                digest = data["sha256" if remote else "digest"]
                require(data.get("id", last) == last and data.get("file", name) == name,
                        "invalid_id")
                matches(root / name, digest, size)
                if remote:
                    check_volume(cfg["token"])
                insert(db, dict(id=last, camera=camera, start=start, end=end, digest=digest,
                                bytes=size, startMs=start_ms, endMs=end_ms, fps=fps),
                       "archive" if remote else "local")
                # A recovered entry has lost its hold history. Protect it first.
                db.execute("UPDATE clips SET pinned=1 WHERE id=?", (last,))
                added += 1
            except (OSError, ValueError, TypeError, KeyError, Fault):
                failed += 1
        seen += 1
        if time.monotonic() - started > 4:
            break
    return dict(checked=seen, recovered=added, failed=failed, cursor=last if len(names)>seen else "")


def retention(value, inherit=False):
    require(type(value) is int and (value in (24, 72, 168, 336) or (inherit and value == 0)),
            "invalid_number")
    return value


def configure(db, req, hours, reserve):
    policies = req.get("limits", {})
    require(isinstance(policies, dict) and len(policies) <= 128, "invalid_limits")
    limits = [(UUID(cam).hex, retention(v.get("hours", 0), inherit=True),
               number(v.get("quotaBytes", 0), 0, 2**56)) for cam, v in policies.items()]
    db.execute("BEGIN IMMEDIATE")
    try:
        if "limits" in req:
            db.execute("DELETE FROM limits")
            db.executemany("INSERT INTO limits VALUES(?,?,?)", limits)
        db.execute("UPDATE policy SET hours=?,reserve=?", (hours, reserve))
        db.commit()
    except Exception:
        db.rollback()
        raise


def capacity(db):
    rows = db.execute("""
        SELECT camera, count(*) AS count, min(start) AS oldest, max(end) AS newest,
               sum(iif(state='archive',0,bytes)) AS localBytes,
               sum(iif(state='local',0,bytes)) AS archiveBytes,
               sum(iif(state!='archive' AND (pinned OR held),bytes,0)) AS protectedBytes,
               sum(bytes) AS totalBytes, sum(endMs-startMs) AS durationMs,
               coalesce(max(quota),0) AS quotaBytes
        FROM library LEFT JOIN limits USING(camera) GROUP BY camera""")
    return [dict(row) for row in rows]


def due(db, cfg, remote, limit):
    """Respect pins and holds. Prefer expiry to quota eviction, oldest first."""
    now = clock()
    states = "'both','local'" if remote else "'local'"
    # Only verified local copies that can actually be evicted count towards
    # reclaimable bytes. Every new archive copy is still checked in reconcile.
    rows = db.execute(f"""
        WITH visible AS (
            SELECT library.*, coalesce(nullif(hours,0),?) AS retention,
              coalesce(quota,0) AS max_bytes,
              sum(bytes) OVER (PARTITION BY camera) AS used,
              coalesce(sum(iif(pinned OR held,0,bytes)) OVER (
                PARTITION BY camera ORDER BY end,id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
              ),0) AS older FROM library LEFT JOIN limits USING(camera) WHERE state IN ({states})
        ), eligible AS (
            SELECT *, NOT (pinned OR held) AND (end<=?-retention*3600 OR
               (max_bytes>0 AND used-older>max_bytes)) AS expire FROM visible
        )
        SELECT * FROM eligible WHERE (? AND state='local') OR expire
        ORDER BY (attempted>0 AND fault IS NOT NULL),expire DESC,end,id LIMIT ?
        """, (cfg["hours"], now, remote, limit))
    return rows.fetchall()


def inventory(db, req):
    """Enumerate eligible clips newest first, without opening any media or mounts."""
    subjects = cameras(req, "allowed", 128)
    require(subjects is not None and type(req.get("archive")) is bool, "invalid_scope")
    limit = number(req.get("limit", 1024), 1, 2048)
    params = [*subjects, number(req.get("since", 0), 0, 2**48)]
    clauses = ["camera IN (" + ",".join("?" for _ in subjects) + ")", "end>=?"]
    if not req["archive"]:
        # Clips on both volumes can be read from the local copy.
        clauses.append("state!='archive'")
    before = req.get("before")
    if before is not None:
        require(type(before) is list and len(before) == 2 and type(before[1]) is str
                and re.fullmatch("[0-9a-f]{64}", before[1]), "invalid_cursor")
        clauses.append("(end,id)<(?,?)")
        params.extend((number(before[0], 0, 2**48), before[1]))
    sql = ("SELECT id,camera,start,end,state='archive' FROM clips INDEXED BY by_time WHERE "
           + " AND ".join(clauses) + " ORDER BY end DESC,id DESC LIMIT ?")
    rows = db.execute(sql, (*params, limit+1)).fetchall()
    page = [tuple(row) for row in rows[:limit]]
    cursor = [page[-1][3], page[-1][0]] if len(rows)>limit else None
    return dict(clips=page, before=cursor)


def query(db, req, timeline):
    offset = number(req.get("offset", 0), 0, 2**40)
    limit = number(req.get("limit", 64), 1, 6000 if timeline else 256)
    since = number(req.get("since", 0), 0, 2**48)
    until = number(req.get("until", 2**48), since, 2**48)
    clauses = ["endMs>?", "startMs<?"]
    params = [since * 1000, until * 1000]
    subjects = cameras(req, "allowed")
    if subjects is not None:
        clauses.append("camera IN (" + ",".join("?" for _ in subjects) + ")")
        params.extend(subjects)
    if req.get("camera"):
        clauses.append("camera=?")
        params.append(UUID(req["camera"]).hex)
    if req.get("pinned") is True:
        clauses.append("(pinned=1 OR held=1)")
    if req.get("incident"):
        clauses.append("id IN (SELECT clip FROM holdings WHERE incident=?)")
        params.append(UUID(req["incident"]).hex)
    select = "SELECT " + FIELDS + " FROM library WHERE " + " AND ".join(clauses)
    rows = db.execute(select + " ORDER BY start DESC,id LIMIT ? OFFSET ?",
                      (*params, limit+1, offset)).fetchall()
    return dict(clips=[dict(row) for row in rows[:limit]], more=len(rows)>limit)


def incidents(db):
    items = db.execute("""
        SELECT i.*,min(c.start) AS start,max(c.end) AS end,count(*) AS clips,
        sum(c.bytes) AS bytes FROM incidents i JOIN holdings h ON i.id=h.incident
        JOIN clips c ON h.clip=c.id GROUP BY i.id ORDER BY updated DESC LIMIT 500
    """)
    return {"incidents": [dict(row) for row in items]}


def save_incident(db, req):
    ident = UUID(req["id"]).hex if req.get("id") else uuid4().hex
    title = req["title"].strip()
    note = req.get("note", "").strip()
    require(0 < len(title) <= 120 and len(note) <= 4000, "invalid_note")
    keys = req.get("clips")
    require(keys is None or type(keys) is list and 0 < len(keys) <= 256, "invalid_count")
    if keys is not None:
        require(len(set(keys)) == len(keys), "duplicates")
        for key in keys:
            require(re.fullmatch("[0-9a-f]{64}", key) and
                    db.execute("SELECT 1 FROM clips WHERE id=?", (key,)).fetchone(), "unknown_clip")
    if req.get("id"):
        require(db.execute("SELECT 1 FROM incidents WHERE id=?", (ident,)).fetchone(),
                "unknown_incident")
    else:
        require(keys, "empty_incident")
    now = clock()
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""INSERT INTO incidents VALUES(?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, note=excluded.note, updated=excluded.updated""",
                   (ident, title, note, now, now))
        if keys is not None:
            db.execute("DELETE FROM holdings WHERE incident=?", (ident,))
            db.executemany("INSERT INTO holdings VALUES(?,?)", [(ident, key) for key in keys])
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"id": ident}


def release_incident(db, req):
    ident = UUID(req["id"]).hex
    require(req.get("confirm") is True, "confirmation_required")
    db.execute("DELETE FROM incidents WHERE id=?", (ident,))
    return {"removed": ident}
