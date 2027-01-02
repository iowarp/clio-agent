"""The keys of ``ai.iowarp.clio`` that declare parts of a plugin and what it may reach.

``tabs`` and ``navigation``, ``viewers``, ``data``, ``roles``, ``settings`` and ``sign_ins``
declare parts;
``network``, ``capabilities``, ``requirements``, ``npm_requirements`` and ``runtimes`` say what the plugin's code
reaches and needs. :func:`parse_parts` checks them and gives the values the class reader
gives (:mod:`.declaration`), so a released package and a class are described alike.

A manifest is checked for its shape here. Whether a page is in the package is for the
reader of its files.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from pydantic import BaseModel, ConfigDict

from clio._npm import parse_npm
from clio.model import Prefers
from clio_agent.plugins.declaration import (
    Capability,
    Connection,
    DataPart,
    MentionPart,
    RoleKind,
    RolePart,
    RuntimeId,
    SettingPart,
    SignInPart,
    TabPart,
    ViewerPart,
)
from clio_agent.plugins.findings import MANIFEST_FILE, FindingCode, ManifestError
from clio_agent.plugins.network_hosts import check_host

_VIEW_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_VIEWER_FIELDS = (
    "id",
    "title",
    "titles",
    "icon",
    "files",
    "companions",
    "page",
    "edits",
    "default",
)
_MENTION_FIELDS = ("id", "title", "titles", "icon", "files", "find", "describe")
_ROLE_FIELDS = ("title", "description", "kind", "prefers")
_SETTING_FIELDS = ("name", "title", "description", "default")
_SIGN_IN_FIELDS = ("name", "title", "description", "connection", "hosts", "header", "scheme")
#: The name of a header, and the word before the sign-in in it.
_HEADER_WORD = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")


#: What a person and an author do about a word only a newer CLIO knows.
NEWER_CLIO = (
    "If a newer CLIO added it, update CLIO; the author states that version as "
    "min_clio_version in the marketplace's marketplace.json"
)


class ManifestParts(BaseModel):
    """What the manifest declares of a plugin's parts and access."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The tabs, then the navigation page.
    tabs: tuple[TabPart, ...] = ()
    viewers: tuple[ViewerPart, ...] = ()
    data: tuple[DataPart, ...] = ()
    mentions: tuple[MentionPart, ...] = ()
    roles: tuple[RolePart, ...] = ()
    settings: tuple[SettingPart, ...] = ()
    sign_ins: tuple[SignInPart, ...] = ()
    network: tuple[str, ...] = ()
    capabilities: tuple[Capability, ...] = ()
    requirements: tuple[str, ...] = ()
    npm_requirements: tuple[str, ...] = ()
    runtimes: tuple[RuntimeId, ...] = ()
    accounts: tuple[str, ...] = ()


def parse_parts(ext: Mapping[str, Any], where: str, navigation_id: str) -> ManifestParts:
    """Check and read the keys of this module from the extension object ``ext``.

    Args:
        ext: The extension object. ``tabs`` and ``navigation`` have been checked already.
        where: What the messages start with: the plugin and the namespace.
        navigation_id: The id of a navigation page that states none.

    Raises:
        ManifestError: A value is not valid.
    """

    tabs = [_tab(row) for row in ext.get("tabs") or []]
    if ext.get("navigation"):
        tabs.append(_tab({"id": navigation_id, **ext["navigation"]}, navigation=True))
    # One view is opened by its id alone, whether it is a tab, the page or a viewer.
    seen = {tab.name for tab in tabs}
    return ManifestParts(
        tabs=tuple(tabs),
        viewers=tuple(
            _viewer(row, f"{where}.viewers[{index}]", seen)
            for index, row in enumerate(_list(ext, "viewers", where))
        ),
        data=tuple(DataPart(name=name, file=MANIFEST_FILE) for name in _names(ext, "data", where)),
        mentions=_mentions(_list(ext, "mentions", where), f"{where}.mentions"),
        roles=_roles(ext.get("roles", {}), f"{where}.roles"),
        settings=_settings(_list(ext, "settings", where), f"{where}.settings"),
        sign_ins=_sign_ins(_list(ext, "sign_ins", where), f"{where}.sign_ins"),
        network=tuple(
            _host(host, f"{where}.network[{index}]")
            for index, host in enumerate(_unique(ext, "network", where))
        ),
        capabilities=_words(ext, "capabilities", where, Capability),
        requirements=tuple(
            _requirement(text, f"{where}.requirements[{index}]")
            for index, text in enumerate(_unique(ext, "requirements", where))
        ),
        npm_requirements=tuple(
            _npm_requirement(text, f"{where}.npm_requirements[{index}]")
            for index, text in enumerate(_unique(ext, "npm_requirements", where))
        ),
        runtimes=_words(ext, "runtimes", where, RuntimeId),
        accounts=tuple(str(row["provider"]) for row in ext.get("accounts") or []),
    )


# --------------------------------------------------------------- checks tabs share


def check_object(value: Any, fields: tuple[str, ...], where: str) -> dict[str, Any]:
    """``value`` if it is an object with no field beside ``fields``."""

    if not isinstance(value, dict):
        raise ManifestError(f"{where} must be an object")
    if unknown := sorted(set(value) - set(fields)):
        raise ManifestError(
            f"{where} has {', '.join(map(repr, unknown))}, and may set only {', '.join(fields)}",
            code=FindingCode.manifest_key_unknown,
            fix=NEWER_CLIO,
        )
    return value


def check_id(value: Any, where: str, seen: set[str]) -> str:
    """``value`` if it is an id that no other one in ``seen`` has; adds it."""

    if not isinstance(value, str) or not _VIEW_ID.fullmatch(value) or value in seen:
        raise ManifestError(f"{where}.id must be a unique id of a-z, 0-9 and '-'")
    seen.add(value)
    return value


def check_title(value: Any, where: str) -> str:
    """``value`` without its outer spaces, if it is text of 1 to 40 characters."""

    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 40:
        raise ManifestError(f"{where} must be text of 1 to 40 characters")
    return value.strip()


def check_titles(titles: Any, where: str) -> dict[str, str]:
    """``titles``: optional, the ``title`` in other languages, ``{BCP 47 tag: text}``."""
    from clio_agent.tools.request_locale import normalize  # noqa: PLC0415

    if titles is None:
        return {}
    if not isinstance(titles, dict) or not all(
        isinstance(tag, str)
        and normalize(tag) == tag
        and isinstance(text, str)
        and 1 <= len(text.strip()) <= 40
        for tag, text in titles.items()
    ):
        raise ManifestError(
            f"{where} must map language tags (such as es or pt-BR) to text of 1 to 40 characters"
        )
    return {tag: text.strip() for tag, text in titles.items()}


def check_page(value: Any, where: str) -> str:
    """``value`` if it is the path of an HTML file inside the plugin."""

    fix = "Write its path inside the plugin's folder, such as views/structures.html"
    if not isinstance(value, str) or not value.lower().endswith((".html", ".htm")):
        raise ManifestError(f"{where} must be an HTML file of the plugin", fix=fix)
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value or ":" in value:
        raise ManifestError(
            f"{where} {value!r} leaves the plugin's folder",
            code=FindingCode.plugin_path_outside,
            fix=fix,
        )
    if not value.isprintable() or path.as_posix() != value:
        raise ManifestError(f"{where} {value!r} is not a plain path", fix=fix)
    return value


# -------------------------------------------------------------------------- one key


def _tab(row: Mapping[str, Any], *, navigation: bool = False) -> TabPart:
    return TabPart(
        name=row["id"],
        title=row["title"].strip(),
        titles={tag: text.strip() for tag, text in (row.get("titles") or {}).items()},
        icon=row.get("icon") or "",
        page=row.get("page") or "",
        resource=row.get("resource") or "",
        server=row.get("server") or "",
        navigation=navigation,
        links=tuple(row.get("links") or ()),
        sources=dict(row.get("sources") or {}),
        file=MANIFEST_FILE,
    )


def _viewer(row: Any, where: str, seen: set[str]) -> ViewerPart:
    entry = check_object(row, _VIEWER_FIELDS, where)
    if not isinstance(entry.get("icon", ""), str):
        raise ManifestError(f"{where}.icon must be an icon name")
    for flag in ("edits", "default"):
        if not isinstance(entry.get(flag, False), bool):
            raise ManifestError(f"{where}.{flag} must be true or false")
    files = _patterns(entry.get("files"), f"{where}.files")
    if not files:
        raise ManifestError(
            f"{where}.files must name the files it opens", fix='Write a pattern, such as "*.cif"'
        )
    return ViewerPart(
        name=check_id(entry.get("id"), where, seen),
        title=check_title(entry.get("title"), f"{where}.title"),
        titles=check_titles(entry.get("titles"), f"{where}.titles"),
        icon=entry.get("icon", ""),
        files=files,
        companions=_patterns(entry.get("companions", []), f"{where}.companions"),
        page=check_page(entry.get("page"), f"{where}.page"),
        edits=entry.get("edits", False),
        default=entry.get("default", False),
        file=MANIFEST_FILE,
    )


def _mentions(rows: list[Any], where: str) -> tuple[MentionPart, ...]:
    mentions: list[MentionPart] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        at = f"{where}[{index}]"
        entry = check_object(row, _MENTION_FIELDS, at)
        if not isinstance(entry.get("icon", ""), str):
            raise ManifestError(f"{at}.icon must be an icon name")
        mentions.append(
            MentionPart(
                name=check_id(entry.get("id"), at, seen),
                title=check_title(entry.get("title"), f"{at}.title"),
                titles=check_titles(entry.get("titles"), f"{at}.titles"),
                icon=entry.get("icon", ""),
                files=_patterns(entry.get("files", []), f"{at}.files"),
                find=_name(entry.get("find"), f"{at}.find"),
                describe=_name(entry.get("describe"), f"{at}.describe"),
                file=MANIFEST_FILE,
            )
        )
    return tuple(mentions)


def _patterns(value: Any, where: str) -> tuple[str, ...]:
    """Patterns over a file's name, with no folder: ``*.cif``."""

    if not isinstance(value, list) or not all(
        isinstance(text, str)
        and text.isprintable()
        and 1 <= len(text) <= 100
        and "/" not in text
        and "\\" not in text
        and text.strip()
        for text in value
    ):
        raise ManifestError(
            f"{where} must list patterns over a file's name",
            fix='Write each as "*.cif", with no folder and at most 100 characters',
        )
    return tuple(dict.fromkeys(value))


def _roles(value: Any, where: str) -> tuple[RolePart, ...]:
    if not isinstance(value, dict):
        raise ManifestError(f"{where} must map role names to objects")
    roles = []
    for name, row in value.items():
        at = f"{where}.{name}"
        _name(name, at)
        entry = check_object(row, _ROLE_FIELDS, at)
        prefers = entry.get("prefers", {})
        try:
            prefers = Prefers.from_dict(prefers).to_dict()
        except (TypeError, ValueError) as exc:
            raise ManifestError(f"{at}.prefers: {exc}") from exc
        roles.append(
            RolePart(
                name=name,
                title=_text(entry, "title", at),
                description=_text(entry, "description", at, required=True),
                role=_word(entry.get("kind", RoleKind.text), f"{at}.kind", RoleKind),
                prefers=prefers,
                file=MANIFEST_FILE,
            )
        )
    return tuple(roles)


def _settings(rows: list[Any], where: str) -> tuple[SettingPart, ...]:
    settings: dict[str, SettingPart] = {}
    for index, row in enumerate(rows):
        at = f"{where}[{index}]"
        entry = check_object(row, _SETTING_FIELDS, at)
        name = _name(entry.get("name"), f"{at}.name")
        if name in settings:
            raise ManifestError(f"{at}.name {name!r} is used twice")
        default = entry.get("default")
        if not isinstance(default, bool | int | float | str) or (
            isinstance(default, float) and not math.isfinite(default)
        ):
            raise ManifestError(
                f"{at}.default must be text, a number, true or false",
                fix="Give the value the setting has until the person changes it",
            )
        settings[name] = SettingPart(
            name=name,
            title=check_title(entry.get("title"), f"{at}.title"),
            description=_text(entry, "description", at),
            default=default,
            file=MANIFEST_FILE,
        )
    return tuple(settings.values())


def _sign_ins(rows: list[Any], where: str) -> tuple[SignInPart, ...]:
    sign_ins: dict[str, SignInPart] = {}
    for index, row in enumerate(rows):
        at = f"{where}[{index}]"
        entry = check_object(row, _SIGN_IN_FIELDS, at)
        name = _name(entry.get("name"), f"{at}.name")
        if name in sign_ins:
            raise ManifestError(f"{at}.name {name!r} is used twice")
        connection = entry.get("connection")
        if connection is not None:
            connection = _word(connection, f"{at}.connection", Connection)
        title = entry.get("title")
        if title is not None or connection is None:
            title = check_title(title, f"{at}.title")
        hosts = _unique(entry, "hosts", at)
        if not hosts:
            raise ManifestError(
                f"{at}.hosts must name the hosts the sign-in is for",
                fix='Write each as "api.example.org"',
            )
        given = tuple(_host(host, f"{at}.hosts") for host in hosts)
        if connection is not None:
            _own_hosts(connection, given, f"{at}.hosts")
        words = {key: entry.get(key, usual) for key, usual in _SIGN_IN_USUAL.items()}
        for key, value in words.items():
            if not isinstance(value, str) or not (
                _HEADER_WORD.fullmatch(value) or (key == "scheme" and not value)
            ):
                raise ManifestError(f"{at}.{key} {value!r} must be one word")
        sign_ins[name] = SignInPart(
            name=name,
            title=title or "",
            description=_text(entry, "description", at),
            connection=connection,
            hosts=given,
            **words,
            file=MANIFEST_FILE,
        )
    return tuple(sign_ins.values())


def _own_hosts(connection: Connection, hosts: tuple[str, ...], where: str) -> None:
    """A provider's key goes to the provider alone."""

    from clio_agent.providers.api_hosts import provider_api_hosts  # noqa: PLC0415

    known = provider_api_hosts(connection)
    if known is not None and (others := [host for host in hosts if host not in known]):
        raise ManifestError(
            f"{where}: {', '.join(others)} is not a host of {connection}, and the person's "
            "sign-in to it goes nowhere else",
            fix=f"Use {', '.join(sorted(known))}. To ask a model, use host.models: a "
            "provider's key goes only to the provider",
        )


_SIGN_IN_USUAL = {key: str(SignInPart.model_fields[key].default) for key in ("header", "scheme")}


def _host(value: str, where: str) -> str:
    """One exact host, on the internet, the person's network or this computer."""

    host = value.lower()
    try:
        return check_host(host)
    except ValueError as exc:
        raise ManifestError(
            f"{where} {value!r} {exc}",
            fix="Write one exact host, such as api.example.org, or localhost:8888 for a "
            "service on this computer, with no https://, path or *",
        ) from exc


def _requirement(value: str, where: str) -> str:
    """One package from the index, as PEP 508 text."""

    fix = "Write the package's name and version, such as pymatgen>=2026.1"
    try:
        requirement = Requirement(value)
    except InvalidRequirement as exc:
        raise ManifestError(f"{where} {value!r} is not a Python package", fix=fix) from exc
    if requirement.url:
        raise ManifestError(f"{where} {value!r} names an address or a folder", fix=fix)
    return value.strip()


def _npm_requirement(value: str, where: str) -> str:
    """One package of the npm registry, as ``name@version``."""

    try:
        return str(parse_npm(value))
    except ValueError as exc:
        raise ManifestError(
            f"{where} {value!r} {exc}",
            fix="Write the package's name and the exact version, such as katex@0.16.11",
        ) from exc


# ------------------------------------------------------------------------- shapes


def _list(ext: Mapping[str, Any], key: str, where: str) -> list[Any]:
    value = ext.get(key, [])
    if not isinstance(value, list):
        raise ManifestError(f"{where}.{key} must be a list")
    return value


def _unique(ext: Mapping[str, Any], key: str, where: str) -> list[str]:
    values = _list(ext, key, where)
    if not all(isinstance(value, str) and value.strip() for value in values):
        raise ManifestError(f"{where}.{key} must list text")
    if len({value.lower() for value in values}) != len(values):
        raise ManifestError(f"{where}.{key} names one twice")
    return values


def _names(ext: Mapping[str, Any], key: str, where: str) -> list[str]:
    return [_name(value, f"{where}.{key}") for value in _unique(ext, key, where)]


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ManifestError(
            f"{where}: {value!r} is not a name",
            fix="Use letters, digits, '_' and '-', starting with a letter, at most 64",
        )
    return value


def _text(entry: Mapping[str, Any], key: str, where: str, *, required: bool = False) -> str:
    value = entry.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise ManifestError(f"{where}.{key} must be text")
    return value.strip()


def _words[Word: StrEnum](
    ext: Mapping[str, Any], key: str, where: str, words: type[Word]
) -> tuple[Word, ...]:
    return tuple(_word(value, f"{where}.{key}", words) for value in _unique(ext, key, where))


def _word[Word: StrEnum](value: Any, where: str, words: type[Word]) -> Word:
    try:
        return words(value)
    except ValueError as exc:
        raise ManifestError(
            f"{where}: {value!r} is not one this CLIO knows",
            fix=f"Use one of {', '.join(words)}. {NEWER_CLIO}",
        ) from exc
