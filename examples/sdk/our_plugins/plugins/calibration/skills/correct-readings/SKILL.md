---
name: correct-readings
description: How our lab corrects raw sensor readings. Use it whenever readings are compared, averaged or reported.
---

# Correcting readings

A raw reading is wrong by a fixed offset that differs per sensor.

- Get the offset of each sensor from the `calibration` tools and add it to the reading. Do
  not guess one, and do not use the offset of another sensor.
- Report the corrected value to two decimals, with the raw one in brackets.
