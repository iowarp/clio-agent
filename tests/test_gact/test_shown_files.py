"""A picture a script showed the model from the scratch folder reaches the person, and no other file.

The person's app reads it by the address its block carries. The scratch folder itself, another
conversation's pictures and anything that is no picture or PDF stay out of reach.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from clio_agent.gact import context, viewed_media
from clio_agent.gact.agents.native_presenters_workspace_file import viewed_file_block
from clio_agent.gact.app import build_app
from clio_agent.gact.view_image_tool import _descriptor
from clio_agent.runtime.session_scratch import session_scratch_dir
from clio_agent.tools.execution import tool_workspace_context


def test_what_the_model_was_shown_is_served_and_nothing_else(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: True
    client = TestClient(app, base_url="http://127.0.0.1:17800")
    root = tmp_path / "project"
    root.mkdir()
    made = {"name": "p", "root_path": str(root), "metadata": {}}
    workspace = client.post("/v1/workspaces", json=made).json()["id"]
    one, other = (
        client.post("/v1/sessions", json={"workspace_id": workspace}).json()["id"] for _ in "ab"
    )
    out = io.BytesIO()
    Image.new("RGB", (4, 3), "teal").save(out, "PNG")
    png = out.getvalue()
    scratch = session_scratch_dir(one)
    assert scratch is not None
    (scratch / "zoom.png").write_bytes(png)
    (scratch / "unseen.png").write_bytes(png + b"0")

    # A script names the folder by its TMPDIR, which is a short link where the path is long.
    link = tmp_path / "short"
    link.symlink_to(scratch, target_is_directory=True)
    token = context.set_session_id(one)
    with tool_workspace_context(str(root)):
        block = viewed_file_block(
            {**_descriptor(str(link / "zoom.png")), "attached_to_model": True}, "attached-1"
        )
        _where, page = viewed_media.snapshot(b"<!doctype html><script>1</script>", ".html")
    context.reset(token)
    assert block is not None
    assert block["uri"] == f"/v1/sessions/{one}/shown/{hashlib.sha256(png).hexdigest()}"
    # The model saw this one: what is in the folder afterwards changes nothing.
    (scratch / "zoom.png").unlink()
    shown = client.get(block["uri"])
    assert (shown.status_code, shown.content) == (200, png)
    assert shown.headers["content-type"] == "image/png"
    assert shown.headers["x-content-type-options"] == "nosniff"

    def refused(session: str, sha256: str) -> bool:
        return client.get(f"/v1/sessions/{session}/shown/{sha256}").status_code == 404

    assert refused(other, block["sha256"])
    assert refused(one, hashlib.sha256(png + b"0").hexdigest())
    assert refused(one, block["sha256"][:24] + "0" * 40)
    assert refused(one, page)
    assert refused(one, "zoom.png")
