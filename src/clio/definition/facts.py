"""What a plugin is: its id and version, whom it is by, and what it needs of others.

Only a plugin has these here: an agent's own are in :mod:`clio.agent`.
"""

from __future__ import annotations

from typing import Any

from clio._rules import words_of
from clio.definition import PLUGIN, refuse
from clio.definition._lists import a_list, unique
from clio.model import Prefers, Requires
from clio.names import named
from clio.runtime import Platform
from clio.versions import PluginRef, VersionRangeError, parse_version, valid_plugin_id

ATTRIBUTES = {
    "id": "its address; default: the class name in kebab case",
    "title": "what a person calls it; default: the words of the class name",
    "version": "its version, needed only to share it",
    "author": "whom it is by",
    "license": "its license, such as `MIT`",
    "homepage": "the address of its page",
    "keywords": "words a person may search for",
    "category": "the kind of work it is for",
    "platforms": "the systems it runs on (`Platform`); default: all",
    "requires": "plugins it needs, by id or imported from a marketplace module",
    "members": "the plugins a `Pack` holds",
    "model": "what it needs of a model (`Requires`)",
    "prefers": "what it would like of a model (`Prefers`)",
}
APPLIES_TO = PLUGIN
_REFERENCES = ("requires", "members")
_MODEL = {"model": Requires, "prefers": Prefers}


def check(owner: type, name: str, value: Any) -> None:
    """Each fact is of its kind, and a reference can be read."""

    where = f"{owner.__name__}.{name}"
    if name in _MODEL:
        if value is not None and not isinstance(value, _MODEL[name]):
            shown = _MODEL[name].__name__
            raise refuse(owner, f"{where} takes {shown}(...); got {value!r}")
        return
    if name == "members" and getattr(owner, "kind", "") != "pack":
        raise refuse(owner, f"{where}: only a Pack has members.", fix="Write `requires`.")
    if name in _REFERENCES:
        refs = [_reference(owner, where, ref) for ref in a_list(owner, name, value, "plugins")]
        unique(owner, name, (ref.id for ref in refs), "entries for")
        return
    if name in ("keywords", "platforms"):
        for entry in a_list(owner, name, value, "words"):
            if name == "platforms":
                try:
                    named(where, entry, Platform)
                except TypeError as exc:
                    raise refuse(owner, str(exc)) from exc
            elif not isinstance(entry, str) or not entry.strip():
                raise refuse(owner, f"{where} holds {entry!r}, which is not text")
        return
    if not isinstance(value, str):
        raise refuse(owner, f"{where} must be text; got {value!r}")
    if name == "id" and value and not valid_plugin_id(value):
        raise refuse(
            owner,
            f"{where} is {value!r}; an id is lowercase letters and digits, joined by single "
            "hyphens or dots, at most 64 characters",
        )
    if name == "version" and value:
        try:
            parse_version(value)
        except VersionRangeError as exc:
            raise refuse(owner, f"{where}: {exc}. Write it as 1.0.0") from exc


def _reference(owner: type, where: str, entry: Any) -> PluginRef:
    text = entry if isinstance(entry, str) else getattr(entry, "ref", None)
    # A class is no installed plugin, so nothing could be required by it.
    if not isinstance(text, str) or isinstance(entry, type):
        raise refuse(
            owner,
            f"{where} holds {entry!r}; name a plugin by id or import it from "
            "clio.marketplace.default",
        )
    try:
        return PluginRef.parse(text)
    except VersionRangeError as exc:
        raise refuse(owner, f"{where}: {exc}") from exc


def declare(owner: Any, name: str) -> dict[str, Any]:
    """One fact. ``owner`` may be an instance too, whose own values come first."""

    value = getattr(owner, name, None)
    if name == "title" and not value:
        cls = owner if isinstance(owner, type) else type(owner)
        from_class = cls.__module__ != "clio.plugin"  # else it is Pack("documents", [...])
        spelled = words_of(cls.__name__) if from_class else str(owner.id).replace("-", " ")
        value = spelled if from_class else spelled.title()
    if name in _REFERENCES:
        return {name: [str(PluginRef.parse(getattr(ref, "ref", ref))) for ref in value or ()]}
    if name in _MODEL:
        return {name: value.to_dict() if value is not None else {}}
    if name in ("keywords", "platforms"):
        return {name: [str(entry) for entry in value or ()]}
    return {name: str(value or "")}
