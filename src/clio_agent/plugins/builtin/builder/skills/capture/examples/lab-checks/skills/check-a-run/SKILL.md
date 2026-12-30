---
name: check-a-run
description: Check a beamline run file before analysing it - open it, confirm the detector and the energy units, and flag missing frames. Use when the person brings a new run or asks whether a run is usable.
---

# Check a run

Inputs: the run file the person names; the expected frame count (ask if unknown).

1. Open the file and list its groups.
2. Confirm the detector name in `/entry/instrument/detector/name`.
3. Read the energy axis and its `units` attribute; this lab records energies in keV.
4. Count the frames and compare with the expected count; name any gap.
5. Report: usable or not, and why, in two sentences.
