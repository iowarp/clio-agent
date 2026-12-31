"""What reading a plugin found wrong, in the one form every surface shows.

A :class:`Finding` says what is wrong, where, and what to do about it. ``plugin check``, the
plugin card, a script's traceback and ``make_plugin`` show the same ones. Nothing about a
plugin is ignored: a part CLIO cannot use is a finding.
"""

from __future__ import annotations

import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from clio_agent.plugins.records import Diagnostic, Severity

#: The file a finding about a package's manifest names.
MANIFEST_FILE = "plugin.json"


class FindingCode(StrEnum):
    """What is wrong. The value is what the API carries."""

    #: The class has an attribute no part uses.
    plugin_attribute_unknown = "plugin_attribute_unknown"
    #: A decorated function is in no list.
    plugin_part_not_listed = "plugin_part_not_listed"
    #: A list or folder holds another kind of part, such as a hook in ``tools``.
    plugin_part_wrong_kind = "plugin_part_wrong_kind"
    #: A value cannot be read without running the file.
    plugin_not_readable = "plugin_not_readable"
    #: The file holds no ``Plugin`` class.
    plugin_class_missing = "plugin_class_missing"
    #: The file holds more than one ``Plugin`` class.
    plugin_class_several = "plugin_class_several"
    #: Another plugin has this id.
    plugin_id_taken = "plugin_id_taken"
    #: Another plugin that was installed first has a peer with this id.
    peer_id_taken = "peer_id_taken"
    #: The accepted file raised while it was imported.
    plugin_import_failed = "plugin_import_failed"
    #: A listed function was not there after the import, or is another kind of part.
    plugin_part_missing = "plugin_part_missing"
    #: The plugin uses a file that looks like a credential, which no package holds.
    plugin_names_credential = "plugin_names_credential"
    #: A path or link leaves the plugin's folder.
    plugin_path_outside = "plugin_path_outside"
    #: A package the plugin needs could not be installed.
    requirements_failed = "requirements_failed"
    #: A package's manifest differs from its class.
    manifest_out_of_date = "manifest_out_of_date"
    #: The code uses ``host.<name>`` and ``capabilities`` does not list it.
    capability_not_listed = "capability_not_listed"
    #: A flow, launcher or ``@host_call`` function shares a module with other parts, or its
    #: module imports the plugin's packages.
    part_needs_own_module = "part_needs_own_module"
    #: A script listed a part that cannot run in a script.
    part_needs_installing = "part_needs_installing"
    #: A server's configuration has a ``${NAME}`` that is no secret or setting of the plugin's.
    plugin_variable_undeclared = "plugin_variable_undeclared"
    #: A behavior may refuse, and does not say what its own failure does.
    hook_failure_unsaid = "hook_failure_unsaid"
    #: A behavior has ``fail_closed=True`` where there is nothing to stop.
    hook_failure_stops_nothing = "hook_failure_stops_nothing"
    #: ``plugin.json`` has a key this CLIO does not know.
    manifest_key_unknown = "manifest_key_unknown"
    #: ``plugin.json`` has a value that is not valid.
    manifest_invalid = "manifest_invalid"


class Finding(BaseModel):
    """One thing wrong with a plugin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: FindingCode
    #: What is wrong, in plain words.
    message: str
    #: The file, relative to the plugin's folder, with ``/``; empty for the whole plugin.
    file: str = ""
    #: The line in ``file``, from 1; 0 for the whole file.
    line: int = 0
    #: What to do about it.
    fix: str = ""

    def diagnostic(self, plugin: str = "", severity: Severity = "error") -> Diagnostic:
        """This finding as a row of a stored plugin record."""

        return Diagnostic(
            severity, self.code.value, self.message, plugin, self.file, self.line, self.fix
        )


def line_of(text: str, name: str) -> int:
    """The first line of the JSON ``text`` that has the key ``name``; 0 when none has."""

    key = f"{json.dumps(name)}"
    return next((at for at, line in enumerate(text.splitlines(), 1) if key in line), 0)


class ManifestError(ValueError):
    """``plugin.json`` violates a fatal rule; the plugin must not load."""

    def __init__(
        self,
        message: str,
        *,
        code: FindingCode = FindingCode.manifest_invalid,
        fix: str = "",
    ) -> None:
        """Keep ``message`` and ``fix`` as a finding.

        Args:
            message: What is wrong, in plain words.
            code: The kind of mistake.
            fix: What to do about it. It ends the exception's text too.
        """

        super().__init__(f"{message}. {fix}" if fix else message)
        self.finding = Finding(code=code, message=message, file=MANIFEST_FILE, fix=fix)
