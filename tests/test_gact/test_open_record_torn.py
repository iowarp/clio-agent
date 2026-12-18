"""One half-written open record does not keep every conversation from starting."""

from __future__ import annotations

import json
from collections.abc import Iterator

from clio_agent.arc.blob_frame import BlobDecodeError
from clio_agent.gact import task_index_records
from clio_agent.gact.task_index_records import OPEN_KIND


class _Store:
    def __init__(self, rows: dict[str, bytes | None]) -> None:
        self.rows = rows

    def scan_names(self, kind: str, prefix: str = "") -> Iterator[str]:
        assert kind == OPEN_KIND
        return iter(sorted(self.rows))

    def get(self, kind: str, name: str) -> bytes | None:
        value = self.rows[name]
        if value is None:
            raise BlobDecodeError(name)
        return value


def _index(store: _Store) -> object:
    index = object.__new__(task_index_records.TaskIndex)
    index.__dict__.update(
        store=store, _open=None, _open_lock=__import__("threading").Lock(), open_listings=0
    )
    index.undecodable_open = []
    return index


def test_a_torn_open_record_is_named_and_the_rest_are_listed(monkeypatch) -> None:
    """SABOTAGE: let the decode error out and the task runtime fails for every session."""
    seen: list[tuple[object, ...]] = []
    monkeypatch.setattr(task_index_records.trace, "event", lambda *args: seen.append(args))
    good = json.dumps({"session_id": "sess_a", "created_at": "1"}).encode()
    index = _index(_Store({"m~sess_a~x1": None, "t~sess_a~h1": good, "t~sess_b~h2": b"{not json"}))

    rows = index.open_records()

    assert rows == [("t~sess_a~h1", {"session_id": "sess_a", "created_at": "1"})]
    assert index.undecodable_open == ["m~sess_a~x1", "t~sess_b~h2"]
    assert [args[2] for args in seen] == [task_index_records.OPEN_RECORD_UNDECODABLE] * 2
