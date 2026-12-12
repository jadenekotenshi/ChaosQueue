"""Safe media inspection and decoding for ChaosShield.

Submissions are untrusted. Rules enforced here:
  * subprocesses are invoked with argument lists, never through a shell
  * ffmpeg/ffprobe are restricted to the `file` protocol (no network, no playlists
    pulling in other files) and only whitelisted container formats are accepted
  * every frame is decoded (no frame skipping) with real presentation timestamps
  * any decode error, missing frame or short duration fails the scan (fail closed)
  * decoding runs at reduced priority with a timeout
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .analyzer import FRAME_H, FRAME_W

VIDEO_FORMATS = {"mov", "mp4", "matroska", "webm"}
AUDIO_FORMATS = {"mp3", "wav", "flac", "ogg", "mov", "mp4", "matroska", "webm", "aac", "opus"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
ERROR_RE = re.compile(r"error while decoding|invalid data|corrupt|concealing|missing reference|"
                      r"non-existing|truncated|damaged", re.I)
PTS_RE = re.compile(r"pts_time:\s*(-?[0-9.eE+-]+)")


class MediaError(Exception):
    """Media cannot be fully and reliably decoded."""


@dataclass
class Limits:
    max_duration_s: float = 20 * 60
    max_pixels: int = 3840 * 2160
    probe_timeout_s: int = 30
    decode_timeout_factor: float = 12.0     # decode must finish within factor*duration (+60s)
    nice: int = 10
    threads: int = 2
    hwaccel: str = "none"                   # "none" (default, most predictable) | "videotoolbox"


@dataclass
class Probe:
    kind: str                       # video | audio | unsupported
    reason: str = ""
    duration_s: float = 0.0
    fps: float = 0.0
    width: int = 0
    height: int = 0
    expected_frames: int = 0
    video_index: int = -1
    has_audio: bool = False
    format_name: str = ""
    extra: dict = field(default_factory=dict)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _preexec(nice: int):
    def fn():
        try:
            os.nice(nice)
        except OSError:
            pass
    return fn


def _rate(s: str) -> float:
    try:
        a, b = s.split("/")
        return float(a) / float(b) if float(b) else 0.0
    except Exception:
        return 0.0


def probe(path: Path, limits: Limits = Limits()) -> Probe:
    cmd = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
           "-show_format", "-show_streams", "-i", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=limits.probe_timeout_s,
                             preexec_fn=_preexec(limits.nice), check=False)
    except subprocess.TimeoutExpired:
        return Probe("unsupported", "ffprobe timed out")
    except FileNotFoundError:
        raise MediaError("ffprobe is not installed")
    if out.returncode != 0:
        return Probe("unsupported", "Not a readable media file")
    try:
        info = json.loads(out.stdout)
    except ValueError:
        return Probe("unsupported", "Unreadable media metadata")
    fmt = info.get("format", {})
    names = set((fmt.get("format_name") or "").split(","))
    streams = info.get("streams", [])
    vids = [s for s in streams if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    try:
        dur = float(fmt.get("duration") or 0)
    except ValueError:
        dur = 0.0
    p = Probe("unsupported", duration_s=dur, has_audio=bool(auds), format_name=fmt.get("format_name", ""))
    if dur <= 0:
        p.reason = "Unknown or zero duration"
        return p
    if dur > limits.max_duration_s:
        p.reason = f"Longer than the {int(limits.max_duration_s // 60)} minute limit"
        return p
    if not vids:
        if not auds:
            p.reason = "No audio or video stream"
        elif not (names & AUDIO_FORMATS):
            p.reason = f"Unsupported container ({fmt.get('format_name')})"
        else:
            p.kind = "audio"
        return p
    if not (names & VIDEO_FORMATS):
        p.reason = f"Unsupported container ({fmt.get('format_name')})"
        return p
    if len(vids) > 1:
        p.reason = "More than one video stream"
        return p
    v = vids[0]
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    p.width, p.height, p.video_index = w, h, int(v["index"])
    p.fps = _rate(v.get("avg_frame_rate", "0/0")) or _rate(v.get("r_frame_rate", "0/0"))
    if w <= 0 or h <= 0 or w * h > limits.max_pixels:
        p.reason = "Unsupported or oversized video dimensions"
        return p
    if (v.get("color_transfer") in HDR_TRANSFERS or v.get("color_primaries") == "bt2020"
            or v.get("color_space") in ("bt2020nc", "bt2020c")):
        # We only model SDR BT.709/sRGB. Anything signalling HDR or wide gamut is not
        # screened (it would be measured wrongly), so it fails closed.
        p.reason = "HDR / wide-gamut (BT.2020) video is not supported yet (cannot be screened reliably)"
        return p
    if v.get("field_order") not in (None, "progressive", "unknown"):
        p.reason = "Interlaced video is not supported yet"
        return p
    try:
        nb = int(v.get("nb_frames") or 0)
    except ValueError:
        nb = 0
    p.expected_frames = nb or int(round(dur * p.fps))
    p.kind = "video"
    p.extra = {"codec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"),
               "color_space": v.get("color_space"), "color_transfer": v.get("color_transfer")}
    return p


def decode_frames(path: Path, video_index: int, duration_s: float, limits: Limits = Limits(), stats: dict | None = None):
    """Yield (frame[180,320,3] uint8, pts_seconds) for EVERY decoded video frame."""
    stats = stats if stats is not None else {}
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info", "-xerror",
           "-protocol_whitelist", "file", "-threads", str(limits.threads)]
    if limits.hwaccel == "videotoolbox":
        cmd += ["-hwaccel", "videotoolbox"]
    cmd += ["-i", str(path), "-map", f"0:{video_index}", "-an", "-sn", "-dn",
            "-fps_mode", "passthrough",
            "-vf", f"scale={FRAME_W}:{FRAME_H}:flags=area:in_range=auto:out_range=full,format=rgb24,showinfo",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            preexec_fn=_preexec(limits.nice))
    pts: list[float] = []
    issues: list[str] = []

    def read_err():
        for raw in iter(proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace")
            m = PTS_RE.search(line)
            if m and "showinfo" in line:
                pts.append(float(m.group(1)))
            elif ERROR_RE.search(line):
                issues.append(line.strip()[:200])

    th = threading.Thread(target=read_err, daemon=True)
    th.start()
    size = FRAME_W * FRAME_H * 3
    deadline = time.monotonic() + limits.decode_timeout_factor * duration_s + 60
    n = 0
    try:
        while True:
            if time.monotonic() > deadline:
                raise MediaError("Decoding timed out")
            buf = proc.stdout.read(size)
            if not buf:
                break
            if len(buf) != size:
                raise MediaError("Truncated frame at end of decode")
            waited = 0.0
            while len(pts) <= n:
                if not th.is_alive() or waited > 10:
                    raise MediaError("Frame timestamps missing")
                time.sleep(0.001); waited += 0.001
            yield np.frombuffer(buf, np.uint8).reshape(FRAME_H, FRAME_W, 3), pts[n]
            n += 1
        proc.wait(timeout=30)
        th.join(timeout=10)
    except BaseException:
        proc.kill()
        raise
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close(); proc.stderr.close()
    stats.update(frames_decoded=n, timestamps=len(pts), issues=issues, returncode=proc.returncode)
    if proc.returncode != 0:
        raise MediaError(f"Decoder reported an error (exit {proc.returncode})")
    if issues:
        raise MediaError(f"Decoder reported {len(issues)} problem(s): {issues[0]}")
    if n == 0:
        raise MediaError("No frames decoded")
    if len(pts) != n:
        raise MediaError("Frame/timestamp count mismatch")


def extract_audio(path: Path, dest: Path, limits: Limits = Limits()) -> bool:
    """Write an audio-only copy (AAC in .m4a). Returns False if there is no audio."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error", "-xerror",
           "-protocol_whitelist", "file", "-y", "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
           "-c:a", "aac", "-b:a", "192k", "-f", "ipod", str(dest)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300, preexec_fn=_preexec(limits.nice))
    except subprocess.TimeoutExpired:
        dest.unlink(missing_ok=True)
        return False
    if r.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        dest.unlink(missing_ok=True)
        return False
    return True
