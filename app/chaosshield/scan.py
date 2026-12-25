"""Scan one media file end to end and produce a structured ChaosShield report."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import branding
from . import ENGINE_VERSION, standards as S
from .analyzer import AnalysisError, Screener
from .media import Limits, MediaError, decode_frames, extract_audio, probe, sha256_file

# screening states (stored separately from queue / payment / moderation status)
PENDING, ACQUIRING, SCANNING = "PENDING", "ACQUIRING_MEDIA", "SCANNING"
PASSED, CAUTION, BLOCKED = "PASSED", "CAUTION", "BLOCKED"
SCAN_FAILED, UNSUPPORTED, AUDIO_ONLY = "SCAN_FAILED", "UNSUPPORTED", "AUDIO_ONLY"
FINAL = {PASSED, CAUTION, BLOCKED, SCAN_FAILED, UNSUPPORTED, AUDIO_ONLY}

DISCLAIMER = branding.text("ChaosShield reduces risk; it is not a medical device and does not guarantee that "
                           "any video is safe. It has not been validated against a professional analyser.")
COMPLETENESS_MIN = 0.97


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def base_report(profile: S.Profile, sha: str, **ids) -> dict:
    return {
        **ids,
        "media_sha256": sha,
        "engine_version": ENGINE_VERSION,
        "criteria_version": S.CRITERIA_VERSION,
        "profile": {"id": profile.id, "label": profile.label, "version": profile.version,
                    "settings_hash": profile.settings_hash(),
                    "heuristic_parameters": list(profile.heuristic) if profile.id != "standard" else
                    ["red_min_luminance", "pattern_min_duration_s"]},
        "status": PENDING, "video_playback_eligible": False, "audio_only_available": False,
        "duration_s": None, "frame_rate": None, "frames_expected": None, "frames_analyzed": 0,
        "analysis_completeness": 0.0, "hazards": [], "cautions": [],
        "error": None, "completed_at": None, "disclaimer": DISCLAIMER,
    }


def scan_file(path: Path, profile: S.Profile, audio_dest: Path | None = None, limits: Limits = Limits(),
              progress=None, throttle=None, **ids) -> dict:
    """Never raises for bad media: returns a report with a failing status instead."""
    sha = sha256_file(path)
    rep = base_report(profile, sha, **ids)
    try:
        pr = probe(path, limits)
    except MediaError as e:
        return _finish(rep, SCAN_FAILED, error=str(e))
    rep["duration_s"], rep["frame_rate"] = round(pr.duration_s, 3), round(pr.fps, 3)
    rep["media_kind"], rep["container"] = pr.kind, pr.format_name
    if pr.kind == "unsupported":
        return _finish(rep, UNSUPPORTED, error=pr.reason)
    if pr.kind == "audio":
        rep["audio_only_available"] = True
        return _finish(rep, AUDIO_ONLY)
    rep["frames_expected"] = pr.expected_frames
    sc = Screener(profile)
    stats: dict = {}
    try:
        for i, (frame, t) in enumerate(decode_frames(path, pr.video_index, pr.duration_s, limits, stats)):
            sc.feed(frame, t)
            if i % 30 == 0:
                if progress:
                    progress(min(0.99, (t / pr.duration_s) if pr.duration_s else 0))
                if throttle:
                    throttle()
        res = sc.finish()
    except (MediaError, AnalysisError) as e:
        return _finish(rep, SCAN_FAILED, error=str(e))
    except Exception as e:     # anything unexpected must still fail closed
        return _finish(rep, SCAN_FAILED, error=f"Unexpected analysis error: {type(e).__name__}")

    n = res["frames_analyzed"]
    span = (res["last_pts_s"] - res["first_pts_s"]) + res["median_frame_interval_s"]
    coverage = span / pr.duration_s if pr.duration_s else 0.0
    exp_ratio = (n / pr.expected_frames) if pr.expected_frames else 1.0
    rep["frames_analyzed"] = n
    rep["analysis_completeness"] = round(min(coverage, exp_ratio, 1.0), 4)
    rep["formal_hazard_count"] = len(res["formal_events"])
    if coverage < COMPLETENESS_MIN or exp_ratio < COMPLETENESS_MIN or n != stats.get("frames_decoded"):
        return _finish(rep, SCAN_FAILED, error=f"Incomplete analysis (coverage {coverage:.2%}, "
                                               f"frames {n}/{pr.expected_frames})")
    rep["hazards"] = [e for e in res["events"] if e["severity"] == "hazard"]
    rep["cautions"] = [e for e in res["events"] if e["severity"] == "caution"]
    if pr.has_audio and audio_dest is not None:
        rep["audio_only_available"] = extract_audio(path, audio_dest, limits)
    elif pr.has_audio:
        rep["audio_only_available"] = True
    if progress:
        progress(1.0)
    status = BLOCKED if rep["hazards"] else CAUTION if rep["cautions"] else PASSED
    return _finish(rep, status)


def _finish(rep: dict, status: str, error: str | None = None) -> dict:
    rep["status"] = status
    rep["error"] = error
    rep["video_playback_eligible"] = status == PASSED
    rep["completed_at"] = _now()
    return rep
