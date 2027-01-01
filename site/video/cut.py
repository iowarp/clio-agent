"""Cut a short silent clip from a published film, with its poster.

    python cut.py edits/plugins-loop.json

The edit names `source` and `out` (from the edit's own folder), the `width` and `height` of the
clip, the `poster`'s time in it and the `shots`: `from` and `to` in the source, and where wanted
a `speed` and a `crop` (x, y, width, height) with the clip's proportions.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def main(path: Path) -> None:
    """Write the clip of the edit at `path` and the .webp beside it."""
    edit = json.loads(path.read_text(encoding="utf-8"))
    source, out = path.parent / edit["source"], path.parent / edit["out"]
    size = f"{edit['width']}:{edit['height']}"
    graph = []
    for index, shot in enumerate(edit["shots"]):
        steps = [
            f"trim={shot['from']}:{shot['to']}",
            f"setpts=(PTS-STARTPTS)/{shot.get('speed', 1)}",
        ]
        if crop := shot.get("crop"):
            steps.append(f"crop={crop['width']}:{crop['height']}:{crop['x']}:{crop['y']}")
        graph.append(f"[0:v]{','.join([*steps, f'scale={size}', 'setsar=1', 'fps=30'])}[s{index}]")
    joined = "".join(f"[s{index}]" for index in range(len(graph)))
    graph.append(f"{joined}concat=n={len(graph)},format=yuv420p[clip]")
    ffmpeg = ["ffmpeg", "-y", "-loglevel", "error"]
    encode = ["-c:v", "libx264", "-crf", "24", "-preset", "slow", "-movflags", "+faststart"]
    picture = ["-filter_complex", ";".join(graph), "-map", "[clip]"]
    subprocess.run([*ffmpeg, "-i", str(source), *picture, *encode, str(out)], check=True)
    still = ["-ss", str(edit["poster"]), "-i", str(out), "-frames:v", "1", "-quality", "82"]
    subprocess.run([*ffmpeg, *still, str(out.with_suffix(".webp"))], check=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
