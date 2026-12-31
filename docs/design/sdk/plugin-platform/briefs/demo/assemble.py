"""Frames of film.mjs to an mp4, with the waiting stretches played fast and the sounds laid under.

    python assemble.py FRAMES_DIR OUT.mp4

Reads FRAMES_DIR/frames.json: `stamps` (file, time in seconds), `fast` (from, to, speed) and
`sounds` (file, at, name). A still frame is held for at most 1.2 s (0.3 s in a fast stretch), so
nothing but waiting is shortened. A sound is placed where its start falls on the film's clock; a
sound inside a fast stretch is refused, because a voice must never be sped up.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HOLD, HOLD_FAST, LAST = 1.2, 0.3, 2.0


def main(frames: Path, out: Path) -> None:
    frames = frames.resolve()
    record = json.loads((frames / "frames.json").read_text())
    stamps, fast, sounds = record["stamps"], record.get("fast", []), record.get("sounds", [])

    def speed(at: float) -> float:
        return next((s for start, end, s in fast if start <= at < end), 1.0)

    lines, clock, placed, owed = [], 0.0, [], 0.0  # placed: (real time, film time)
    for (name, at), following in zip(stamps, [*stamps[1:], (None, None)], strict=True):
        real = (following[1] - at) if following[1] is not None else LAST
        by = speed(at)
        owed += min(real / by, HOLD_FAST if by > 1 else HOLD)
        placed.append((at, clock))
        if owed < 1 / 30 and following[1] is not None:
            continue  # played fast, several frames fall into one of the film's: the next one shows
        lines += [f"file '{(frames / name).as_posix()}'", f"duration {owed:.4f}"]
        clock, owed = clock + owed, 0.0
    lines.append(f"file '{(frames / stamps[-1][0]).as_posix()}'")
    listing = frames / "frames.txt"
    listing.write_text("\n".join(lines) + "\n")

    def on_film(at: float) -> float:
        before = [(real, film) for real, film in placed if real <= at]
        real, film = before[-1] if before else placed[0]
        return film + min(max(at - real, 0.0), HOLD)

    command = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(listing),
    ]
    delays = []
    for index, sound in enumerate(sounds):
        if speed(sound["at"]) > 1:
            raise SystemExit(
                f"{sound['name']} starts inside a stretch played fast: a voice is never sped up"
            )
        command += ["-i", str(Path(sound["file"]).resolve())]
        delays.append(f"[{index + 1}:a]adelay={int(on_film(sound['at']) * 1000)}:all=1[a{index}]")
    graph = ["[0:v]fps=30,format=yuv420p[picture]", *delays]
    maps = ["-map", "[picture]"]
    if sounds:
        mixed = "".join(f"[a{i}]" for i in range(len(sounds)))
        graph.append(f"{mixed}amix=inputs={len(sounds)}:normalize=0[sound]")
        maps += ["-map", "[sound]", "-c:a", "aac", "-b:a", "128k"]
    video = [
        "-filter_complex",
        ";".join(graph),
        *maps,
        "-c:v",
        "libx264",
        "-crf",
        "20",
        "-movflags",
        "+faststart",
    ]
    subprocess.run([*command, *video, str(out)], check=True)
    print(
        f"{out}: {clock:.0f} s of film from {stamps[-1][1] - stamps[0][1]:.0f} s of real time, {len(sounds)} sound(s)"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
