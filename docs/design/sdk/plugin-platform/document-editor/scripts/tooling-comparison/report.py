"""Tables of what is in results/: python report.py [--models M...] [--runs]. Medians over runs."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from statistics import median

from harness.loop import RESULTS

COLUMNS = (
    ("runs", lambda rs: len(rs)),
    ("passed", lambda rs: f"{sum(r['passed'] for r in rs)} ({100 * sum(r['passed'] for r in rs) // len(rs)}%)"),
    ("items", lambda rs: f"{100 * sum(i[1] for r in rs for i in r['items']) / sum(len(r['items']) for r in rs):.0f}%"),
    ("harm", lambda rs: sum(any("untouched" in i[0] and not i[1] for i in r["items"]) for r in rs)),
    ("turns", lambda rs: mid(rs, "turns")),
    ("calls", lambda rs: mid(rs, "tool_calls")),
    ("failed", lambda rs: sum(r["failed_calls"] for r in rs)),
    ("refused", lambda rs: sum(r["refused_edits"] for r in rs)),
    ("input", lambda rs: mid(rs, "input_all")),
    ("of it cached", lambda rs: mid(rs, "cache_read_input_tokens")),
    ("output", lambda rs: mid(rs, "output_tokens")),
    ("tools", lambda rs: mid(rs, "tool_definition_tokens") if rs[0]["tool_definition_tokens"] else f"{mid(rs, 'tool_definition_characters')} ch"),
    ("seconds", lambda rs: mid(rs, "seconds")),
    ("bytes in place", lambda rs: mid(rs, "bytes_in_place")),
    ("elsewhere", lambda rs: mid(rs, "bytes_elsewhere")),
    ("stale", lambda rs: mid(rs, "formulas_without_a_stored_value")),
    ("$", lambda rs: dollars(rs)),
)
#: Dollars per million tokens: input, output, cache read, cache write (5 minutes). Cached 2026-12-10; for prompts up to 100K on Haiku.
PRICES = {"claude-sonnet-5-6": (2, 10, 0.1, 2.5), "claude-haiku-5-5": (0.1, 0.5, 0.01, 0.125), "claude-opus-5-6": (4, 20, 0.2, 5)}


def mid(rs: list[dict], key: str) -> str:
    values = [r[key] for r in rs if r.get(key) is not None]
    return f"{median(values):,.0f}" if values else "-"


def cost(r: dict) -> float | None:
    if r["model"] not in PRICES:
        return None
    a, b, c, d = PRICES[r["model"]]
    return (r["input_tokens"] * a + r["output_tokens"] * b + r["cache_read_input_tokens"] * c + r["cache_creation_input_tokens"] * d) / 1e6


def dollars(rs: list[dict]) -> str:
    costs = [c for r in rs if (c := cost(r)) is not None]
    return f"{median(costs):.4f}" if costs else "-"


def table(title: str, groups: dict[tuple, list[dict]], names: tuple[str, ...]) -> None:
    rows = [[*names, *(c for c, _ in COLUMNS)]]
    rows += [[*map(str, key), *(str(f(rs)) for _, f in COLUMNS)] for key, rs in sorted(groups.items())]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    print(f"\n{title}")
    for n, row in enumerate(rows):
        print("  ".join(v.ljust(w) if i < len(names) else v.rjust(w) for i, (v, w) in enumerate(zip(row, widths, strict=True))))
        if not n:
            print("  ".join("-" * w for w in widths))


def grouped(rs: list[dict], *keys: str) -> dict[tuple, list[dict]]:
    groups = defaultdict(list)
    for r in rs:
        groups[tuple(r[k] for k in keys)].append(r)
    return groups


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="*")
    parser.add_argument("--runs", action="store_true", help="one line per run as well")
    options = parser.parse_args()
    latest = {}
    for file in sorted(RESULTS.glob("*.jsonl")):
        for line in file.read_text().splitlines():
            r = json.loads(line)
            r["input_all"] = r["input_tokens"] + r["cache_read_input_tokens"] + r["cache_creation_input_tokens"]
            # A run done again with run.py takes the place of the earlier one.
            latest[r["model"], r["arm"], r["task"], r["repeat"], r["effort"]] = r
    results = [r for r in latest.values() if not options.models or r["model"] in options.models]
    if not results:
        print("No results yet.")
        return
    table("By model and arm", grouped(results, "model", "effort", "arm"), ("model", "effort", "arm"))
    table("By model, format and arm", grouped(results, "model", "format", "arm"), ("model", "format", "arm"))
    table("By model, kind of change and arm", grouped(results, "model", "kind", "arm"), ("model", "kind", "arm"))
    print("\nPassed, by task")
    for model, rs in sorted(grouped(results, "model").items()):
        arms = sorted({r["arm"] for r in rs})
        print(f"{model[0]}: task  {'  '.join(a.center(5) for a in arms)}")
        for (number,), ts in sorted(grouped(rs, "task").items()):
            cells = [[r for r in ts if r["arm"] == a] for a in arms]
            print(f"  {number:>2} {ts[0]['format']} {ts[0]['kind']:<12} {'  '.join(f'{sum(r["passed"] for r in c)}/{len(c)}'.center(5) for c in cells)}")
    misses = Counter((r["model"], r["arm"], r["task"], i[0]) for r in results for i in r["items"] if not i[1])
    print("\nWhat failed most")
    for (model, arm, task, item), count in misses.most_common(40):
        print(f"  {count} x {model} {arm} task {task}: {item}")
    ends = Counter((r["model"], r["arm"], r["ended"]) for r in results if r["ended"] != "finished")
    for key, count in ends.items():
        print(f"  {count} x did not finish: {' '.join(key)}")
    if options.runs:
        print("\nRuns")
        for r in sorted(results, key=lambda r: (r["model"], r["task"], r["arm"], r["repeat"])):
            print(f"  {r['model']} {r['arm']}{r['task']:02d} #{r['repeat']} {'pass' if r['passed'] else 'FAIL'} {r['turns']} turns, {r['tools_used']}, {r['parts_elsewhere'] if 'parts_elsewhere' in r else ''} {r['sheet']}")
    print("\nharm: runs in which something nobody asked about changed. input counts cached tokens too. bytes: changed in the parts the\ntask is about, and in all others (not counting docProps/core.xml and pictures).\nstale: formulas left without a calculated value, which a viewer other than Excel shows as empty.")


if __name__ == "__main__":
    main()
