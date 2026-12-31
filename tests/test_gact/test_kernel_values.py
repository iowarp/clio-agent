"""What a script cell gives back: a structured value beside the text the model reads."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any


def test_kernel_execute_emits_structured_value_and_preserves_model_text_repr(
    tmp_path: Path,
) -> None:
    from clio_agent.gact.code_mode import kernel_main
    from clio_agent.gact.code_mode.tool import model_text

    loop = asyncio.new_event_loop()
    try:
        namespace: dict[str, Any] = {"__name__": "__main__"}
        cases = [
            ("True", True, "True"),
            ("'pass'", "pass", "'pass'"),
            ("{'ok': True, 'count': 3}", {"ok": True, "count": 3}, "{'ok': True, 'count': 3}"),
        ]
        with open(tmp_path / "kernel_capture.log", "wb+") as capture:
            for code, expected_value, expected_repr in cases:
                done = kernel_main._execute(loop, namespace, code, capture)
                assert done["ok"] is True
                assert done["value"] == expected_value
                assert type(done["value"]) is type(expected_value)
                assert done["value_repr"] == expected_repr
                # Must stay strict-JSON serializable (allow_nan=False).
                json.dumps(done, allow_nan=False)
                rendered = model_text(
                    {
                        "status": "completed",
                        "output": done["output"],
                        "value": done["value"],
                        "value_repr": done["value_repr"],
                        "error": done["error"],
                        "calls": 0,
                        "failed_calls": 0,
                    }
                )
                assert f"Value: {expected_repr}" in rendered
    finally:
        loop.close()

    # Non-finite floats and cyclic containers degrade safely without raising or producing NaN.
    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    structured_nan = kernel_main._structured_value({"bad": float("nan"), "loop": cyclic})
    assert isinstance(structured_nan["bad"], str)
    assert isinstance(structured_nan["loop"], dict)
    assert isinstance(structured_nan["loop"]["self"], str)
    json.dumps(structured_nan, allow_nan=False)
