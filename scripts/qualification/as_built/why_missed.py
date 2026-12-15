"""Why a blind segmentation missed the reference pores: measure the reference against the scan.

    python why_missed.py GREY.nrrd REFERENCE_LABELS.nrrd OUT.json

For the reference void voxels and for the material, reports the grey level
relative to the local material background, so the contrast of a pore and the
noise of the material are on one scale. Then takes the three choices the blind
run made (a drop below local background, a minimum object size, a margin from
the surface) one at a time and together, and counts how many reference pores
each one leaves reachable.
"""

from __future__ import annotations

import json
import sys

import numpy as np
from scipy import ndimage as ndi

from score_labels import read_nrrd


def percentiles(values: np.ndarray) -> dict[str, float]:
    """Return the usual percentiles of a sample."""
    points = (1, 5, 25, 50, 75, 95, 99)
    return {f"p{p}": float(v) for p, v in zip(points, np.percentile(values, points), strict=True)}


def main() -> None:
    grey_path, ref_path, out = sys.argv[1:4]
    _, grey = read_nrrd(grey_path)
    _, ref = read_nrrd(ref_path)
    void = ref == 2
    body = ref == 1
    solid = void | body
    result: dict[str, object] = {"void_voxels": int(void.sum()), "body_voxels": int(body.sum())}

    # Local material background: the mean grey of body voxels in a 21-voxel box.
    box = 21
    weight = ndi.uniform_filter(body.astype(np.float32), size=box, mode="constant")
    total = ndi.uniform_filter(
        np.where(body, grey, 0).astype(np.float32), size=box, mode="constant"
    )
    with np.errstate(invalid="ignore", divide="ignore"):
        background = total / weight
    del total
    drop = np.zeros(grey.shape, dtype=np.float32)
    ok = weight > 0.2
    np.divide(background - grey, background, out=drop, where=ok)
    del background, weight

    rng = np.random.default_rng(0)
    body_index = np.flatnonzero(body.ravel() & ok.ravel())
    sample = rng.choice(body_index, size=5_000_000, replace=False)
    material_drop = drop.ravel()[sample]
    void_drop = drop[void & ok]
    result["grey"] = {
        "void": percentiles(grey[void].astype(np.float32)),
        "material_sample": percentiles(grey.ravel()[sample].astype(np.float32)),
    }
    result["drop_below_local_background"] = {
        "void_voxels": percentiles(void_drop),
        "material_voxels": percentiles(material_drop),
        "material_noise_sigma": float(material_drop.std()),
    }
    result["fraction_darker_than"] = {
        f"{int(level * 100)}%": {
            "void_voxels": float((void_drop >= level).mean()),
            "material_voxels": float((material_drop >= level).mean()),
            "material_voxels_expected_in_sample": float(
                (material_drop >= level).mean() * body.sum()
            ),
        }
        for level in (0.10, 0.15, 0.20, 0.30, 0.40)
    }

    structure = np.ones((3, 3, 3), dtype=bool)
    labels, count = ndi.label(void, structure=structure)
    index = np.arange(1, count + 1)
    sizes = ndi.sum_labels(void, labels, index).astype(np.int64)
    mean_drop = ndi.mean(drop, labels, index)
    max_drop = ndi.maximum(drop, labels, index)
    result["pores"] = {
        "count": int(count),
        "size_voxels": percentiles(sizes.astype(np.float32)),
        "mean_drop_per_pore": percentiles(mean_drop),
        "deepest_voxel_drop_per_pore": percentiles(max_drop),
    }

    # The blind run's three choices.
    interior = ndi.binary_erosion(
        solid, structure=ndi.generate_binary_structure(3, 1), iterations=8
    )
    inside = ndi.minimum(interior, labels, index).astype(bool)  # whole pore inside the margin
    touches = ndi.maximum(interior, labels, index).astype(bool)  # any voxel inside the margin
    big = sizes >= 27
    reachable = {}
    for level in (0.15, 0.20, 0.30):
        dark = drop >= level
        dark_voxels = ndi.sum_labels(dark, labels, index).astype(np.int64)
        dark_inside = ndi.sum_labels(dark & interior, labels, index).astype(np.int64)
        reachable[f"{int(level * 100)}%"] = {
            "pores_with_any_voxel_this_dark": int((dark_voxels > 0).sum()),
            "pores_with_27_or_more_voxels_this_dark": int((dark_voxels >= 27).sum()),
            "same_and_inside_the_8_voxel_margin": int((dark_inside >= 27).sum()),
            "void_voxels_this_dark": int(dark_voxels.sum()),
        }
    result["blind_run_choices"] = {
        "pores": int(count),
        "pores_of_27_voxels_or_more": int(big.sum()),
        "void_voxels_in_pores_of_27_or_more": int(sizes[big].sum()),
        "pores_wholly_inside_8_voxel_margin": int(inside.sum()),
        "pores_partly_inside_8_voxel_margin": int(touches.sum()),
        "void_voxels_inside_8_voxel_margin": int((void & interior).sum()),
        "by_drop": reachable,
    }
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
