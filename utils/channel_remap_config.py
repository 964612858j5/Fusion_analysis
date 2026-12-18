"""
block01/utils/channel_remap_config.py — v13.1 channel remap config schema.

Load / save / validate the `segmentation_preprocess_config` used by the v13.1
manual channel remap path. See
docs/v13_1_channel_conditioning/02_PIPELINE_ARCHITECTURE.md (config separation)
and 05_DATA_PROVENANCE_AND_H5AD.md (used_for must be segmentation_only).

This config drives segmentation conditioning ONLY. It must never be used as the
default h5ad expression source. The `used_for` field makes that explicit and is
forced to "segmentation_only" on normalize.
"""

from __future__ import annotations

import json
import os

CONFIG_VERSION = "v13.1"
CONFIG_MODE = "manual_remap"
AUTO_ALGORITHM = "qupath_percentile"
USED_FOR = "segmentation_only"
DEFAULT_AUTO_SATURATION = 0.1

# Registered provenance values for a preview remap config's `created_from_step`
# — the GUI surface that authored it. Enumerated (not ad-hoc free strings) so
# v14.5 promotion can recognize each producer explicitly. This is a pure-data
# constant layer: it must never import promotion / resolver / Step2 runtime.
#   step1_5_channel_conditioning — legacy Step1.5 page (kept internal in v14)
#   step0_channel_conditioning   — v14 Step0 Setup & Preprocessing workbench
CREATED_FROM_STEP1_5_CONDITIONING = "step1_5_channel_conditioning"
CREATED_FROM_STEP0_CONDITIONING = "step0_channel_conditioning"
CREATED_FROM_STEPS = frozenset({
    CREATED_FROM_STEP1_5_CONDITIONING,
    CREATED_FROM_STEP0_CONDITIONING,
})


def is_registered_created_from_step(value):
    """True if `value` is a known/enumerated preview-config provenance string."""
    return value in CREATED_FROM_STEPS

# Source / intensity provenance. Min/Max parameters are meaningless without
# knowing what intensity space they live in (normalized display vs raw vs
# corrected-native float). Every config records this. Conservative defaults
# mark a config preview-only and the intensity space unknown until the producer
# (e.g. Step3) states otherwise. See
# docs/v13_1_channel_conditioning/05_DATA_PROVENANCE_AND_H5AD.md.
_SOURCE_POLICY_DEFAULTS = {
    "source": "unknown",            # who produced it, e.g. step3_current_roi
    "intensity_space": "unknown",   # e.g. corrected_zarr_native_float
    "normalization": "unknown",     # e.g. none / minmax_per_read
    "scope": "unknown",             # e.g. roi_preview
    "preview_only": True,           # not yet guaranteed Step2-ready
    # ── Step3<->Step2 source alignment (Phase 2.1c) ──────────────────
    # The remap Min/Max live in the PRE-REMAP source intensity space. A config
    # is only Step2-ready when Step3 calibrated on the same pre-remap source
    # that Step2 will read (native/corrected float, normalize=False), AND Step2
    # runtime integration exists. See
    # docs/v13_1_channel_conditioning/10_STEP3_STEP2_SOURCE_ALIGNMENT.md.
    "step2_pre_remap_source": "unknown",      # source Step2 will read pre-remap
    "calibration_source_matches_step2": False,  # marker source == Step2 source?
    # How the marker channels align with the Step2 source (Phase 2.1d):
    #   single_native_source        — all markers, one native source, matched
    #   per_channel_native          — valid per-channel native mix, all matched
    #   partial_or_preview_fallback — >=1 marker preview-only/mismatched
    #   none                        — no markers
    "source_alignment_mode": "unknown",
    "step2_ready": False,           # always False until Step2 integration lands
    "alignment_note": (
        "step2_ready stays false until Step2 runtime integration is "
        "implemented. calibration_source_matches_step2 reports only whether the "
        "marker pre-remap source matches the expected Step2 source."
    ),
    "note": (
        "Min/Max are in the intensity_space named here. A preview_only config "
        "is not guaranteed to match the Step2 segmentation input."
    ),
}

# Per-channel parameter defaults for a freshly added channel. min/max are None
# until set manually or via Auto (then frozen to concrete numbers).
_CHANNEL_DEFAULTS = {
    "enabled": True,
    "min": None,
    "max": None,
    "brightness": 0.0,
    "contrast": 1.0,
    "gamma": 1.0,
    "opacity": 1.0,
    "weight": 1.0,
    "auto": False,
}

# Numeric per-channel keys and their (lo, hi) sane bounds for validation.
# None bound means "unbounded on that side".
_NUMERIC_BOUNDS = {
    "brightness": (-1.0, 1.0),
    "contrast": (0.0, None),
    "gamma": (0.0, None),
    "opacity": (0.0, 1.0),
    "weight": (0.0, None),
}


def default_channel_remap_params():
    """Return a fresh copy of the per-channel parameter defaults."""
    return dict(_CHANNEL_DEFAULTS)


def normalize_channel_remap_params(params):
    """Return a full, type-coerced per-channel params dict.

    Fills missing keys from defaults, coerces numeric fields to float (leaving
    min/max as None if unset), and coerces the boolean flags. Unknown keys are
    preserved (forward-compat) but not validated.
    """
    out = dict(_CHANNEL_DEFAULTS)
    if params:
        out.update(params)

    for key in ("min", "max"):
        if out[key] is not None:
            out[key] = float(out[key])
    for key in ("brightness", "contrast", "gamma", "opacity", "weight"):
        out[key] = float(out[key])
    for key in ("enabled", "auto"):
        out[key] = bool(out[key])
    return out


def default_source_policy():
    """Return a fresh copy of the conservative source-policy defaults."""
    return dict(_SOURCE_POLICY_DEFAULTS)


def normalize_source_policy(policy):
    """Return a full source_policy, filling missing keys from defaults."""
    out = dict(_SOURCE_POLICY_DEFAULTS)
    if policy:
        out.update(policy)
    for key in ("preview_only", "calibration_source_matches_step2", "step2_ready"):
        out[key] = bool(out.get(key, _SOURCE_POLICY_DEFAULTS[key]))
    for key in ("source", "intensity_space", "normalization", "scope",
                "step2_pre_remap_source", "source_alignment_mode"):
        out[key] = str(out.get(key, "unknown"))
    return out


def default_channel_remap_config(channel_names=None):
    """Build a default top-level config, optionally seeding channel entries."""
    channels = {}
    for name in (channel_names or []):
        channels[str(name)] = default_channel_remap_params()
    return {
        "version": CONFIG_VERSION,
        "mode": CONFIG_MODE,
        "auto_algorithm": AUTO_ALGORITHM,
        "auto_saturation": DEFAULT_AUTO_SATURATION,
        "used_for": USED_FOR,
        "source_policy": default_source_policy(),
        "channels": channels,
    }


def normalize_channel_remap_config(config):
    """Return a normalized copy of a full config.

    Forces the provenance-critical fields (version/mode/auto_algorithm/used_for)
    and normalizes every channel's params. `used_for` is always forced to
    "segmentation_only" — remapped intensity is never an expression source.
    """
    cfg = dict(config or {})
    cfg["version"] = cfg.get("version", CONFIG_VERSION) or CONFIG_VERSION
    cfg["mode"] = cfg.get("mode", CONFIG_MODE) or CONFIG_MODE
    cfg["auto_algorithm"] = cfg.get("auto_algorithm", AUTO_ALGORITHM) or AUTO_ALGORITHM
    cfg["auto_saturation"] = float(cfg.get("auto_saturation", DEFAULT_AUTO_SATURATION))
    cfg["used_for"] = USED_FOR  # forced — segmentation only
    cfg["source_policy"] = normalize_source_policy(cfg.get("source_policy"))

    if "rois" in cfg:
        cfg.pop("channels", None)
        rois = cfg["rois"]
        if isinstance(rois, dict):
            cfg["rois"] = {
                str(rid): {
                    **entry,
                    "name": str(entry.get("name") or ""),
                    "channels": {
                        str(name): normalize_channel_remap_params(params)
                        for name, params in (entry.get("channels") or {}).items()
                    },
                } if isinstance(entry, dict) and isinstance(entry.get("channels"), dict)
                else entry
                for rid, entry in rois.items()
            }
    else:
        channels = cfg.get("channels", {}) or {}
        cfg["channels"] = {
            str(name): normalize_channel_remap_params(p)
            for name, p in channels.items()
        }
    return cfg


def validate_channel_remap_config(config):
    """Validate a config. Returns a list of error strings (empty == valid).

    Checks structure, used_for, and per-channel parameter sanity, including the
    critical `max > min` rule (a degenerate window produces a zero conditioning
    image — see core/channel_remap.py).
    """
    errors = []
    if not isinstance(config, dict):
        return ["config must be a dict"]

    if config.get("used_for", USED_FOR) != USED_FOR:
        errors.append(
            f"used_for must be '{USED_FOR}' (remapped intensity is "
            f"segmentation-only, never an expression source)"
        )

    sat = config.get("auto_saturation", DEFAULT_AUTO_SATURATION)
    try:
        sat = float(sat)
        if not (0.0 <= sat < 50.0):
            errors.append("auto_saturation must be in [0, 50)")
    except (TypeError, ValueError):
        errors.append("auto_saturation must be a number")

    # source_policy is required: Min/Max are ambiguous without an intensity
    # space. It must at least declare preview_only.
    policy = config.get("source_policy", None)
    if not isinstance(policy, dict):
        errors.append(
            "config missing 'source_policy' (records source / intensity_space "
            "/ preview_only — Min/Max are ambiguous without it)")
    elif "preview_only" not in policy:
        errors.append("source_policy missing 'preview_only'")
    elif bool(policy.get("step2_ready", False)) and bool(policy.get("preview_only", True)):
        # A config cannot be both preview_only and Step2-ready.
        errors.append(
            "source_policy inconsistent: step2_ready=true requires "
            "preview_only=false")

    if "rois" in config:
        rois = config["rois"]
        if not isinstance(rois, dict):
            return errors + ["'rois' must be a dict of region_id -> record"]
        for rid, entry in rois.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("channels"), dict):
                errors.append(f"ROI '{rid}': expected a record with channels")
                continue
            child = dict(config)
            child.pop("rois")
            child["channels"] = entry["channels"]
            errors.extend(f"ROI '{rid}': {error}"
                          for error in validate_channel_remap_config(child))
        return errors

    channels = config.get("channels", None)
    if channels is None:
        errors.append("config missing 'channels'")
        return errors
    if not isinstance(channels, dict):
        return errors + ["'channels' must be a dict of name -> params"]

    for name, params in channels.items():
        if not isinstance(params, dict):
            errors.append(f"channel '{name}': params must be a dict")
            continue

        for key, (lo, hi) in _NUMERIC_BOUNDS.items():
            if key not in params:
                continue
            try:
                val = float(params[key])
            except (TypeError, ValueError):
                errors.append(f"channel '{name}': {key} must be a number")
                continue
            if lo is not None and val < lo:
                errors.append(f"channel '{name}': {key}={val} below min {lo}")
            if hi is not None and val > hi:
                errors.append(f"channel '{name}': {key}={val} above max {hi}")

        mn = params.get("min", None)
        mx = params.get("max", None)
        if mn is not None and mx is not None:
            try:
                if float(mx) <= float(mn):
                    errors.append(
                        f"channel '{name}': max ({mx}) must be > min ({mn}); "
                        f"a degenerate window yields a zero conditioning image"
                    )
            except (TypeError, ValueError):
                errors.append(f"channel '{name}': min/max must be numbers")

    return errors


def load_channel_remap_config(path):
    """Load and normalize a config from a JSON file.

    Raises FileNotFoundError if missing, ValueError if it fails validation.
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(f"channel remap config not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    cfg = normalize_channel_remap_config(raw)
    errors = validate_channel_remap_config(cfg)
    if errors:
        raise ValueError(
            "invalid channel remap config:\n  " + "\n  ".join(errors)
        )
    return cfg


def save_channel_remap_config(config, path):
    """Normalize, validate, and write a config to JSON. Returns the saved dict.

    Creates parent directories as needed. Raises ValueError if invalid (we do
    not persist invalid configs — they would silently corrupt segmentation).
    """
    cfg = normalize_channel_remap_config(config)
    errors = validate_channel_remap_config(cfg)
    if errors:
        raise ValueError(
            "refusing to save invalid channel remap config:\n  "
            + "\n  ".join(errors)
        )

    # atomic (docs/v17_review_fixes_plan.md §4): rewritten in place
    from ..core import provenance as prov
    prov.write_json_atomic(path, cfg)
    return cfg


def channel_remap_config_hash(config):
    """Stable short hash of a (normalized) config — for run provenance."""
    import hashlib
    cfg = normalize_channel_remap_config(config)
    blob = json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]

