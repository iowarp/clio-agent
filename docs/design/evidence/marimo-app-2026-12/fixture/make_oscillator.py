"""Write oscillator.csv: amplitude readings of a damped oscillator for three damping values.

Each reading is the oscillation's amplitude (its envelope) at a time: A0 * exp(-gamma * t)
plus a small constant offset the sensor adds, plus Gaussian noise. gamma = zeta * omega0
with omega0 = 2*pi rad/s (a 1 Hz oscillator). The seed is fixed, so the file is the same
every time.

    python make_oscillator.py /path/to/workspace/oscillator.csv
"""

import csv
import math
import random
import sys

A0 = 1.0
OMEGA0 = 2 * math.pi
OFFSET = 0.03
NOISE = 0.01
DAMPING = (0.02, 0.05, 0.10)  # zeta; true decay rates 0.1257, 0.3142, 0.6283 per second
TIMES = [i * 0.1 for i in range(200)]  # 0 to 19.9 s

rng = random.Random(20261218)
with open(sys.argv[1], "w", newline="") as out:
    rows = csv.writer(out)
    rows.writerow(["damping", "time_s", "amplitude"])
    for zeta in DAMPING:
        gamma = zeta * OMEGA0
        for t in TIMES:
            reading = A0 * math.exp(-gamma * t) + OFFSET + rng.gauss(0, NOISE)
            rows.writerow([zeta, f"{t:.1f}", f"{reading:.5f}"])
