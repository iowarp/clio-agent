"""Find a package's modules, so that adding a module is all it takes to extend it.

:mod:`clio.run_settings` (settings of a run) and :mod:`clio.definition` (attributes of an
agent class) are such packages.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from types import ModuleType


def load_modules(package: str, declares: str, hooks: frozenset[str]) -> tuple[ModuleType, ...]:
    """Import every module of ``package``, in name order, and check what each defines.

    Args:
        package: The package's import name.
        declares: The dict each module must define: the names it owns, with meanings.
        hooks: The public functions a module may define.

    Raises:
        TypeError: A module lacks ``declares``, defines a public function that is not a
            hook (nothing would call it), or owns a name another module owns.
    """

    found: list[ModuleType] = []
    owners: dict[str, str] = {}
    path = importlib.import_module(package).__path__
    for name in sorted(info.name for info in pkgutil.iter_modules(path)):
        if name.startswith("_"):
            continue
        module = importlib.import_module(f"{package}.{name}")
        owned = getattr(module, declares, None)
        if not isinstance(owned, dict):  # empty: it owns no name and only takes part
            raise TypeError(f"{module.__name__} must define {declares}, a dict of name: meaning")
        for key in owned:
            if key in owners:
                raise TypeError(f"{module.__name__} and {owners[key]} both declare {key!r}")
            owners[key] = module.__name__
        for public, function in inspect.getmembers(module, inspect.isfunction):
            own = function.__module__ == module.__name__
            if own and not public.startswith("_") and public not in hooks:
                raise TypeError(
                    f"{module.__name__}.{public} is not called by anything. A module here may "
                    f"define: {', '.join(sorted(hooks))}; start a helper's name with '_'."
                )
        found.append(module)
    return tuple(found)
