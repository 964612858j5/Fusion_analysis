"""Step1's whole-slide composition: N channel tiles into one picture.

Block C of `docs/step1_rework_plan.md`. Block B decided which pixels each
channel may show and delivered them one channel at a time; this turns a set of
them into the Overlay or the Fusion the user asked for.

THE FORMULAE ARE NOT REWRITTEN HERE. Overlay is
`core.channel_remap.apply_channel_remap` per channel, scaled by its weight,
tinted and summed by `tint_and_sum_grays` -- the same two calls
`core.preview_compose.overlay_rgb_u8` makes, so the patch preview and the
whole slide cannot drift apart. Fusion is `core.fusion_engine.fuse_channels`
followed by the engine's own `to_rgb`. A channel at weight <= 0 is DROPPED
from the overlay rather than multiplied by zero, and a channel absent from
`signals` is skipped by the fusion rather than treated as dark: both are the
existing contracts, and both are gated.

THE WINDOW IS THE SHARED STATE'S. Nothing here computes an automatic one: no
percentile, no `compute_qupath_auto_minmax`, no `_norm`. The caller passes the
three numbers it read from `ChannelDisplayState` (B.3), and a channel with no
window is not composed at all -- it is named in `missing_windows` so the host
can ask for a seed.

ABSENCE SURVIVES COMPOSITION. Block B marks "no pixels here" with NaN; a tile
composed from channels that are all absent at a pixel stays absent there, and
the RGBA alpha is 0. A pixel where at least one channel has data is opaque,
and the channels that are absent contribute nothing to it.
"""

import numpy as np

from ..core.channel_remap import apply_channel_remap, tint_and_sum_grays
from ..core.fusion_engine import FusionEngine, fuse_channels

#: What `compose` was asked for.
MODE_OVERLAY = "overlay"
MODE_FUSION = "fusion"


def _remap_params(mapping):
    """The three numbers as `apply_channel_remap` wants them.

    Brightness and contrast are pinned at the neutral 0.0 / 1.0 -- the same
    pin `core.tissue_compose` documents -- because those are the values at
    which a remap IS a display window.
    """
    lo, hi, gamma = mapping
    return {"min": float(lo), "max": float(hi), "gamma": float(gamma),
            "brightness": 0.0, "contrast": 1.0}


def channel_signal(values, valid, mapping):
    """One channel's [0, 1] signal, with its absent pixels as zeros.

    The remap is the product's own (`apply_channel_remap`), which already
    maps a non-finite pixel to 0; `valid` is carried separately so the caller
    can tell "absent" from "dark", which the pixels alone cannot.
    """
    values = np.asarray(values, np.float32)
    signal = np.asarray(apply_channel_remap(values, _remap_params(mapping)),
                        np.float32)
    if valid is not None:
        signal = np.where(np.asarray(valid, bool), signal, 0.0)
    return signal


def _valid_union(tiles):
    union = None
    for _values, valid in tiles.values():
        if valid is None:
            continue
        union = valid.copy() if union is None else (union | valid)
    return union


def _rgba(rgb, valid):
    """An HxWx4 uint8 picture: absent pixels transparent, the rest opaque."""
    rgb = np.asarray(rgb, np.uint8)
    out = np.zeros(rgb.shape[:2] + (4,), np.uint8)
    out[..., :3] = rgb
    out[..., 3] = 255 if valid is None else np.where(valid, 255, 0)
    return out


def overlay_channels(weights):
    """Which channels an overlay draft actually composes from.

    The weight <= 0 rule, said once so the planner and the composition agree:
    a dropped channel is not read, not mapped and not summed.
    """
    return {str(ch) for ch, weight in dict(weights or {}).items()
            if float(weight or 0.0) > 0.0}


def fusion_channels(groups, group_weights, nucleus):
    """Which channels a fusion draft actually composes from.

    THE SAME DROP RULE AS THE OVERLAY, on the three places a fusion weight
    lives. `fuse_channels` already refuses a channel at `w <= 0`, multiplies a
    group by `gw` and a nucleus by `nuc_w`, so leaving these channels out is
    pixel-identical -- a zero group contributes `clip(0 * Sum)` = 0 to a MAX
    over non-negative groups, and a zero nucleus contributes zeros either way.
    What changes is that they are no longer READ from disk and no longer put
    through `apply_channel_remap`, which is the contract C.3 gate 8 states.

    A channel enabled at an explicit 0.0 keeps its participation and its
    weight -- that is the domain model's answer, not this function's. It
    simply contributes no pixels while it is at 0.0.
    """
    wanted = set()
    weights = dict(group_weights or {})
    for name, channel_weights in dict(groups or {}).items():
        if float(weights.get(name, 1.0) or 0.0) <= 0.0:
            continue
        for channel, weight in dict(channel_weights or {}).items():
            if float(weight or 0.0) > 0.0:
                wanted.add(str(channel))
    if nucleus and nucleus[0] and float(nucleus[1] or 0.0) > 0.0:
        wanted.add(str(nucleus[0]))
    return wanted


def compose_overlay(tiles, weights, colors, mappings):
    """The additive overlay, through the same two calls the patch preview uses.

    `tiles` is `{channel: (values, valid)}`; `weights`, `colors` and
    `mappings` are the answers the callers read from the owners. Returns
    `(rgba, valid, missing_windows)`.
    """
    grays, tints, missing = {}, {}, []
    for channel, (values, valid) in tiles.items():
        weight = float(weights.get(channel, 0.0) or 0.0)
        if weight <= 0.0:
            # DROPPED, not multiplied by zero: `overlay_rgb_u8`'s own rule,
            # and the reason a zero-weight channel is never mapped at all.
            continue
        mapping = mappings.get(channel)
        if mapping is None:
            missing.append(channel)
            continue
        gray = channel_signal(values, valid, mapping)
        grays[channel] = gray if weight >= 1.0 else gray * weight
        tints[channel] = colors.get(channel, (1.0, 1.0, 1.0))

    union = _valid_union({ch: tiles[ch] for ch in grays})
    if not grays:
        return None, union, missing
    rgb = tint_and_sum_grays(grays, tints)
    if rgb is None:
        return None, union, missing
    rgb = (np.clip(rgb, 0.0, 1.0) * 255).astype(np.uint8)
    return _rgba(rgb, union), union, missing


def compose_fusion(tiles, groups, group_weights, nucleus, mappings,
                   to_rgb=None):
    """The fusion, through `fuse_channels` and the engine's own RGB step.

    `groups` is `{group: {channel: weight}}` and `nucleus` is
    `(channel, weight)` -- the shapes `fuse_channels` already takes. Returns
    `(rgba, valid, missing_windows)`.
    """
    to_rgb = FusionEngine.to_rgb if to_rgb is None else to_rgb
    wanted = fusion_channels(groups, group_weights, nucleus)

    signals, missing = {}, []
    for channel in sorted(wanted):
        if channel not in tiles:
            # ABSENT, not dark: `fuse_channels` skips a channel it was not
            # given, which is not the same as giving it zeros.
            continue
        mapping = mappings.get(channel)
        if mapping is None:
            missing.append(channel)
            continue
        values, valid = tiles[channel]
        signals[channel] = channel_signal(values, valid, mapping)

    union = _valid_union({ch: tiles[ch] for ch in signals})
    if not signals:
        return None, union, missing
    cyto, nuc = fuse_channels(signals, groups or {}, group_weights or {},
                              nucleus[0] if nucleus else "",
                              float(nucleus[1]) if nucleus else 0.0)
    if cyto is None:
        return None, union, missing
    rgb = to_rgb(cyto, nuc)
    rgb = np.asarray(rgb)
    if rgb.dtype.kind == "f":
        rgb = (np.clip(rgb, 0.0, 1.0) * 255).astype(np.uint8)
    return _rgba(rgb.astype(np.uint8), union), union, missing


def compose(mode, tiles, *, weights=None, colors=None, mappings=None,
            groups=None, group_weights=None, nucleus=("", 0.0), to_rgb=None,
            regions=None, outside_roi=None, outside_mappings=None,
            tile_xy=None, tile_size=None, level_scale=None, focus_bbox=None,
            focus_stride=None, raw_channels=None):
    """One frame of `mode`, from tiles the caller already has."""
    if focus_bbox is not None and regions is None:
        tx, ty = tile_xy
        stride = max(1, int(focus_stride))
        by0, by1, bx0, bx1 = focus_bbox
        if stride > 1:
            by0, bx0 = by0 // stride, bx0 // stride
            by1, bx1 = -(-by1 // stride), -(-bx1 // stride)
        cropped = dict(tiles)
        for channel in raw_channels or ():
            if channel not in cropped:
                continue
            values, valid = cropped[channel]
            h, w = values.shape[:2]
            ys = ty * tile_size + np.arange(h)
            xs = tx * tile_size + np.arange(w)
            mask = ((ys[:, None] >= by0) & (ys[:, None] < by1)
                    & (xs[None, :] >= bx0) & (xs[None, :] < bx1))
            cropped[channel] = (values, mask if valid is None else valid & mask)
        tiles = cropped
    if regions is not None:
        if mode not in (MODE_OVERLAY, MODE_FUSION):
            raise ValueError(f"unknown Step1 composition mode: {mode!r}")
        shape = (next(iter(tiles.values()))[0].shape[:2] if tiles
                 else (tile_size, tile_size))
        rgba = np.zeros(shape + (4,), np.uint8)
        valid = np.zeros(shape, bool)
        union = np.zeros(shape, bool)
        missing = []
        tx, ty = tile_xy
        ds_y, ds_x = level_scale
        xs = (tx * tile_size + np.arange(shape[1]) + 0.5) * ds_x
        ys = (ty * tile_size + np.arange(shape[0]) + 0.5) * ds_y

        def draw(mask, windows):
            picture, present, absent = compose(
                mode, tiles, weights=weights, colors=colors, mappings=windows,
                groups=groups, group_weights=group_weights, nucleus=nucleus,
                to_rgb=to_rgb)
            for channel in absent:
                if channel not in missing:
                    missing.append(channel)
            if picture is not None:
                rgba[mask] = picture[mask]
                valid[mask] = True if present is None else present[mask]

        for _region_id, polygon, bbox, visible, windows in regions:
            by0, by1, bx0, bx1 = bbox
            x0, x1 = np.searchsorted(xs, (bx0, bx1))
            y0, y1 = np.searchsorted(ys, (by0, by1))
            if x0 == x1 or y0 == y1:
                continue
            X, Y = np.meshgrid(xs[x0:x1], ys[y0:y1])
            footprint = np.ones(X.shape, bool) if polygon is None else np.zeros(X.shape, bool)
            if polygon is not None:
                for i, (px1, py1) in enumerate(polygon):
                    px2, py2 = polygon[(i + 1) % len(polygon)]
                    if py1 == py2:
                        continue
                    if py1 > py2:
                        px1, py1, px2, py2 = px2, py2, px1, py1
                    crosses = (Y >= py1) & (Y < py2)
                    xint = px1 + (Y - py1) * (px2 - px1) / (py2 - py1)
                    footprint ^= crosses & (X < xint)
            mask = np.zeros(shape, bool)
            mask[y0:y1, x0:x1] = footprint
            union |= mask
            if visible and footprint.any():
                draw(mask, dict(windows))
        if outside_roi and (~union).any():
            draw(~union, dict(outside_mappings or ()))
        return rgba, valid, missing
    mappings = dict(mappings or {})
    if mode == MODE_FUSION:
        return compose_fusion(tiles, groups or {}, group_weights or {},
                              nucleus, mappings, to_rgb=to_rgb)
    if mode == MODE_OVERLAY:
        return compose_overlay(tiles, dict(weights or {}),
                               dict(colors or {}), mappings)
    raise ValueError(f"unknown Step1 composition mode: {mode!r}")


def composition_key(mode, tile_keys, *, weights=None, colors=None,
                    mappings=None, groups=None, group_weights=None,
                    nucleus=("", 0.0), regions=None, outside_roi=None,
                    outside_mappings=None, tile_xy=None, tile_size=None,
                    level_scale=None, focus_bbox=None, focus_stride=None,
                    raw_channels=None):
    """What makes this composed tile what it is (C.2).

    The underlying tile keys carry the dataset, the channel, the source and
    the level; everything the COMPOSITION adds is here -- the mode, which
    channels took part, their weights, the group weights, the nucleus, the
    display windows and the colours. Nothing in this key belongs in a tile
    key, which is why moving a weight re-composes without re-reading.
    """
    def _channels(values):
        return tuple(sorted((str(k), _round(v))
                            for k, v in dict(values or {}).items()))

    def _round(value):
        if isinstance(value, (list, tuple)):
            return tuple(_round(v) for v in value)
        try:
            return round(float(value), 6)
        except (TypeError, ValueError):
            return value

    group_part = tuple(sorted(
        (str(name), _channels(channels))
        for name, channels in dict(groups or {}).items()))
    key = (str(mode),
            tuple(sorted(tile_keys)),
            _channels(weights),
            _channels(colors),
            _channels(mappings),
            group_part,
            _channels(group_weights),
            (str(nucleus[0]) if nucleus else "",
             _round(nucleus[1]) if nucleus else 0.0))
    if regions is not None:
        region_part = tuple((rid, None if polygon is None else tuple(tuple(p) for p in polygon),
                             tuple(bbox), bool(visible),
                             tuple((ch, tuple(window)) for ch, window in windows))
                            for rid, polygon, bbox, visible, windows in regions)
        key += ((region_part, bool(outside_roi),
                 tuple(sorted((str(ch), tuple(window))
                              for ch, window in dict(outside_mappings or {}).items()))
                 if outside_roi else (),
                 tuple(tile_xy), tile_size, tuple(level_scale)),)
    elif focus_bbox is not None:
        key += ((tuple(focus_bbox), focus_stride, tuple(sorted(raw_channels or ())),
                 tuple(tile_xy), tile_size),)
    return key
