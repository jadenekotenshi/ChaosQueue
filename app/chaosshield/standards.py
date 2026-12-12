"""Screening criteria and profiles.

Every number here is tagged FORMAL (taken from a standard that was read at its
primary source) or HEURISTIC (an additional conservative choice made for this
project; NOT defined by any standard). Reports repeat this distinction.

Sources actually read while writing this module:
  * ITU-R BT.1702-3 (11/2023), Annex 1 Guidelines 1-2, Attachment 1 (informative),
    Annex 2 (luminance model). Read from the ITU PDF.
  * WCAG 2.2 SC 2.3.1 and the glossary entries "general flash and red flash
    thresholds", "relative luminance", via the W3C Understanding 2.3.1 page.
NOT verified: Ofcom's flashing-images guidance (site refused automated access).
Nothing from Ofcom is encoded here.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

CRITERIA_VERSION = "2026-12-12"

# --- FORMAL constants -------------------------------------------------------
BT1702_SDR_PEAK_CDM2 = 200.0          # Annex 2: peak white assumed 200 cd/m2 (SDR)
BT1702_DARK_LIMIT_CDM2 = 160.0        # Guideline 1: darker image below 160 cd/m2
BT1702_DIFF_CDM2 = 20.0               # Guideline 1: >= 20 cd/m2 difference
BT1702_SCREEN_AREA_FRACTION = 0.25    # Guideline 1: >25% of the displayed screen area
WCAG_REL_DIFF = 0.10                  # 10% of max relative luminance (1.0)
WCAG_DARK_LIMIT = 0.80                # darker image relative luminance below 0.80
WCAG_AREA_FRACTION_OF_10DEG = 0.25    # 0.006 sr = 25% of a 10 degree field
# Reference geometry from the WCAG Understanding page: a 341x256 px rectangle on a
# 1024x768 screen approximates a 10 degree field (15-17" screen at 22-26").
WCAG_FIELD_FRAC_X = 341 / 1024
WCAG_FIELD_FRAC_Y = 256 / 768
WCAG_RED_RATIO = 0.8                  # R/(R+G+B) >= 0.8
WCAG_RED_DUV = 0.2                    # CIE 1976 UCS (u'v') difference > 0.2
FLASH_WINDOW_S = 1.0                  # "any one-second period"
# BT.1702: more than three flashes (a flash = pair of opposing changes) in any 1 s.
# We count opposing CHANGES: 7 changes means a fourth flash has begun.
FORMAL_CHANGES_TRIGGER = 7
EXTENDED_SEQUENCE_S = 5.0             # BT.1702 Guideline 1 note: >5 s may carry risk
# Attachment 1 to Annex 1 (informative): >5 light/dark stripe pairs;
# stationary > 40% of screen, or changing/oscillating/flashing > 25%.
PATTERN_PAIRS = 5
PATTERN_STATIONARY_FRACTION = 0.40
PATTERN_CHANGING_FRACTION = 0.25


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    version: str
    # flash counting
    changes_trigger: int = FORMAL_CHANGES_TRIGGER
    near_trigger: int = FORMAL_CHANGES_TRIGGER - 1   # CAUTION when reached with area
    window_s: float = FLASH_WINDOW_S
    # luminance flash magnitude (scaled by diff_scale; 1.0 = formal)
    diff_scale: float = 1.0
    # area
    field_frac_x: float = WCAG_FIELD_FRAC_X
    field_frac_y: float = WCAG_FIELD_FRAC_Y
    area_fraction: float = WCAG_AREA_FRACTION_OF_10DEG
    # saturated red
    red_ratio: float = WCAG_RED_RATIO
    red_duv: float = WCAG_RED_DUV
    red_min_luminance: float = 0.01      # HEURISTIC in both profiles: ignore sub-visible noise
    # patterns
    pattern_pairs: int = PATTERN_PAIRS
    pattern_stationary: float = PATTERN_STATIONARY_FRACTION
    pattern_changing: float = PATTERN_CHANGING_FRACTION
    pattern_contrast_scale: float = 1.0
    pattern_min_duration_s: float = 0.25  # HEURISTIC: ignore single-frame matches
    # names of parameters that are heuristic (not from a standard), for reports
    heuristic: tuple = field(default_factory=lambda: ("red_min_luminance", "pattern_min_duration_s",
                                                      "changes_trigger_basis"))

    def settings_hash(self) -> str:
        blob = json.dumps(asdict(self), sort_keys=True, default=str) + CRITERIA_VERSION
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


STANDARD = Profile(id="standard", label="Standard Screening", version="1")

# Enhanced Protection: everything beyond STANDARD is a HEURISTIC, not a standard.
ENHANCED = Profile(
    id="enhanced", label="Enhanced Protection", version="1",
    changes_trigger=5, near_trigger=4,          # HEURISTIC: 2.5 flashes/s
    diff_scale=0.5,                             # HEURISTIC: flag half-size luminance swings
    field_frac_x=0.2, field_frac_y=0.2,         # HEURISTIC: assume a larger / closer display
    area_fraction=0.10,                         # HEURISTIC: smaller flashing regions
    red_ratio=0.7, red_duv=0.12, red_min_luminance=0.004,   # HEURISTIC
    pattern_pairs=3, pattern_stationary=0.25, pattern_changing=0.10,  # HEURISTIC
    pattern_contrast_scale=0.5, pattern_min_duration_s=0.10,
    heuristic=("changes_trigger", "near_trigger", "diff_scale", "field_frac_x", "field_frac_y",
               "area_fraction", "red_ratio", "red_duv", "red_min_luminance", "pattern_pairs",
               "pattern_stationary", "pattern_changing", "pattern_contrast_scale",
               "pattern_min_duration_s"),
)

PROFILES = {"standard": STANDARD, "enhanced": ENHANCED}
DEFAULT_PROFILE = "enhanced"

CRITERIA_TEXT = {
    "general_flash": "ITU-R BT.1702-3 Guideline 1; WCAG 2.2 SC 2.3.1 general flash threshold",
    "red_flash": "WCAG 2.2 SC 2.3.1 red flash threshold (saturated red definition); BT.1702-3 Guideline 1",
    "pattern": "ITU-R BT.1702-3 Guideline 2 and Attachment 1 to Annex 1 (informative)",
    "extended_flash_sequence": "ITU-R BT.1702-3 Guideline 1 note on sequences over five seconds",
    "near_threshold": "Heuristic: flashing one change short of the violation count",
}
