"""Which viewer the person picked for a type of file.

Kept for the person in the user ``config.yaml``, so desktop, browser and phone agree::

    gact:
      views:
        viewer_for:
          .cif: crystals/crystal
          .csv: text

It is read as one mapping, because its keys have dots, and from the user's file alone: a
project does not decide what opens a person's files.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

import yaml

from clio_agent import conf
from clio_agent.user_config_document import (
    USER_CONFIG_LOCK,
    read_document,
    user_config_path,
    write_document,
)

__all__ = ["CHOICES_KEY", "ChoiceNotSaved", "set_viewer_choice", "viewer_choices"]

logger = logging.getLogger(__name__)

#: Where the choices are in the user's config.
CHOICES_KEY = "gact.views.viewer_for"


class ChoiceNotSaved(RuntimeError):
    """The user's config cannot be read or written, so the choice was not kept."""


def viewer_choices() -> dict[str, str]:
    """:func:`~clio_agent.gact.views.selection.file_type_key` to the viewer picked for it."""

    value = conf.store().user_value(CHOICES_KEY)
    if value is conf.UNSET or value is None:
        return {}
    if not isinstance(value, Mapping):
        logger.warning("viewer choices ignored key=%s reason=not_a_mapping", CHOICES_KEY)
        return {}
    choices = {
        key: viewer
        for key, viewer in value.items()
        if isinstance(key, str) and isinstance(viewer, str)
    }
    if len(choices) != len(value):
        logger.warning("viewer choices left out key=%s reason=not_text", CHOICES_KEY)
    return choices


def set_viewer_choice(file_type: str, viewer: str | None) -> None:
    """Keep the person's pick for a type of file; ``None`` goes back to CLIO's own.

    Raises:
        ChoiceNotSaved: The user's config cannot be read or written.
    """

    path = user_config_path()
    with USER_CONFIG_LOCK:
        try:
            document = read_document(path)
            section = document
            for name in CHOICES_KEY.split("."):
                held = section.get(name)
                if held is not None and not isinstance(held, Mapping):
                    raise ValueError(f"{path}: {name} must be a mapping")
                section[name] = dict(held or {})
                section = section[name]
            if viewer is None:
                section.pop(file_type, None)
            else:
                section[file_type] = viewer
            write_document(path, document)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ChoiceNotSaved(f"Your choice could not be saved: {exc}") from exc
        conf.reload()
