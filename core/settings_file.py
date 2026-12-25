"""The settings file of `Export settings` / `Apply settings` (v17L).

One slide's scientific settings as one JSON file, and how they are put on
another slide: written, read and checked, matched channel by channel by exact
name, and mapped to the new slide's channels. No Qt here -- the command line
shares it.

``parts`` holds only what was set (PARTS); a missing part was `not set`:

* ``correction``   {method_params, channel_decisions, channel_params}
* ``intensity``    {channel: {min, max, gamma}}
* ``fusion``       {draft (the fusion model's own snapshot), visibility, colors}
* ``segmentation`` {step2: {method, params}, preseg_methods: [{method, values}]}
* ``step4``        {statistics, regions, features, csv, spatialdata,
                    distribution, markers}; ``regions`` is absent when the page
                    could not offer them (no result with nuclei chosen)

Not in the file: ROIs, cores, patches, the tile grid and the choice of tiles
to skip, Step4's file prefix, paths and run references.
"""

import json
import math
import os
import re
import time

from ..config import CUCIM_SIGMA_RANGE, TOPHAT_RADIUS_RANGE
from ..utils import segmentation_param_schema as ps
from .provenance import write_json_atomic

FORMAT = "block01-settings"
VERSION = 1

#: The parts, in the order the dialogs list them.
PARTS = ("correction", "intensity", "fusion", "segmentation", "step4")

_STATISTICS = ("mean", "sum", "std", "min", "max")
_DISTRIBUTION = ("median", "p90", "p95", "gini")
_REGIONS = ("nucleus", "cytoplasm")
_FEATURES = ("morphology", "nuclear_summary")
#: Where a fusion weight comes from (core/fusion_domain.py, which needs Qt).
_ABSENT = "absent"
_PROVENANCE = (_ABSENT, "auto", "explicit", "authoritative")


class SettingsFileError(ValueError):
    """The file cannot be used; the text says why, for the user."""


# ── the slide ───────────────────────────────────────────────────────────

def slide_info(path, channels, nucleus):
    """What a file says about the slide it came from. The pixel size and the
    data type are only compared (a warning), so unknown ones are None."""
    info = {"slide": os.path.basename(str(path or "")), "pixel_size_um": None, "dtype": None,
            "channels": [str(c) for c in channels], "nucleus": str(nucleus or "")}
    try:
        from .project_identity import describe_slide
        desc = describe_slide(path)[1]
        size = desc.get("physical_size_yx_um")
        info["pixel_size_um"] = [float(v) for v in size] if size else None      # [Y, X]
        info["dtype"] = desc["dtype"]
    except Exception as exc:                                # noqa: BLE001 -- a warning less, no more
        print(f"[Settings] pixel size / data type not read: {type(exc).__name__}: {exc}")
    return info


# ── one segmentation configuration ──────────────────────────────────────

def segmentation_of(cfg):
    """`{"method", "params"}` of a Step2 configuration: what its method's
    parameter table lists, and the GPU tick. The tile grid, the skipped tiles,
    contracts and paths are left behind; None (Auto) stays None."""
    cfg = dict(cfg or {})
    method, nested = cfg.get("method"), dict(cfg.get("params") or {})
    params = {}
    for spec in ps.specs(method):
        if spec.fixed:
            continue
        params[spec.key] = nested.get(spec.key, cfg.get(spec.key, spec.default))
    gpu = cfg.get("use_gpu", nested.get("use_gpu"))
    if isinstance(gpu, bool):
        params["use_gpu"] = gpu
    return {"method": method, "params": params}


def is_default_segmentation(step2):
    """Step2 as the software starts it, with the GPU ticked."""
    params = dict(step2["params"])
    return (params.pop("use_gpu", True) and step2["method"] == ps.UI_METHODS[0]
            and params == segmentation_of({"method": ps.UI_METHODS[0]})["params"])


# ── write and read ──────────────────────────────────────────────────────

def build(source, parts):
    return {"format": FORMAT, "version": VERSION, "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": dict(source), "parts": {k: parts[k] for k in PARTS if parts.get(k)}}


def write(path, data):
    """Checked as a reader checks it, then written atomically."""
    write_json_atomic(path, check(json.loads(json.dumps(data))))


def read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise SettingsFileError(f"The file could not be read:\n{exc}") from exc
    return check(data)


def _need(ok, what):
    if not ok:
        raise SettingsFileError(f"The settings file is damaged: {what}.")


def _number(v, lo=None, hi=None):
    return (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            and (lo is None or v >= lo) and (hi is None or v <= hi))


def _names(v, allowed=None):
    return isinstance(v, list) and all(isinstance(x, str) and (allowed is None or x in allowed)
                                       for x in v)


def check(data):
    """`data`, when every value in it can be put on a page; else
    SettingsFileError. Checked whole, so applying never stops half way."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise SettingsFileError("This is not a settings file made by Export settings.")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise SettingsFileError("This is not a settings file made by Export settings.")
    if version > VERSION:
        raise SettingsFileError("This settings file was made by a newer version. Update first.")
    source, parts = data.get("source"), data.get("parts")
    _need(isinstance(source, dict) and _names(source.get("channels"))
          and isinstance(source.get("nucleus"), str), "the slide's channels are missing")
    size = source.get("pixel_size_um")
    _need(size is None or (isinstance(size, list) and len(size) == 2
                           and all(_number(v) and v > 0 for v in size)), "pixel size")
    _need(isinstance(parts, dict) and any(k in parts for k in PARTS), "it holds no settings")
    channels = set(source["channels"])
    for key, checker in (("correction", _check_correction), ("intensity", _check_intensity),
                         ("fusion", _check_fusion), ("segmentation", _check_segmentation),
                         ("step4", _check_step4)):
        if key in parts:
            _need(isinstance(parts[key], dict), key)
            try:
                checker(parts[key], channels)
            except (TypeError, KeyError) as exc:       # a list or an object where a name belongs
                raise SettingsFileError(f"The settings file is damaged: {key}.") from exc
    return data


def _check_correction(part, channels):
    ranges = {"tophat_radius": TOPHAT_RADIUS_RANGE, "cucim_sigma": CUCIM_SIGMA_RANGE}

    def params_ok(p):
        return isinstance(p, dict) and all(
            k in ranges and isinstance(v, int) and _number(v, *ranges[k]) for k, v in p.items())
    method_params = part.get("method_params")
    _need(params_ok(method_params) and len(method_params) == 2, "correction parameters")
    decisions, own = part.get("channel_decisions"), part.get("channel_params")
    _need(isinstance(decisions, dict) and set(decisions) <= channels
          and all(d in ("original", "tophat", "cucim") for d in decisions.values()),
          "correction choice per channel")
    _need(isinstance(own, dict) and set(own) <= channels and all(map(params_ok, own.values())),
          "correction parameters per channel")


def _check_intensity(part, channels):
    for ch, w in part.items():
        _need(ch in channels and isinstance(w, dict)
              and all(_number(w.get(k)) for k in ("min", "max", "gamma"))
              and w["max"] > w["min"] and w["gamma"] > 0, f"Intensity of {ch}")


def _check_fusion(part, channels):
    draft = part.get("draft")
    _need(isinstance(draft, dict), "fusion")
    groups, nucleus = draft.get("groups"), draft.get("nucleus")
    _need(isinstance(groups, dict) and all(
        isinstance(g, dict) and _number(g.get("weight")) and _names(g.get("members"), channels)
        for g in groups.values()), "fusion groups")
    weights = draft.get("group_weights")
    _need(isinstance(weights, dict) and all(
        isinstance(w, dict) and all(map(_number, w.values())) for w in weights.values()),
        "fusion weights")
    _need(isinstance(nucleus, dict) and nucleus.get("channel") in channels
          and _number(nucleus.get("weight")), "nucleus channel")
    _need(_names(draft.get("enabled"), channels), "fusion channels")
    for key, ok in (("provenance", lambda v: v in _PROVENANCE), ("channel_weight", _number)):
        _need(isinstance(draft.get(key), dict) and all(map(ok, draft[key].values())), f"fusion {key}")
    _need(isinstance(part.get("visibility"), dict)
          and all(isinstance(v, bool) for v in part["visibility"].values()), "channel ticks")
    _need(isinstance(part.get("colors"), dict) and all(
        isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in part["colors"].values()),
        "channel colours")


def _check_method(method):
    if method not in ps.UI_METHODS:
        raise SettingsFileError(f"This version does not offer the segmentation method '{method}'.")


def _check_value(spec, value):
    if value is None:
        return spec.auto
    if spec.kind == "switch":
        return isinstance(value, bool)
    if spec.kind == "str":
        return isinstance(value, str) and (not spec.fixed or value == spec.default)
    return _number(value, spec.lo, spec.hi) and (spec.kind != "int" or float(value).is_integer())


def _check_segmentation(part, _channels):
    _need("step2" in part or "preseg_methods" in part, "segmentation")
    if "step2" in part:
        step2 = part["step2"]
        _need(isinstance(step2, dict) and isinstance(step2.get("params"), dict), "segmentation")
        _check_method(step2.get("method"))
        specs = {s.key: s for s in ps.specs(step2["method"]) if not s.fixed}
        for key, value in step2["params"].items():
            _need(isinstance(value, bool) if key == "use_gpu"
                  else key in specs and _check_value(specs[key], value), f"segmentation {key}")
        _need(set(specs) <= set(step2["params"]), "segmentation parameters")
    if "preseg_methods" in part:
        _need(isinstance(part["preseg_methods"], list), "pre-segmentation methods")
        for entry in part["preseg_methods"]:
            _need(isinstance(entry, dict) and isinstance(entry.get("values"), dict),
                  "pre-segmentation methods")
            _check_method(entry.get("method"))
            specs = {s.key: s for s in ps.specs(entry["method"])}
            for key, values in entry["values"].items():
                _need(key in specs and isinstance(values, list) and values
                      and (len(values) == 1 or specs[key].listable)
                      and all(_check_value(specs[key], v) for v in values),
                      f"pre-segmentation {key}")


def _check_step4(part, channels):
    for key, allowed in (("statistics", _STATISTICS), ("features", _FEATURES),
                         ("distribution", _DISTRIBUTION), ("markers", channels)):
        _need(_names(part.get(key), allowed), f"Step4 {key}")
    _need("regions" not in part or _names(part["regions"], _REGIONS), "Step4 regions")
    _need(all(isinstance(part.get(k), bool) for k in ("csv", "spatialdata")), "Step4 outputs")


# ── channels ────────────────────────────────────────────────────────────

def fusion_is_set(fusion):
    """Whether any marker takes part, is shown, or was ever given a weight."""
    draft = fusion["draft"]
    nucleus = draft["nucleus"]["channel"]
    return bool(_fusion_channels(fusion) - {nucleus})


def _fusion_channels(fusion):
    draft = fusion["draft"]
    return ({draft["nucleus"]["channel"]} | set(draft["enabled"])
            | {ch for ch, on in fusion["visibility"].items() if on}
            | {ch for ch, p in draft["provenance"].items() if p != _ABSENT})


def nucleus_of(data):
    """The source slide's nucleus channel, which must always be matched."""
    fusion = data["parts"].get("fusion")
    return fusion["draft"]["nucleus"]["channel"] if fusion else data["source"]["nucleus"]


def carrying(data, parts):
    """The source channels that carry something in the ticked `parts`, in the
    source slide's order: only these need a channel on the new slide."""
    have = {k: data["parts"][k] for k in parts if k in data["parts"]}
    out = set()
    if "correction" in have:
        c = have["correction"]
        out |= {ch for ch, d in c["channel_decisions"].items() if d != "original"}
        out |= {ch for ch, p in c["channel_params"].items() if p}
    if "intensity" in have:
        out |= set(have["intensity"])
    if "fusion" in have:
        out |= _fusion_channels(have["fusion"])
    if "step4" in have:
        out |= set(have["step4"]["markers"])
    return [ch for ch in data["source"]["channels"] if ch in out]


def only_here(data, mapping, channels):
    """The new slide's channels the file says nothing about."""
    known = set(data["source"]["channels"]) | set(mapping.values())
    return [ch for ch in channels if ch not in known]


def map_to_slide(data, parts, answers, channels, nucleus=""):
    """The ticked `parts` in the new slide's channel names; `nucleus` is the
    new slide's nucleus channel now (the Fusion part brings the file's).

    `answers` gives every carrying channel that has no channel of the same
    name here its channel, or None for `Leave out`. A channel only the new
    slide has takes no part in the fusion and gets no background correction;
    its Intensity is not mentioned, so it stays as it is."""
    channels = [str(c) for c in channels]
    mapping = {}
    for ch in carrying(data, parts):
        target = ch if ch in channels else answers[ch]
        if target is None and ch == nucleus_of(data):
            raise SettingsFileError(f"The nucleus channel {ch} needs a channel on this slide.")
        if target is not None:
            if (target not in channels or target in mapping.values()
                    or (target != ch and target == nucleus and ch != nucleus_of(data))):
                raise SettingsFileError(f"{ch} cannot be put on {target}.")
            mapping[ch] = target
    # a channel of the same name that carries nothing keeps what little it has
    for ch in data["source"]["channels"]:
        if ch in channels and ch not in mapping and ch not in mapping.values():
            mapping[ch] = ch

    def renamed(values):
        return {mapping[ch]: v for ch, v in values.items() if ch in mapping}
    out = {}
    have = {k: data["parts"][k] for k in parts if k in data["parts"]}
    if "correction" in have:
        # The nucleus is never corrected. A marker of the file that is this
        # slide's nucleus by the same name would lose its correction: refused.
        here = mapping[nucleus_of(data)] if "fusion" in have else nucleus
        lost = [ch for ch in carrying(data, ["correction"]) if mapping.get(ch) == here]
        if lost:
            raise SettingsFileError(
                f"{lost[0]} has a background correction in the file, but it is this slide's "
                "nucleus channel, which is not corrected.\n\nUntick Background correction"
                + (", or tick Fusion too: it brings the file's nucleus channel."
                   if "fusion" in data["parts"] else "."))
        c = have["correction"]
        out["correction"] = {
            "method_params": dict(c["method_params"]),
            "channel_decisions": dict({ch: "original" for ch in channels},
                                      **renamed(c["channel_decisions"])),
            "channel_params": renamed(c["channel_params"])}
    if "intensity" in have:
        out["intensity"] = {ch: dict(w, auto=False) for ch, w in renamed(have["intensity"]).items()}
    if "fusion" in have:
        out["fusion"] = _map_fusion(have["fusion"], mapping, renamed, channels)
    if "segmentation" in have:
        out["segmentation"] = have["segmentation"]
    if "step4" in have:
        out["step4"] = dict(have["step4"], markers=[mapping[ch] for ch in have["step4"]["markers"]
                                                    if ch in mapping])
    return json.loads(json.dumps(out))


def _map_fusion(fusion, mapping, renamed, channels):
    draft = fusion["draft"]
    nucleus = mapping[draft["nucleus"]["channel"]]
    groups = {name: {"weight": g["weight"],
                     "members": [mapping[ch] for ch in g["members"]
                                 if ch in mapping and mapping[ch] != nucleus]}
              for name, g in draft["groups"].items()}
    weights = {name: renamed(draft["group_weights"].get(name) or {}) for name in groups}
    # Every other marker of the slide joins the first group unweighted and
    # not taking part, so that ticking it later works as on any slide.
    placed = {ch for g in groups.values() for ch in g["members"]}
    rest = [ch for ch in channels if ch != nucleus and ch not in placed]
    if rest and not groups:
        groups["markers"], weights["markers"] = {"weight": 1.0, "members": []}, {}
    if rest:
        first = next(iter(groups))
        groups[first]["members"] += rest
        weights[first].update({ch: 0.0 for ch in rest})
    return {
        "draft": {"groups": groups, "group_weights": weights,
                  "nucleus": {"channel": nucleus, "weight": draft["nucleus"]["weight"]},
                  "enabled": sorted(mapping[ch] for ch in draft["enabled"] if ch in mapping),
                  "provenance": renamed(draft["provenance"]),
                  "channel_weight": renamed(draft["channel_weight"])},
        "visibility": dict({ch: False for ch in channels}, **renamed(fusion["visibility"])),
        "colors": renamed(fusion["colors"])}
