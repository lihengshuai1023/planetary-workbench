"""Advisory source diagnostics on the original, pre-stretch orthos.

No change to source selection, eligibility, seam blending or validity. The
signal proxy is local to each image. It is not calibrated S/N or evidence of
saturation. Candidates are alternatives for inspection, not proven matches.
"""
import numpy as np

if __package__:
    from . import dom_model as model
else:
    import dom_model as model

FLAGS = dict(low_signal=1, unknown_signal=2, both_weak=4, alternative=8,
             light_texture=16, weak_texture=32)
PARAMETERS = dict(version=1, window_px=11, min_samples=61, signal_min=3., texture_min=.25)
SPECS = (("source_review", "source-review", "source_review_flags", ""),
         ("source_signal", "source-signal", "signal_proxy", "relative"),
         ("alternative_source", "alternative-source", "review_only_source", ""))


def signal(image, z, valid, flags, core):
    """Absolute local signed mean / per-image noise estimate, before display."""
    stats = image.stats
    sd = stats["noise"]
    floor = max(abs(stats["median"])*1.e-7, (stats["high"]-stats["low"])*1.e-6, 1.e-12)
    if not np.isfinite(sd) or sd <= floor:
        # Numerical floor used for stable display is not measured noise.
        return np.full(z[core].shape, -1., "f4")
    use = valid & ((flags & model.BLOCKED) == 0)
    side = PARAMETERS["window_px"]
    fraction = model.average(use.astype("f8"), side)[core]
    total = model.average(np.where(use, z, 0.).astype("f8"), side)[core]
    known = use[core] & (np.rint(fraction * side**2) >= PARAMETERS["min_samples"])
    value = np.abs(total) / (np.maximum(fraction, 1. / side**2) * sd)
    known &= np.isfinite(value) & (value < np.finfo("f4").max)
    return np.where(known, value, -1.).astype("f4")


def review(inputs, chips, dominant, valid):
    """Compare per-scene evidence. Keep raw units separate by construction."""
    shape = valid.shape
    proxy = np.full(shape, -1., "f4")
    weak_texture = np.zeros(shape, bool)
    promoted = np.zeros(shape, bool)
    primary_nac = np.zeros(shape, bool)
    any_nac = np.zeros(shape, bool)
    any_sc = np.zeros(shape, bool)
    unresolved = np.zeros(shape, bool)
    any_strong = np.zeros(shape, bool)
    threshold = PARAMETERS["signal_min"]
    texture_min = PARAMETERS["texture_min"]
    for i, (im, chip) in enumerate(zip(inputs, chips, strict=True)):
        nac = im.meta["sensor"] == "nac"
        use = valid & (dominant == i)
        proxy[use] = chip["signal"][use]
        primary_nac[use] = nac
        weak_texture[use] = chip["texture"][use] < texture_min
        good = valid & chip["good"]
        if "light" in chip:
            code = model.SUN_CODES["exposed" if nac else "shadow"]
            promoted |= use & good & (chip["light"] == code)
        if nac:
            any_nac |= good
        else:
            any_sc |= good
        unresolved |= good & (chip["signal"] < 0)
        any_strong |= good & (chip["signal"] >= threshold) & (chip["texture"] >= texture_min)

    known = valid & (proxy >= 0)
    weak = known & (proxy < threshold)
    # A missing signal estimate alone never nominates a replacement.
    compare = valid & (weak | weak_texture) & any_nac & any_sc
    other = np.zeros(shape, "u4")
    best = np.zeros(shape, "f4")
    if compare.any():
        for i, (im, chip) in enumerate(zip(inputs, chips, strict=True)):
            candidate = (compare & (primary_nac != (im.meta["sensor"] == "nac"))
                         & chip["good"] & (chip["signal"] >= threshold)
                         & (chip["texture"] >= texture_min) & (chip["texture"] > best))
            # Highest normalized texture. Ties use the frozen input order.
            other[candidate] = i+1
            best[candidate] = chip["texture"][candidate]
    alternate = other > 0
    reasons = dict(low_signal=weak, unknown_signal=valid & ~known,
                   both_weak=any_nac & any_sc & ~unresolved & ~any_strong,
                   alternative=alternate, light_texture=promoted & weak_texture & alternate,
                   weak_texture=weak_texture)
    bits = np.zeros(shape, "u4")
    for key, hit in reasons.items():
        bits[hit] |= FLAGS[key]
    return {"source_review": (bits, valid), "source_signal": (proxy, known),
            "alternative_source": (other, alternate)}


def accumulate(counts, result):
    bits, valid = result["source_review"]
    for name, bit in FLAGS.items():
        counts[name] += int(np.count_nonzero(valid & ((bits & bit) != 0)))


def summary(counts, guided):
    return dict(parameters=PARAMETERS, flags=FLAGS, counts=counts, guided=bool(guided),
                scope="review_only")

