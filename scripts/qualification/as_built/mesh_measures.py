"""Measure a tetrahedral mesh in an Abaqus or CalculiX input file: the same numbers for any mesh.

    python mesh_measures.py MESH.inp OUT.json

Reads one or more ``*NODE`` blocks and every ``*ELEMENT`` block of tetrahedra
(C3D4 or C3D10; the corner nodes give the volume). Reports, per element set
and in all: element count, volume, and the bounding box; and the node count.
Used on the dataset's own mesh and on the agent's mesh, so the two are
compared by one script the agent never sees.
"""

from __future__ import annotations

import json
import sys

import numpy as np


def main() -> None:
    path, out = sys.argv[1], sys.argv[2]
    node_ids: list[int] = []
    coords: list[tuple[float, float, float]] = []
    sets: dict[str, list[tuple[int, int, int, int]]] = {}
    section, current, pending = None, "", []
    kinds: dict[str, str] = {}
    with open(path, encoding="latin1") as handle:
        for line in handle:
            if line.startswith("**"):
                continue
            if line.startswith("*"):
                words = [w.strip() for w in line.strip().split(",")]
                key = words[0].upper()
                options = {
                    w.split("=")[0].strip().upper(): w.split("=")[1].strip()
                    for w in words[1:]
                    if "=" in w
                }
                if key == "*NODE" and "PRINT" not in key and "FILE" not in key:
                    section = "node"
                elif key == "*ELEMENT" and options.get("TYPE", "").upper().startswith("C3D"):
                    section = "element"
                    current = options.get("ELSET", "all")
                    kinds[current] = options["TYPE"].upper()
                    sets.setdefault(current, [])
                    pending = []
                else:
                    section = None
                continue
            if section == "node":
                parts = line.split(",")
                if len(parts) >= 4:
                    node_ids.append(int(parts[0]))
                    coords.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif section == "element":
                pending += [p for p in line.replace("\n", "").split(",") if p.strip()]
                need = 11 if kinds[current] == "C3D10" else 5
                if len(pending) >= need and not line.rstrip().endswith(","):
                    sets[current].append(tuple(int(v) for v in pending[1:5]))
                    pending = []
    ids = np.asarray(node_ids)
    xyz = np.asarray(coords)
    lookup = np.zeros(ids.max() + 1, dtype=np.int64)
    lookup[ids] = np.arange(ids.size)
    result: dict[str, object] = {"file": path, "nodes": int(ids.size), "sets": {}}
    total_volume, total_elements = 0.0, 0
    for name, elements in sets.items():
        corners = xyz[lookup[np.asarray(elements, dtype=np.int64)]]
        a, b, c, d = (corners[:, i] for i in range(4))
        volume = np.abs(np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a)) / 6.0
        used = corners.reshape(-1, 3)
        result["sets"][name] = {
            "type": kinds[name],
            "elements": len(elements),
            "volume_mm3": float(volume.sum()),
            "median_element_volume_mm3": float(np.median(volume)),
            "box_min": used.min(axis=0).tolist(),
            "box_max": used.max(axis=0).tolist(),
        }
        total_volume += float(volume.sum())
        total_elements += len(elements)
    result["elements"] = total_elements
    result["volume_mm3"] = total_volume
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
