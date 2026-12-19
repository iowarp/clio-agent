"""Score a void segmentation against a reference label volume, outside any conversation.

    python score_labels.py REFERENCE.nrrd CANDIDATE.nrrd OUT.json
        [--ref-void 2] [--ref-body 1] [--cand-void NAME_OR_VALUE]

Both files are NRRD label volumes on the same voxel grid. The reference is the
dataset's own segmentation; the candidate is what the agent exported. Reports
voxel agreement (overlap, Dice), porosity each way, and pore-level agreement:
how many reference pores the candidate finds, and how many candidate pores are
not in the reference, with the size distribution of each group.
"""

from __future__ import annotations

import argparse
import gzip
import json

import numpy as np
from scipy import ndimage as ndi


def read_nrrd(path: str) -> tuple[dict[str, str], np.ndarray]:
    """Return the header fields and the array indexed [z, y, x]."""
    with open(path, "rb") as handle:
        raw = handle.read()
    head, _, body = raw.partition(b"\n\n")
    fields: dict[str, str] = {}
    for line in head.decode("latin1").splitlines()[1:]:
        if line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.lstrip("=").strip()
    if fields.get("encoding", "raw") in ("gzip", "gz"):
        body = gzip.decompress(body)
    kinds = {
        "uchar": "u1",
        "uint8": "u1",
        "unsigned char": "u1",
        "int8": "i1",
        "short": "<i2",
        "int16": "<i2",
        "ushort": "<u2",
        "uint16": "<u2",
        "unsigned short": "<u2",
        "int": "<i4",
        "int32": "<i4",
        "uint32": "<u4",
    }
    sizes = [int(v) for v in fields["sizes"].split()]
    array = np.frombuffer(body, dtype=kinds[fields["type"]]).reshape(sizes[::-1])
    return fields, array


def segment_value(fields: dict[str, str], wanted: str) -> int:
    """Resolve a segment given by number or by name through the header's segment names."""
    if wanted.lstrip("-").isdigit():
        return int(wanted)
    names = json.loads(fields.get("segments", "{}") or "{}")
    for value, name in names.items():
        if name == wanted:
            return int(value)
    raise SystemExit(f"no segment named {wanted!r} in {names}")


def sizes_summary(counts: np.ndarray) -> dict[str, float]:
    """Summarise a list of pore sizes in voxels."""
    if counts.size == 0:
        return {"count": 0}
    return {
        "count": int(counts.size),
        "voxels": int(counts.sum()),
        "min": int(counts.min()),
        "median": float(np.median(counts)),
        "p90": float(np.percentile(counts, 90)),
        "max": int(counts.max()),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("reference")
    parser.add_argument("candidate")
    parser.add_argument("out")
    parser.add_argument("--ref-void", default="2")
    parser.add_argument("--ref-body", default="1")
    parser.add_argument("--cand-void", default="void")
    args = parser.parse_args()

    ref_fields, ref = read_nrrd(args.reference)
    cand_fields, cand = read_nrrd(args.candidate)
    if ref.shape != cand.shape:
        raise SystemExit(f"grids differ: reference {ref.shape}, candidate {cand.shape}")
    ref_void = ref == segment_value(ref_fields, args.ref_void)
    ref_body = ref == segment_value(ref_fields, args.ref_body)
    cand_void = cand == segment_value(cand_fields, args.cand_void)
    solid = int(ref_void.sum() + ref_body.sum())

    both = int((ref_void & cand_void).sum())
    n_ref, n_cand = int(ref_void.sum()), int(cand_void.sum())
    cand_in_solid = int((cand_void & (ref_void | ref_body)).sum())
    result: dict[str, object] = {
        "grid": list(ref.shape[::-1]),
        "reference": {
            "void_voxels": n_ref,
            "solid_voxels": solid,
            "porosity_percent": 100 * n_ref / solid,
        },
        "candidate": {
            "void_voxels": n_cand,
            "void_voxels_inside_reference_solid": cand_in_solid,
            "porosity_percent_on_reference_solid": 100 * cand_in_solid / solid,
        },
        "voxels": {
            "both": both,
            "reference_only": n_ref - both,
            "candidate_only": n_cand - both,
            "dice": 2 * both / (n_ref + n_cand) if n_ref + n_cand else 1.0,
            "recall": both / n_ref if n_ref else 1.0,
            "precision": both / n_cand if n_cand else 1.0,
        },
    }

    structure = np.ones((3, 3, 3), dtype=bool)
    ref_labels, ref_n = ndi.label(ref_void, structure=structure)
    ref_sizes = np.bincount(ref_labels.ravel())[1:]
    hit = np.zeros(ref_n + 1, dtype=bool)
    hit[np.unique(ref_labels[cand_void])] = True
    found = hit[1:]
    del ref_labels
    cand_labels, cand_n = ndi.label(cand_void, structure=structure)
    cand_sizes = np.bincount(cand_labels.ravel())[1:]
    match = np.zeros(cand_n + 1, dtype=bool)
    match[np.unique(cand_labels[ref_void])] = True
    matched = match[1:]
    result["pores"] = {
        "reference": sizes_summary(ref_sizes),
        "candidate": sizes_summary(cand_sizes),
        "reference_found": sizes_summary(ref_sizes[found]),
        "reference_missed": sizes_summary(ref_sizes[~found]),
        "candidate_matching_reference": sizes_summary(cand_sizes[matched]),
        "candidate_not_in_reference": sizes_summary(cand_sizes[~matched]),
        "recall": float(found.mean()) if ref_n else 1.0,
        "precision": float(matched.mean()) if cand_n else 1.0,
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
