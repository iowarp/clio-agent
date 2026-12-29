"""Paths in what a program says, between the machine it runs on and CLIO's."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote, unquote, urlparse

from clio_agent.gact.external_agents.types import ExternalAgentError, ExternalAgentLauncher

_PATH_VALUE_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "access_path",
        "cwd",
        "dir",
        "directory",
        "target",
        "source",
        "destination",
    }
)
_URI_VALUE_KEYS = frozenset({"uri", "file_uri"})
_PATH_LIST_KEYS = frozenset({"files", "paths", "file_paths", "access_paths", "targets"})


def _is_unmapped_guest_path(value: str, *, route: str) -> bool:
    """Return True when a non-local guest path remained an unmapped POSIX path."""
    if route == "local" or not value:
        return False
    stripped = value.strip()
    if stripped.startswith("/"):
        return True
    if stripped.lower().startswith("file:///"):
        rest = stripped[len("file:///") :]
        # Windows drive file URI looks like file:///D:/...; anything without a drive
        # letter (e.g. file:///mnt/d/... or file:///home/...) is still a guest POSIX URI.
        if not (len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":"):
            return True
    return False


class PathMapper:
    """The path mapping of one program's launcher. On the ``local`` route a path is itself."""

    def __init__(self, launcher: Callable[[], ExternalAgentLauncher | None]) -> None:
        self._get_launcher = launcher

    def to_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        if route == "local" or not raw_path:
            return raw_path
        launcher = self._get_launcher()
        if launcher is None:
            raise ExternalAgentError(
                f"Cannot map host path {raw_path!r} on route {route!r}: no launcher configured",
                reason="unmapped_host_path",
                path=raw_path,
                route=route,
            )
        try:
            return launcher.map_path_to_agent(raw_path, route=route, distro=distro)
        except TypeError:
            try:
                return launcher.map_path_to_agent(raw_path)
            except Exception as exc:  # noqa: BLE001
                raise ExternalAgentError(
                    f"Failed to map host path {raw_path!r} for route {route!r}: {exc}",
                    reason="unmapped_host_path",
                    path=raw_path,
                    route=route,
                ) from exc
        except Exception as exc:  # noqa: BLE001
            raise ExternalAgentError(
                f"Failed to map host path {raw_path!r} for route {route!r}: {exc}",
                reason="unmapped_host_path",
                path=raw_path,
                route=route,
            ) from exc

    def from_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        if route == "local" or not raw_path:
            return raw_path
        launcher = self._get_launcher()
        if launcher is None:
            raise ExternalAgentError(
                f"Cannot map guest path {raw_path!r} on route {route!r}: no launcher configured",
                reason="unmapped_guest_path",
                path=raw_path,
                route=route,
            )
        try:
            mapped = launcher.map_path_from_agent(raw_path, route=route, distro=distro)
        except TypeError:
            try:
                mapped = launcher.map_path_from_agent(raw_path)
            except Exception as exc:  # noqa: BLE001
                raise ExternalAgentError(
                    f"Failed to map guest path {raw_path!r} on route {route!r}: {exc}",
                    reason="unmapped_guest_path",
                    path=raw_path,
                    route=route,
                ) from exc
        except Exception as exc:  # noqa: BLE001
            raise ExternalAgentError(
                f"Failed to map guest path {raw_path!r} on route {route!r}: {exc}",
                reason="unmapped_guest_path",
                path=raw_path,
                route=route,
            ) from exc
        if _is_unmapped_guest_path(mapped, route=route):
            raise ExternalAgentError(
                f"Guest path {raw_path!r} could not be translated to a host path on route {route!r}",
                reason="unmapped_guest_path",
                path=raw_path,
                mapped=mapped,
                route=route,
            )
        return mapped

    def uri(self, raw_uri: str, *, route: str = "local", distro: str = "") -> str:
        if route == "local" or not raw_uri or not raw_uri.startswith("file://"):
            return raw_uri
        # Pass the full file:// URI directly first: URI-aware launchers (like clio-coder's
        # WSL mapper) decode percent-encoding, normalize drive letters, and re-encode cleanly.
        direct = self.from_agent(raw_uri, route=route, distro=distro)
        if direct != raw_uri and not _is_unmapped_guest_path(direct, route=route):
            return direct
        parsed = urlparse(raw_uri)
        decoded_path = unquote(parsed.path or "")
        if not decoded_path:
            raise ExternalAgentError(
                f"Guest file URI {raw_uri!r} has an empty path",
                reason="unmapped_guest_path",
                path=raw_uri,
                route=route,
            )
        mapped = self.from_agent(decoded_path, route=route, distro=distro)
        norm = mapped.replace("\\", "/")
        encoded = quote(norm, safe="/:")
        result = f"file:///{encoded}" if not encoded.startswith("/") else f"file://{encoded}"
        if _is_unmapped_guest_path(result, route=route):
            raise ExternalAgentError(
                f"Guest file URI {raw_uri!r} could not be translated to a host URI",
                reason="unmapped_guest_path",
                path=raw_uri,
                route=route,
            )
        return result

    def locations(self, rows: Any, *, route: str = "local", distro: str = "") -> list[Any]:
        if not isinstance(rows, list):
            return []
        mapped: list[Any] = []
        for loc in rows:
            if isinstance(loc, Mapping) and isinstance(loc.get("path"), str):
                mapped.append(
                    {
                        **loc,
                        "path": self.from_agent(loc["path"], route=route, distro=distro),
                    }
                )
            elif isinstance(loc, str):
                mapped.append(self.from_agent(loc, route=route, distro=distro))
            else:
                mapped.append(loc)
        return mapped

    def payload(self, value: Any, *, route: str = "local", distro: str = "") -> Any:
        """Recursively map agent paths and file:// URIs in structured tool payloads."""
        if route == "local":
            return value
        if isinstance(value, list):
            return [self.payload(item, route=route, distro=distro) for item in value]
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for key, item in value.items():
                key_l = str(key).lower()
                if key_l in _PATH_VALUE_KEYS and isinstance(item, str):
                    out[key] = self.from_agent(item, route=route, distro=distro)
                elif key_l in _URI_VALUE_KEYS and isinstance(item, str):
                    out[key] = self.uri(item, route=route, distro=distro)
                elif key_l in _PATH_LIST_KEYS and isinstance(item, list):
                    out[key] = [
                        self.from_agent(p, route=route, distro=distro)
                        if isinstance(p, str)
                        else self.payload(p, route=route, distro=distro)
                        for p in item
                    ]
                elif isinstance(item, (Mapping, list)):
                    out[key] = self.payload(item, route=route, distro=distro)
                else:
                    out[key] = item
            return out
        return value
