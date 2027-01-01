"""Journey: an organization no longer allows sign-ins in plain files.

The person had secrets saved there. CLIO starts, still works with a model that needs no key, says
why the sign-ins are gone, and moves them once the encrypted vault is opened.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import Clio

from clio_agent.vault.store.entry_files import EntryFileStore

pytestmark = pytest.mark.e2e

_SAVE = (
    "import sys; from clio_agent.vault import get_vault; "
    "get_vault().set_secret('plugin/token', sys.argv[1]); print(get_vault().directory)"
)


# One boot of a real server and one turn.
@pytest.mark.timeout(400)
def test_earlier_sign_ins_move_into_the_vault_the_policy_asks_for(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    policy = tmp_path / "policy.yaml"
    # No store is chosen for the vault: on this home it is the plain files.
    no_keyring = {"CLIO_SECRET_STORE": "file"}
    clio = own_clio(extra_env=no_keyring)
    saved = subprocess.run(  # noqa: S603 - fixed argv
        [clio.python, "-c", _SAVE, "kept-in-a-file"],
        env=clio.env(),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    files = EntryFileStore(Path(saved.strip().splitlines()[-1]))
    assert len(files.files()) == 1

    policy.write_text("locked: {secrets.mode: encrypted_or_os}\n", encoding="utf-8")
    clio.extra_env |= {
        "CLIO_MANAGED_POLICY_PATH": str(policy),
        "CLIO_SECRET_STORE": "encrypted_file",
    }
    clio.start()
    clio.model.play([], default={"text": "Hello back."})
    with clio.client() as client:
        result = client.session(title="Secrets").run("Hello.")
        assert (result.status, result.text) == ("completed", "Hello back."), clio.explain()

    def notices() -> list[str]:
        return [row["reason"] for row in clio.get("/v1/policy/effective")["notices"]]

    assert notices() == ["earlier_sign_ins_need_unlock"]
    assert clio.get("/v1/auth/posture")["earlier_sign_ins"] == "earlier_sign_ins_need_unlock"
    assert len(files.files()) == 1

    unlocked = clio.post("/v1/auth/vault/unlock", {"passphrase": "correct horse"})
    assert (unlocked["locked"], unlocked["earlier_sign_ins"]) == (False, "")
    assert notices() == [] and files.files() == []
    receipt = json.loads((files.directory / "plain_file_receipt.json").read_text(encoding="utf-8"))
    assert receipt["named_secrets"] == ["plugin/token"]
    assert "kept-in-a-file" not in clio.log_path().read_text(encoding="utf-8")
