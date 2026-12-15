"""Can a simple smoothed local-contrast threshold reach the reference pores at all?

    python method_sweep.py GREY.nrrd REFERENCE_LABELS.nrrd OUT.json

Separates "the blind run chose its settings badly" from "this scan needs more
than a threshold". Smooths the grey volume (Gaussian), measures each voxel's
drop below the local material background, and for a grid of drop levels and
minimum object sizes reports pore recall and precision against the reference,
inside the reference solid. The reference is used only to score.
"""

from __future__ import annotations

import json
import sys

import numpy as np
from scipy import ndimage as ndi

from score_labels import read_nrrd


def main() -> None:
    grey_path, ref_path, out = sys.argv[1:4]
    _, grey = read_nrrd(grey_path)
    _, ref = read_nrrd(ref_path)
    ref_void = ref == 2
    solid = ref > 0
    del ref
    structure = np.ones((3, 3, 3), dtype=bool)
    ref_labels, ref_count = ndi.label(ref_void, structure=structure)
    ref_voxels = int(ref_void.sum())
    rows = []
    for sigma in (1.0, 1.5):
        smooth = ndi.gaussian_filter(grey.astype(np.float32), sigma)
        weight = ndi.uniform_filter(solid.astype(np.float32), size=31, mode="constant")
        total = ndi.uniform_filter(
            np.where(solid, smooth, 0).astype(np.float32), size=31, mode="constant"
        )
        drop = np.zeros(grey.shape, dtype=np.float32)
        np.divide(
            total / np.maximum(weight, 1e-6) - smooth,
            total / np.maximum(weight, 1e-6),
            out=drop,
            where=weight > 0.3,
        )
        del smooth, weight, total
        noise = float(drop[solid & ~ref_void][::97].std())
        for level in (0.06, 0.08, 0.10, 0.12, 0.15, 0.20):
            candidate = (drop >= level) & solid
            labels, count = ndi.label(candidate, structure=structure)
            sizes = np.bincount(labels.ravel(), minlength=count + 1)
            real = np.zeros(count + 1, dtype=bool)
            real[np.unique(labels[ref_void])] = True
            real[0] = False
            for minimum in (12, 27):
                keep = sizes >= minimum
                keep[0] = False
                kept_mask = keep[labels]
                found = np.unique(ref_labels[kept_mask])
                found = found[found > 0]
                rows.append(
                    {
                        "sigma": sigma,
                        "drop": level,
                        "min_voxels": minimum,
                        "noise_sigma_of_drop": round(noise, 4),
                        "objects": int(keep.sum()),
                        "objects_in_reference": int((keep & real).sum()),
                        "precision": float((keep & real).sum() / max(int(keep.sum()), 1)),
                        "reference_pores_found": int(found.size),
                        "recall": float(found.size / ref_count),
                        "void_voxels": int(sizes[keep].sum()),
                        "reference_void_voxels": ref_voxels,
                        "voxel_overlap": int((kept_mask & ref_void).sum()),
                    }
                )
                print(json.dumps(rows[-1]), flush=True)
            del labels
        del drop
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(rows, handle, indent=1)


if __name__ == "__main__":
    main()
