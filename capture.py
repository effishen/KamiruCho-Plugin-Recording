"""Receive one assigned H.264 or HEVC stream over a framed pipe and close playable MP4 segments."""
import fcntl
from itertools import chain
import json
import os
from pathlib import Path
import struct
import stat
import subprocess
import tempfile
import sys
import time
from uuid import UUID

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst
from storage import LOCAL, Fault, available, require
from worker import catalogue, ingest

Gst.init(None)
SECOND = Gst.SECOND


def notify(event, **items):
    print(json.dumps(dict(event=event, **items)), flush=True)


def room(db):
    cfg = db.execute("SELECT * FROM policy").fetchone()
    require(available(LOCAL) > cfg["reserve"] + 64 * 1024**2, "space_low")
    return cfg


def has_picture(buf, hevc):
    """A parsed AVC or HEVC access unit needs at least one coded slice."""
    ok, mapping = buf.map(Gst.MapFlags.READ)
    if not ok:
        return False
    try:
        data = mapping.data
        offset = 0
        found = False
        while offset + 4 < len(data):
            length, = struct.unpack_from(">I", data, offset)
            offset += 4
            if length == 0 or length > len(data) - offset:
                return False
            if hevc:
                found |= length >= 2 and ((data[offset] >> 1) & 63) <= 31
            elif data[offset] & 31 in (1, 2, 3, 4, 5, 19, 20, 21):
                found = True
            offset += length
        return found and offset == len(data)
    finally:
        buf.unmap(mapping)


# MP4 track matrices carry these transforms without decoding camera video.
ORIENTATIONS = {
    "normal": "",
    "rotate180": "rotate-180",
    "mirror": "flip-rotate-0",
    "vertical": "flip-rotate-180",
}


def pipeline(with_audio, prefix, orientation, hevc):
    codec, framing, sample = ("h265", "au", "hvc1") if hevc else ("h264", "nal", "avc")
    tag = ORIENTATIONS[orientation]
    transform = ("! taginject tags=image-orientation=" + tag) if tag else ""
    parts = f"""
        splitmuxsink name=out muxer="mp4mux fragment-duration=1000" max-size-time=20000000000
        appsrc name=video format=time is-live=true block=true max-bytes=4194304
        caps=video/x-{codec},stream-format=byte-stream,alignment={framing}
        ! {codec}parse name=parser config-interval=-1 ! video/x-{codec},stream-format={sample},alignment=au
        {transform} ! queue max-size-time=3000000000 ! out.video
    """
    if with_audio:
        parts += """
            appsrc name=audio format=time is-live=true block=true max-bytes=262144
            caps=application/x-rtp,media=audio,clock-rate=8000,encoding-name=PCMA
            ! rtppcmadepay ! alawdec ! audioconvert ! audioresample
            ! audio/x-raw,rate=16000,channels=1 ! avenc_aac bitrate=32000
            ! aacparse ! queue max-size-time=3000000000 ! out.audio_0
        """
    pipe = Gst.parse_launch(parts)
    # Some senders put supplemental NALs after an IDR. The parser can then
    # emit an access unit without a presentation timestamp. Keep the bitstream
    # intact and infer a missing time only on the muxing branch.
    previous = None

    def repair(_pad, info):
        nonlocal previous
        buf = info.get_buffer()
        # An EOF between a delimiter, SPS or PPS and the next picture can
        # flush only the headers. Such a buffer is not a video sample.
        if not has_picture(buf, hevc):
            return Gst.PadProbeReturn.DROP
        if buf.pts == Gst.CLOCK_TIME_NONE:
            duration = buf.duration if 0 < buf.duration < SECOND else SECOND // 15
            buf.pts = buf.dts if buf.dts != Gst.CLOCK_TIME_NONE else (
                previous + duration if previous is not None else 0)
        previous = buf.pts
        return Gst.PadProbeReturn.OK

    pipe.get_by_name("parser").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, repair)
    out = pipe.get_by_name("out")
    # Hand completed fragments to the OS even on very low bitrate streams.
    # Otherwise a whole short clip can stay in the writer's memory.
    sink = Gst.ElementFactory.make("filesink")
    require(sink is not None, "filesink")
    sink.set_property("buffer-mode", 2)  # unbuffered
    out.set_property("sink", sink)
    out.set_property("location", str(LOCAL / (prefix + "-%06d.partial")))
    return pipe


def frames():
    stream = sys.stdin.buffer
    while header := stream.read(13):
        require(len(header) == 13, "short_header")
        track, pts, size = struct.unpack(">BQI", header)
        require(track in (0, 1, 3) and 0 < size <= 8 * 1024**2, "invalid_frame")
        buf = stream.read(size)
        require(len(buf) == size, "short_frame")
        yield track, pts, buf


def random_access(frame):
    track, _, data = frame
    if track == 1:
        return False
    if track == 0:
        offset = 4 if data.startswith(b"\0\0\0\1") else 3
        return len(data) > offset and (data[offset] & 31) == 7
    # HEVC access units can start with delimiters, parameter sets or SEI.
    offset = 0
    while (p := data.find(b"\0\0\1", offset)) != -1 and p + 5 <= len(data):
        kind = (data[p + 3] >> 1) & 63
        if kind <= 31:
            return 16 <= kind <= 21
        offset = p + 5
    return False


def complete_prefix(path):
    """Keep only complete MP4 boxes through the last fragment payload."""
    size = path.lstat().st_size
    require(0 < size <= 96 * 1024**2, "invalid_partial")
    end = 0
    with path.open("rb") as f:
        while f.tell() + 8 <= size:
            offset = f.tell()
            length, kind = struct.unpack(">I4s", f.read(8))
            if length == 1:
                if offset + 16 > size:
                    break
                length, = struct.unpack(">Q", f.read(8))
            if length < f.tell() - offset or offset + length > size:
                break
            f.seek(offset + length)
            if kind == b"mdat":
                end = f.tell()
    require(end > 0, "no_fragment")
    return end


class PresentationClock:
    """Map relative video time to the local timeline once per writer."""
    def __init__(self):
        self.wall = time.time()
        self.started = time.monotonic()
        self.lead = 0.0
        self.fixed = False

    def observe(self, pts):
        # A new receiver can release buffered pictures together. Use the
        # shortest observed delivery delay during startup. Never move a
        # published boundary, or trust an arbitrary jump in the source clock.
        if self.fixed or not 0 < pts <= 3 * SECOND:
            return
        lead = pts / SECOND - (time.monotonic() - self.started)
        if self.lead < lead <= 1:
            self.lead = lead

    def interval(self, begin, finish, fps, duration_ms=None):
        if not self.fixed:
            # Timestamps mark the beginning of a picture. Fit the whole
            # picture before its observed arrival. Limit the estimate for
            # slow or unreliable frame rates.
            self.wall -= min(1.0, self.lead + min(0.1, 1 / fps))
        start = round((self.wall + begin) * 1000)
        end = round((self.wall + finish) * 1000)
        if duration_ms is not None:
            # At EOS the final picture has its own duration. Preserve the
            # complete video track, even when the source is slightly ahead.
            end = start + duration_ms
            advance = end - round(time.time() * 1000)
            if 0 < advance <= 1000 and not self.fixed:
                start -= advance
                end -= advance
            elif 0 < advance <= 500:
                # An earlier segment has pinned this start. Finish only once
                # the last sample can be indexed without dating it ahead.
                time.sleep(advance / 1000)
        self.fixed = True
        return start, max(start + 1, min(end, round(time.time() * 1000)))


def video_duration(path):
    result = subprocess.check_output([
        "/usr/bin/ffprobe", "-v", "quiet", "-protocol_whitelist", "file", "-f", "mov",
        "-select_streams", "v:0", "-show_entries", "stream=codec_name,duration",
        "-of", "json", path], timeout=2)
    video = json.loads(result)["streams"][0]
    require(video["codec_name"] in ("h264", "hevc"), "codec")
    span = round(1000 * float(video["duration"]))
    require(span > 0, "duration")
    return span


def recover(db, camera):
    """Run under the single-camera writer lock. Preserve unverified input."""
    for path in list(LOCAL.glob(".capture-" + camera + "-*.partial"))[:16]:
        try:
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode), "invalid_partial")
            length = complete_prefix(path)
            with tempfile.NamedTemporaryFile(dir=LOCAL, suffix=".repair") as fixed:
                with path.open("rb") as src:
                    left = length
                    while left:
                        chunk = src.read(min(left, 1024**2))
                        require(chunk, "short_partial")
                        fixed.write(chunk)
                        left -= len(chunk)
                fixed.flush()
                span = video_duration(fixed.name)
                end_ms = min(time.time_ns(), info.st_mtime_ns) // 1_000_000
                start_ms = end_ms - span
                ingest(db, room(db), dict(camera=camera, start=start_ms // 1000,
                                           end=(end_ms + 999) // 1000, startMs=start_ms,
                                           endMs=end_ms), Path(fixed.name))
            path.unlink()
            notify("recovered")
        except Exception:
            notify("incomplete")


def capture(camera, audio, orientation):
    prefix = ".capture-" + camera + "-" + os.urandom(8).hex()
    db = catalogue()
    room(db)
    recover(db, camera)
    source = frames()
    # Wait for a parameter set or a random-access HEVC picture. Do not
    # include audio received before the first decodable video.
    start = next((frame for frame in source if random_access(frame)), None)
    if start is None:
        db.close()
        return
    hevc = start[0] == 3
    clock = PresentationClock()
    initial = [start]
    if audio:
        # A requested audio track may not exist. An unconnected audio input
        # can produce an unreadable MP4. Bound the wait before opening it.
        audio = False
        limit = time.monotonic() + 1
        size = len(start[2])
        while time.monotonic() < limit and len(initial) < 192 and size < 4194304:
            item = next(source, None)
            if item is None:
                break
            initial.append(item)
            if item[0] == 1:
                audio = True
                break
            size += len(item[2])
        if not audio:
            notify("audio_unavailable")
    pipe = pipeline(audio, prefix, orientation, hevc)
    bus = pipe.get_bus()
    inputs = [pipe.get_by_name("video"), pipe.get_by_name("audio")]
    opened = {}
    last = [0, 0]

    draining = False
    pending = None

    def publish(path, begin, finish, final=False):
        measured = None
        if final:
            try:
                measured = video_duration(path)
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError,
                    IndexError, OverflowError, Fault):
                # Keep a completed segment if the optional timing probe fails.
                pass
        fps = 15.0
        caps = pipe.get_by_name("parser").get_static_pad("src").get_current_caps()
        if caps:
            ok, n, d = caps.get_structure(0).get_fraction("framerate")
            if ok and d and 0 < n/d <= 240:
                fps = n / d
        start_ms, end_ms = clock.interval(begin, finish, fps, measured)
        start = start_ms // 1000
        end = max(start + 1, (end_ms + 999) // 1000)
        cfg = room(db)
        reply = ingest(db, cfg, dict(camera=camera, start=start, end=end,
                                      startMs=start_ms, endMs=end_ms, fps=fps), path)
        path.unlink()
        notify("committed", id=reply["id"])

    def handle(msg):
        nonlocal pending
        if msg.type == Gst.MessageType.ERROR:
            error, detail = msg.parse_error()
            label = "no_pts" if "no PTS" in (detail or "") else "gst"
            raise Fault(f"{label}_{msg.src.get_name()}_{error.code}")
        if msg.type == Gst.MessageType.EOS:
            if pending is not None:
                publish(*pending, final=True)
            return True
        if msg.type != Gst.MessageType.ELEMENT:
            return False
        event = msg.get_structure()
        if not event or not event.get_name().startswith("splitmuxsink-fragment-"):
            return False
        path = Path(event.get_string("location"))
        require(path.parent == LOCAL and path.name.startswith(prefix), "invalid_output")
        elapsed = event.get_value("running-time") / SECOND
        if event.get_name().endswith("-opened"):
            opened[path] = elapsed
            notify("writing")
        elif event.get_name().endswith("-closed"):
            part = (path, opened.pop(path), elapsed)
            if draining:
                # EOS can flush a split followed by a short final fragment.
                # Only the last closed file gets a measured endpoint.
                if pending is not None:
                    publish(*pending)
                pending = part
            else:
                publish(*part)
        return False

    try:
        require(pipe.set_state(Gst.State.PLAYING) != Gst.StateChangeReturn.FAILURE, "pipeline")
        first = start[1]
        checked = 0
        for track, pts, data in chain(initial, source):
            require(track in (start[0], 1), "codec_changed")
            track = int(track == 1)
            if track and not audio:
                continue
            if time.monotonic() - checked > 2:
                room(db)
                checked = time.monotonic()
            buf = Gst.Buffer.new_wrapped(data)
            last[track] = max(last[track], pts - first)
            if track == 0:
                clock.observe(last[track])
            buf.pts = buf.dts = last[track]
            require(inputs[track].emit("push-buffer", buf) == Gst.FlowReturn.OK, "write")
            while msg := bus.pop():
                handle(msg)
        draining = True
        for src in inputs:
            if src is not None:
                src.emit("end-of-stream")
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            msg = bus.timed_pop(SECOND // 4)
            if msg is not None and handle(msg):
                return
        raise Fault("close_timeout")
    finally:
        pipe.set_state(Gst.State.NULL)
        db.close()


def main():
    os.umask(0o077)
    require(Path(__file__).resolve().parent == Path("/package"), "sandbox_required")
    camera = UUID(sys.argv[1]).hex
    orientation = sys.argv[3] if len(sys.argv) > 3 else "normal"
    require(orientation in ORIENTATIONS, "orientation")
    fd = os.open(LOCAL / (".writer-" + camera), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        capture(camera, sys.argv[2] == "audio", orientation)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notify("failed", reason=str(exc) if isinstance(exc, Fault) else type(exc).__name__)
        sys.exit(1)
