import asyncio
import json
import tempfile
from pathlib import Path

import win_copilot_1972_1973_proof as p


async def verify(root):
    sdk = p.ControlledSDK()
    sdk.install()
    try:
        engine = p.AsyncCopilotEngine("gpt-5", cwd=str(root))
        tool = p._fs_tools()[0]
        target = root / "guard.txt"
        valid = {"path": str(target), "content": p.EXACT_PAYLOAD}
        for index, value in enumerate(('{"path":', '{"path":"x"} trailing', 'null', 'true', '42', False, 42)):
            sdk.script.append(p._tool_round((f"bad-{index}", "write_file", value)))
            request = p.Request(model="copilot/gpt-5", system="System.",
                                messages=(p.Message.user(f"input {index}"),), tools=(tool,))
            try:
                await engine.complete(request)
            except p.ServerError as exc:
                assert "tool arguments" in str(exc), exc
                assert not sdk.script and not target.exists()
            else:
                raise AssertionError(f"malformed arguments accepted: {index}")
            sdk.script.append(p._tool_round((f"ok-{index}", "write_file", json.dumps(valid))))
            result = await engine.complete(request)
            call, = [part for part in result.message.parts if isinstance(part, p.ToolCallPart)]
            assert call.id == f"ok-{index}" and call.name == "write_file" and call.input == valid
            assert not sdk.script
            print("REJECTED AND RECOVERED", index, type(value).__name__)
    finally:
        sdk.uninstall()


with tempfile.TemporaryDirectory() as work:
    asyncio.run(verify(Path(work)))
