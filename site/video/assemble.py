"""Make a film from the frames `film.mjs` wrote: the mp4, its captions and its poster.

    python assemble.py FRAMES_DIR OUT.mp4

Reads FRAMES_DIR/frames.json: `stamps` (file, time in seconds), `fast` (from, to, speed),
`captions` (at, text), `sounds` (file, at, name) and `poster` (a time). Writes OUT.mp4, OUT.vtt
and OUT.jpg, and OUT-sheet.jpg, a contact sheet of the film to read before it is published.

A still screen is held for at most 1.2 s, or 0.3 s where waiting is played fast, unless a
storyboard rests on it on purpose (the clock's ticks keep those frames coming). A sound is placed
where it started; one that starts in a fast stretch is refused, because a voice is never sped up.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

HOLD, HOLD_FAST, LAST = 1.2, 0.3, 2.0
SHEET_EVERY = 3  # seconds of film between two pictures of the contact sheet


def stamp(seconds: float) -> str:
    """The time as a captions file writes it."""
    whole, milliseconds = divmod(round(seconds * 1000), 1000)
    return f"{whole // 3600:02}:{whole // 60 % 60:02}:{whole % 60:02}.{milliseconds:03}"


def main(frames: Path, out: Path) -> None:
    """Write `out` (an mp4) and the .vtt and .jpg beside it."""
    frames = frames.resolve()
    record = json.loads((frames / "frames.json").read_text(encoding="utf-8"))
    stamps, fast, sounds = record["stamps"], record["fast"], record["sounds"]

    def speed(at: float) -> float:
        return next((times for start, end, times in fast if start <= at < end), 1.0)

    lines: list[str] = []
    clock, owed = 0.0, 0.0
    placed: list[tuple[float, float]] = []  # (real time, time in the film)
    for (name, at), following in zip(stamps, [*stamps[1:], (None, None)], strict=True):
        real = (following[1] - at) if following[1] is not None else LAST
        by = speed(at)
        placed.append((at, clock + owed))
        owed += min(real / by, HOLD_FAST if by > 1 else HOLD)
        if owed < 1 / 30 and following[1] is not None:
            continue  # played fast, several frames fall into one of the film's: the next one shows
        lines += [f"file '{(frames / name).as_posix()}'", f"duration {owed:.4f}"]
        clock, owed = clock + owed, 0.0
    lines.append(f"file '{(frames / stamps[-1][0]).as_posix()}'")
    listing = frames / "frames.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def on_film(at: float) -> float:
        before = [(real, film) for real, film in placed if real <= at]
        real, film = before[-1] if before else placed[0]
        return film + min(max(at - real, 0.0) / speed(at), HOLD)

    command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0"]
    command += ["-i", str(listing)]
    graph = ["[0:v]fps=30,format=yuv420p[picture]"]
    maps = ["-map", "[picture]"]
    for index, sound in enumerate(sounds):
        if speed(sound["at"]) > 1:
            raise SystemExit(f"{sound['name']} starts in a stretch played fast: move one of them")
        command += ["-i", str(Path(sound["file"]).resolve())]
        delay = int(on_film(sound["at"]) * 1000)
        graph.append(f"[{index + 1}:a]adelay={delay}:all=1[a{index}]")
    if sounds:
        mixed = "".join(f"[a{index}]" for index in range(len(sounds)))
        graph.append(f"{mixed}amix=inputs={len(sounds)}:normalize=0[sound]")
        maps += ["-map", "[sound]", "-c:a", "aac", "-b:a", "128k"]
    encode = ["-c:v", "libx264", "-crf", "20", "-movflags", "+faststart", str(out)]
    subprocess.run([*command, "-filter_complex", ";".join(graph), *maps, *encode], check=True)

    captions = [(on_film(caption["at"]), caption["text"]) for caption in record["captions"]]
    ends = [*[start for start, _ in captions[1:]], clock]
    cues = [
        f"{stamp(start)} --> {stamp(end)}\n{text}\n"
        for (start, text), end in zip(captions, ends, strict=False)
    ]
    out.with_suffix(".vtt").write_text("WEBVTT\n\n" + "\n".join(cues), encoding="utf-8")

    poster = record["poster"] if record["poster"] is not None else stamps[-1][1]
    shown = [name for name, at in stamps if at <= poster] or [stamps[0][0]]
    still = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(frames / shown[-1]), "-q:v", "2"]
    subprocess.run([*still, str(out.with_suffix(".jpg"))], check=True)

    rows = math.ceil(clock / SHEET_EVERY / 3)
    sheet = ["-vf", f"fps=1/{SHEET_EVERY},scale=720:-2,tile=3x{rows}", "-frames:v", "1"]
    sheet_file = out.with_name(f"{out.stem}-sheet.jpg")
    look = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(out), *sheet, "-q:v", "3"]
    subprocess.run([*look, str(sheet_file)], check=True)

    real = stamps[-1][1] - stamps[0][1]
    speeds = ", ".join(sorted({f"{times:g}" for _, _, times in fast})) or "none"
    print(f"{out}: {clock:.0f} s of film from {real:.0f} s of real time; played fast: {speeds}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
