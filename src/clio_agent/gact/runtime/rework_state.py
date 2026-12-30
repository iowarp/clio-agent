"""State initializers introduced by the Codex rework."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.datastructures import State

_A2UI_STATE_KEYS = frozenset(
    {
        "a2ui_store",
        "a2ui_catalogs",
        "a2ui_surface_index",
        "a2ui_ledger_degradation",
    }
)


def initialize_a2ui_store(app: FastAPI, state_root: Path) -> None:
    """Install the transcript-projected A2UI service on application state.

    The pre-release sidecar is deliberately not imported: its records can race
    the authoritative message log and never shipped as a compatibility promise.
    If one remains locally, retain it untouched and expose a typed superseded
    notice so operators can remove it after inspecting the evidence.
    """

    from clio_agent.gact.a2ui_catalogs.registry import CatalogRegistry  # noqa: PLC0415
    from clio_agent.gact.a2ui_store import A2UIStore  # noqa: PLC0415
    from clio_agent.gact.a2ui_surface_index import (  # noqa: PLC0415
        INDEX_DIRNAME,
        A2UISurfaceIndex,
    )

    legacy_path = state_root / "a2ui-surfaces.json"
    app.state.a2ui_ledger_degradation = (
        {
            "reason": "a2ui_ledger_superseded",
            "source_path": str(legacy_path),
            "replacement": "session_message_log",
        }
        if legacy_path.exists()
        else None
    )
    # The registry (docs/design/a2ui-compat-campaign-2026-09.md S2) is the
    # ONE new app.state store this slice adds: builtin catalogs load once here;
    # plugin-declared catalogs are discovered live on every lookup.
    app.state.a2ui_catalogs = CatalogRegistry()
    # The per-session index of A2UI parts the store folds, so listing a
    # session's surfaces never loads its whole message ledger.
    app.state.a2ui_surface_index = A2UISurfaceIndex(state_root / INDEX_DIRNAME)
    app.state.a2ui_store = A2UIStore(app=app, bus=app.state.bus)


def _initialize_composer(app: FastAPI, state_root: Path) -> None:
    from clio_agent.gact.composer_runtime import initialize_composer_state  # noqa: PLC0415

    initialize_composer_state(app, state_root)


def _initialize_infrastructure(app: FastAPI, state_root: Path) -> None:
    from clio_agent.gact.infrastructure.app_state import (  # noqa: PLC0415
        initialize_infrastructure_state,
    )

    initialize_infrastructure_state(app, state_root)


#: The stores that turns, tools and other routes read, and what makes them. The routes that
#: own them mount on demand, so none may depend on such a mount having happened.
_LAZY_STATE: tuple[tuple[frozenset[str], Callable[[FastAPI, Path], None]], ...] = (
    (_A2UI_STATE_KEYS, initialize_a2ui_store),
    (
        frozenset(
            {
                "resource_store",
                "resource_delivery_store",
                "resource_processing_store",
                "resource_converter_factory",
                "legacy_message_intents_path",
            }
        ),
        _initialize_composer,
    ),
    (frozenset({"infrastructure_store"}), _initialize_infrastructure),
)


class _LazyState(State):
    """Starlette ``State`` that makes the stores of :data:`_LAZY_STATE` on first access.

    Importing ``clio_schemas`` and ``a2ui_catalogs`` alone takes ~1.1 s on cold start.
    Materializing on first access keeps ``build_app()`` fast without changing any caller
    contract.
    """

    def __init__(self, app: FastAPI, state_root: Path, initial: dict[str, Any]) -> None:
        super().__init__(initial)
        self.__dict__["_lazy_app"] = app
        self.__dict__["_lazy_state_root"] = state_root
        self.__dict__["_lazy_lock"] = threading.RLock()
        self.__dict__["_lazy_made"] = set()

    def __getattr__(self, key: str) -> Any:
        for number, (keys, make) in enumerate(_LAZY_STATE):
            if key not in keys or key in self._state or number in self.__dict__["_lazy_made"]:
                continue
            with self.__dict__["_lazy_lock"]:
                if number not in self.__dict__["_lazy_made"]:
                    make(self.__dict__["_lazy_app"], self.__dict__["_lazy_state_root"])
                    self.__dict__["_lazy_made"].add(number)
        return super().__getattr__(key)


def install_lazy_state(app: FastAPI, state_root: Path) -> None:
    """Wrap ``app.state`` so its lazy stores are made on first access.

    Share the existing ``State._state`` dict instead of copying it so
    middlewares that captured ``app.state`` earlier (such as
    ``BearerAuthMiddleware`` and ``OriginGuardMiddleware``) continue to observe
    attributes registered later on ``app.state`` (for example
    ``session_export_downloads`` mounted lazily).
    """
    existing = getattr(app.state, "_state", None)
    if not isinstance(existing, dict):
        existing = {}
    app.state = _LazyState(app, state_root, existing)


def initialize_session_defaults(app: FastAPI, sessions_path: Path | None) -> None:
    """Install the persisted session-defaults store on application state."""

    from clio_agent.gact.session_defaults import SessionDefaultsStore  # noqa: PLC0415

    app.state.session_defaults = SessionDefaultsStore(
        path=(sessions_path.parent / "session-defaults.json") if sessions_path else None
    )
