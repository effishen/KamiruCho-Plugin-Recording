"""Storage primitives for dedicated, exclusive directory grants."""
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import secrets
import tempfile

LOCAL = Path("/media")
ARCHIVE = Path("/archive")
INPUT = Path("/input")
MARKER = ".kamirucho-volume"
CHUNK = 1024 * 1024


class Fault(Exception):
    """Only constant, safe codes may cross the process boundary."""


def require(condition, code):
    if not condition:
        raise Fault(code)


def directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode), "invalid_directory")
    return info.st_dev, info.st_ino


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    f = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        f.close()
        raise Fault("not_regular")
    return f


def available(root):
    space = os.statvfs(root)
    return space.f_bavail * space.f_frsize


def transfer(src, dst=None):
    digest = hashlib.sha256()
    size = 0
    while chunk := src.read(CHUNK):
        if dst is not None:
            dst.write(chunk)
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def matches(path, digest, size):
    with regular(path) as src:
        require(transfer(src) == (digest, size), "integrity")
        return os.fstat(src.fileno())


def link_or_rename(source, target):
    """Publish without replacement, including shares without hard links."""
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in (errno.ENOSYS, errno.ENOTSUP, errno.EXDEV, errno.EPERM, errno.EACCES):
            raise
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        # RENAME_NOREPLACE is the only safe rename mode for shared storage.
        if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1):
            code = ctypes.get_errno()
            raise OSError(code, "atomic_publish")


def probe(token, paired):
    """Exercise actual commit semantics without sending a clip or pairing."""
    identity = directory(ARCHIVE)
    require(identity != directory(LOCAL), "overlap")
    if paired or (ARCHIVE / MARKER).exists():
        check_volume(token)
    else:
        require(not any(ARCHIVE.iterdir()), "destination_not_empty")
    name = ".kc-check-" + secrets.token_hex(20)
    data = secrets.token_bytes(8192)
    write_bytes(ARCHIVE, name, data)
    path = ARCHIVE / name
    try:
        with regular(path) as f:
            require(f.read(len(data)+1) == data, "probe_integrity")
        require(directory(ARCHIVE) == identity, "volume_changed")
    finally:
        path.unlink()
        sync_dir(ARCHIVE)
    return {"freeBytes": available(ARCHIVE), "sameDevice": identity[0] == directory(LOCAL)[0]}


def publish(root, name, write, expected=None):
    """Flush, re-read and link atomically. Existing names are never replaced."""
    with tempfile.NamedTemporaryFile(dir=root, prefix=".kc-", suffix=".partial",
                                     delete=False) as stage:
        tmp = Path(stage.name)
        try:
            digest, size = write(stage)
            require(size > 0, "empty")
            if expected is not None:
                require((digest, size) == expected, "integrity")
            stage.flush()
            os.fsync(stage.fileno())
            matches(tmp, digest, size)
            target = root / name
            stage.close()
            try:
                link_or_rename(tmp, target)
            except FileExistsError:
                pass
            matches(target, digest, size)
            tmp.unlink(missing_ok=True)
            sync_dir(root)
            return digest, size
        finally:
            tmp.unlink(missing_ok=True)


def copy(source, root, name, reserve, expected=None):
    with regular(source) as stream:
        size = os.fstat(stream.fileno()).st_size
        require(size > 0, "empty")
        require(available(root) >= size + reserve, "space_low")

        def write(stage):
            result = transfer(stream, stage)
            require(result[1] == size, "size_changed")
            return result

        return publish(root, name, write, expected)


def check_volume(token):
    try:
        identity = directory(ARCHIVE)
        require(identity != directory(LOCAL), "overlap")
        with regular(ARCHIVE / MARKER) as f:
            require(f.read(65) == token.encode("ascii"), "wrong_volume")
        return identity
    except OSError:
        raise Fault("archive_offline") from None


def write_bytes(root, name, data):
    def write(stage):
        return hashlib.sha256(data).hexdigest(), stage.write(data)

    publish(root, name, write)


def key(camera, start, end):
    return hashlib.sha256(f"{camera}/{start}/{end}".encode()).hexdigest()


def metadata(row, create=False):
    name = segment_name(row) + ".json"
    record = {"schema": 1, "file": segment_name(row), "camera": row["camera"],
              "start": row["start"], "end": row["end"], "bytes": row["bytes"],
              "sha256": row["digest"]}
    if row["id"] != key(row["camera"], row["start"], row["end"]):
        require(row["id"] == key(row["camera"], row["startMs"], row["endMs"]), "invalid_timing")
        record.update(schema=2, startMs=row["startMs"], endMs=row["endMs"], fps=row["fps"])
    data = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
    if create and not (ARCHIVE / name).exists():
        write_bytes(ARCHIVE, name, data)
    with regular(ARCHIVE / name) as f:
        require(f.read(len(data) + 1) == data, "metadata_integrity")


def pair(token):
    require(directory(ARCHIVE) != directory(LOCAL), "overlap")
    if not (ARCHIVE / MARKER).exists():
        require(not any(ARCHIVE.iterdir()), "destination_not_empty")
        write_bytes(ARCHIVE, MARKER, token.encode("ascii"))
    check_volume(token)


def segment_name(row):
    ident = row["id"]
    require(re.fullmatch("[0-9a-f]{64}", ident), "invalid_id")
    return ident + ".mp4"
