"""End-to-end scans of real encoded files (needs ffmpeg). Files are generated here;
nobody has to look at them."""
import shutil, subprocess
from pathlib import Path
import pytest
from app.chaosshield import scan, standards as S
from app.chaosshield.media import Limits

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
LIM = Limits(nice=0)


def ff(args, out):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, str(out)],
                       capture_output=True)
    assert r.returncode == 0, r.stderr.decode()[-400:]
    return out


def lavfi_video(tmp_path, name, expr, dur=3, fps=30, extra=()):
    return ff(["-f", "lavfi", "-i", f"color=c=black:s=320x180:r={fps}:d={dur}",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % dur,
               "-vf", f"geq=lum='{expr}':cb=128:cr=128,format=yuv420p", "-c:v", "libx264", "-crf", "8",
               "-c:a", "aac", "-shortest", *extra], tmp_path / name)


def scan_path(p, profile=S.ENHANCED, tmp=None):
    ad = (tmp / (p.stem + ".m4a")) if tmp else None
    return scan.scan_file(p, profile, audio_dest=ad, limits=LIM)


def test_strobing_video_is_blocked_and_audio_extracted(tmp_path):
    p = lavfi_video(tmp_path, "flash.mp4", "255*lt(mod(T*8,2),1)")      # 4 flashes/s
    r = scan_path(p, S.STANDARD, tmp_path)
    assert r["status"] == scan.BLOCKED and not r["video_playback_eligible"]
    assert r["hazards"][0]["category"] == "general_flash"
    assert r["audio_only_available"] and (tmp_path / "flash.m4a").exists()
    assert r["analysis_completeness"] >= 0.97 and r["frames_analyzed"] >= 85
    assert r["media_sha256"] and r["engine_version"] and r["profile"]["settings_hash"]


def test_static_video_passes_but_only_passed_is_eligible(tmp_path):
    p = lavfi_video(tmp_path, "still.mp4", "128")
    r = scan_path(p, S.ENHANCED, tmp_path)
    assert r["status"] == scan.PASSED and r["video_playback_eligible"] is True
    assert r["hazards"] == [] and r["analysis_completeness"] >= 0.97


def test_variable_frame_rate_file(tmp_path):
    # drop 2 of every 3 frames at flash-rate-by-time 4Hz -> still 4 flashes/s by timestamps
    p = lavfi_video(tmp_path, "vfr.mp4", "255*lt(mod(T*8,2),1)", dur=4, fps=60,
                    extra=["-vf", "select='not(mod(n,2))',geq=lum='255*lt(mod(T*8,2),1)':cb=128:cr=128,format=yuv420p",
                           "-fps_mode", "vfr"])
    r = scan_path(p, S.STANDARD)
    assert r["status"] in (scan.BLOCKED, scan.PASSED, scan.SCAN_FAILED)   # must not crash
    if r["status"] != scan.SCAN_FAILED:
        assert r["frames_analyzed"] > 20


def test_audio_only_file(tmp_path):
    p = ff(["-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac"], tmp_path / "a.m4a")
    r = scan_path(p)
    assert r["status"] == scan.AUDIO_ONLY and r["audio_only_available"] and not r["video_playback_eligible"]


def test_corrupt_media_fails_closed(tmp_path):
    p = lavfi_video(tmp_path, "ok.mp4", "128", dur=2)
    data = bytearray(p.read_bytes()); mid = len(data) // 2
    data[mid:mid + 4000] = b"\x00" * 4000
    bad = tmp_path / "bad.mp4"; bad.write_bytes(bytes(data))
    r = scan_path(bad)
    assert r["status"] in (scan.SCAN_FAILED, scan.UNSUPPORTED) and not r["video_playback_eligible"]


def test_truncated_media_fails_closed(tmp_path):
    p = lavfi_video(tmp_path, "ok2.mp4", "128", dur=2)
    cut = tmp_path / "cut.mp4"; cut.write_bytes(p.read_bytes()[: p.stat().st_size // 2])
    r = scan_path(cut)
    assert r["status"] in (scan.SCAN_FAILED, scan.UNSUPPORTED) and not r["video_playback_eligible"]


def test_garbage_and_wrong_container_unsupported(tmp_path):
    g = tmp_path / "g.mp4"; g.write_bytes(b"not media at all" * 100)
    assert scan_path(g)["status"] == scan.UNSUPPORTED
    pl = tmp_path / "x.m3u8"; pl.write_text("#EXTM3U\n#EXTINF:1,\n/etc/hosts\n")
    r = scan_path(pl)
    assert r["status"] == scan.UNSUPPORTED and not r["video_playback_eligible"]


def test_hdr_and_wide_gamut_unsupported(tmp_path):
    tags = "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc"
    p = ff(["-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=2", "-vf", tags + ",format=yuv420p",
            "-c:v", "libx264", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-color_primaries", "bt2020"], tmp_path / "hdr.mp4")
    r = scan_path(p)
    assert r["status"] == scan.UNSUPPORTED and "HDR" in r["error"]
    # BT.2020 matrix with no transfer tag must also be refused
    q = ff(["-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=2", "-vf",
            "setparams=colorspace=bt2020nc,format=yuv420p", "-c:v", "libx264", "-colorspace", "bt2020nc"],
           tmp_path / "wide.mp4")
    assert scan_path(q)["status"] == scan.UNSUPPORTED


def test_too_long_unsupported(tmp_path):
    p = lavfi_video(tmp_path, "long.mp4", "128", dur=3)
    r = scan.scan_file(p, S.ENHANCED, limits=Limits(nice=0, max_duration_s=1))
    assert r["status"] == scan.UNSUPPORTED


def test_report_has_required_fields(tmp_path):
    p = lavfi_video(tmp_path, "f.mp4", "128", dur=2)
    r = scan_path(p, submission_id=1, media_id=2, job_id=3) if False else scan.scan_file(
        p, S.ENHANCED, limits=LIM, submission_id=1, media_id=2, job_id=3)
    for k in ("submission_id", "media_id", "job_id", "media_sha256", "engine_version", "profile", "status",
              "duration_s", "frame_rate", "frames_analyzed", "analysis_completeness", "hazards",
              "completed_at", "error", "video_playback_eligible", "audio_only_available", "disclaimer"):
        assert k in r, k
