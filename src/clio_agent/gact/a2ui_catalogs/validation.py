"""Catalog-aware component/value validation: JSON Schema plus the CLIO safety walk.

Two layers, both catalog-aware:

1. **Schema** (:func:`validate_components`) — the official per-component
   ``jsonschema`` validators compiled by ``clio_schemas.a2ui.validation`` from
   the SURFACE's own catalog file. This replaces the old closed
   ``A2UIComponent`` pydantic union: an unknown component name, a wrong
   type, an out-of-range bound, an unregistered ``functionCall`` target
   inside a schema-reachable slot (e.g. a ``TextField`` check) are all
   rejected here, with a message naming the component, its id, and the
   JSON Pointer to the failing property.
2. **Safety walk** (:func:`validate_value`) — CLIO's own trust policy,
   moved verbatim from ``gact/a2ui.py`` (docs/design/a2ui-compat-campaign-
   2026-09.md S2): forbidden presentation/executable keys, a literal-only
   URL scheme allowlist, string/nesting bounds, and a Mermaid directive
   scan. It runs over the WHOLE server-message payload (not just
   ``updateComponents``), including zones no per-component schema reaches
   (action ``context``, ``updateDataModel`` values) — schema validation
   alone cannot see those. Its one catalog-aware change: a ``functionCall``
   (any mapping carrying a ``call`` key) is allowed iff the name is
   declared in the resolved catalog's ``functions`` map; previously every
   function call was unconditionally rejected. One value is exempt from the
   scan and kept to size and nesting bounds instead: the ``arguments`` of a
   ``clio.mcp-app.v1`` component, which are a tool's call arguments and are
   never rendered (GG-F1).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import ValidationError

from clio_agent.gact.a2ui_catalogs.diagram_source import validate_diagram_source

if TYPE_CHECKING:
    from clio_agent.gact.a2ui_catalogs.registry import CatalogEntry


class A2UIValidationError(ValueError):
    """Raised when an A2UI message crosses the trusted catalog boundary.

    Re-declared here (rather than imported from ``gact/a2ui.py``) to avoid a
    circular import — ``gact/a2ui.py`` imports THIS module. ``gact/a2ui.py``
    re-exports this exact class as its own ``A2UIValidationError`` so callers
    outside this package never see the split.
    """


class A2UIFunctionNotInCatalogError(A2UIValidationError):
    """Raised when a ``functionCall`` names a function its catalog does not declare.

    Carries ``function_name`` and ``catalog_id`` so the HTTP door can map it
    to the typed ``a2ui_function_not_in_catalog`` reason (adversarial S2
    review) instead of the generic ``a2ui_validation_failed`` code.
    """

    def __init__(self, function_name: str, catalog_id: str) -> None:
        self.function_name = function_name
        self.catalog_id = catalog_id
        super().__init__(f"A2UI function is not in catalog {catalog_id}: {function_name}")


class A2UIEventContextInvalidError(A2UIValidationError):
    """Raised when an action's ``context`` fails its sidecar-declared ``context_schema``.

    Adversarial (S7 composability) review finding #12: the sidecar's
    ``events[<name>].context_schema`` was compiled/declared but never
    enforced server-side. Carries ``pointer`` (the JSON Pointer to the
    failing property) so the HTTP door can name it in the typed
    ``a2ui_event_context_invalid`` refusal.
    """

    def __init__(self, pointer: str, message: str) -> None:
        self.pointer = pointer
        super().__init__(f"A2UI event context is invalid at {pointer}: {message}")


class A2UIMcpAppArgumentsError(A2UIValidationError):
    """Raised when a ``clio.mcp-app.v1`` component's ``arguments`` exceed their bounds.

    GG-F1: those arguments are the opening tool's own call arguments, so the
    presentation-key scan skips them (:func:`_validate_app_arguments`); they
    keep a size and a nesting bound instead. ``reason`` is the typed refusal
    key (``a2ui_mcp_app_arguments_too_large`` or
    ``a2ui_mcp_app_arguments_too_deep``) that the producer tools and the HTTP
    door report in place of the generic ``a2ui_validation_failed``.
    """

    def __init__(self, reason: str, component_id: str, detail: str) -> None:
        self.reason = reason
        self.component_id = component_id
        super().__init__(f"{reason}: component {component_id!r} arguments {detail}")


_FORBIDDEN_KEYS = frozenset(
    {
        "css",
        "style",
        "styles",
        "html",
        "rawHtml",
        "dangerouslySetInnerHTML",
        "srcdoc",
        "script",
        "imports",
        "command",
        "commands",
        "eventHandlers",
        "onClick",
        "onChange",
    }
)
#: Property names whose string literals are URLs (checked case-insensitively).
A2UI_URL_KEYS = frozenset(
    {
        "url",
        "uri",
        "datauri",
        "meshuri",
        "materialuri",
        "rasteruri",
        "geojsonuri",
        "recordinguri",
        "sectionuri",
        "griduri",
        "iconurl",
    }
)


#: The component whose ``arguments`` are a tool call's own arguments, never rendered.
MCP_APP_COMPONENT = "clio.mcp-app.v1"
#: Encoded size bound for those arguments: the same 64 KiB a saved view call may
#: keep (``gact/mcp_app_calls.py::MAX_SAVED_ARGUMENT_BYTES``). A view with more
#: data reads it from a file or its own view id, as Geo's ``view`` does.
MAX_MCP_APP_ARGUMENT_BYTES = 64 * 1024
#: Walk depth of a component inside an ``updateComponents`` payload: the payload
#: is walked at depth 0, its ``components`` list at 1 and each component at 2.
_COMPONENT_DEPTH = 2


def _most_specific_error(errors: list[ValidationError]) -> ValidationError:
    """Return the most useful top-level error to report.

    ``jsonschema.exceptions.best_match``'s relevance heuristic does not
    prefer a deeper failing path over a shallow one -- for an ``allOf`` +
    ``unevaluatedProperties`` composition (every hand-authored/canonicalised
    component in the catalog), a nested bound violation (e.g. a map point's
    ``latitude`` out of range) produces BOTH the specific nested error and a
    shallow, confusing "unevaluated properties" error (the failed branch's
    properties never got counted as evaluated); ``best_match`` alone can pick
    the latter. Preferring the error with the longest ``absolute_path`` picks
    the specific one; ``best_match`` still breaks ties and descends into a
    single error's own ``context`` (e.g. a ``oneOf`` cross-field check),
    where a deeper path is not available at all.
    """

    if len(errors) == 1:
        from jsonschema.exceptions import best_match

        return best_match(errors)
    deepest = max(len(error.absolute_path) for error in errors)
    candidates = [error for error in errors if len(error.absolute_path) == deepest]
    if len(candidates) == 1:
        return candidates[0]
    from jsonschema.exceptions import best_match

    return best_match(candidates)


def _check_chart_specs(components: list[Any]) -> None:
    """Run the chart guard on every ``clio.chart.v1`` spec, on every door.

    ``check_chart_spec`` walks a spec iteratively and bounds its size, views and depth,
    so a spec it refuses never reaches the catalog's recursive JSON Schema rules.
    """
    from clio_schemas.a2ui.chart_spec import check_chart_spec  # noqa: PLC0415

    for component in components:
        if not isinstance(component, Mapping) or component.get("component") != "clio.chart.v1":
            continue
        spec = component.get("spec")
        violations = check_chart_spec(dict(spec)) if isinstance(spec, Mapping) else []
        if violations:
            codes = ", ".join(sorted({violation.code for violation in violations}))
            raise A2UIValidationError(
                f"A2UI component id={component.get('id')!s} spec failed the chart guard "
                f"({codes}): {'; '.join(str(violation) for violation in violations)}"
            )


def validate_components(entry: "CatalogEntry", components: Any) -> None:
    """Validate a full ``updateComponents`` list against one catalog's schemas.

    Args:
        entry: The surface's resolved catalog entry.
        components: The raw ``components`` array from the message.

    Raises:
        A2UIValidationError: If the list shape is invalid, a component names
            an unimplemented type, or a component fails its schema — the
            message names ``component=<name> id=<id> pointer=<json-pointer>``
            (from ``jsonschema.exceptions.best_match``) plus the schema
            failure text.
    """

    if not isinstance(components, list) or not components:
        raise A2UIValidationError("A2UI components must be a non-empty list")
    _check_chart_specs(components)
    for component in components:
        if not isinstance(component, Mapping):
            raise A2UIValidationError("A2UI component must be an object")
        name = str(component.get("component") or "")
        validator = entry.validators.get(name)
        if validator is None:
            raise A2UIValidationError(
                f"A2UI component is not in catalog {entry.catalog_id}: {name}"
            )
        errors = list(validator.iter_errors(component))
        if errors:
            failure = _most_specific_error(errors)
            pointer = "/" + "/".join(str(part) for part in failure.absolute_path)
            comp_id = str(component.get("id") or "")
            raise A2UIValidationError(
                f"component={name} id={comp_id} pointer={pointer}: {failure.message}"
            )
        if name == "Tabs" and isinstance(component.get("activeTab"), str):
            child_ids = [tab["child"] for tab in component["tabs"]]
            if component["activeTab"] not in child_ids:
                raise A2UIValidationError(
                    f"Tabs {component.get('id')!r}: activeTab must equal a tabs[].child id "
                    f"from {child_ids!r}, not the nested diagram id or tab title. "
                    "Bind activeTab to a data-model path when agent review must switch tabs."
                )


#: One compiled ``Draft202012Validator`` per distinct ``context_schema`` body,
#: keyed by its canonical JSON encoding — a sidecar's schema is immutable
#: package/pack data, so compiling it once per distinct body (not once per
#: call) mirrors ``registry.py::compiled_validators``'s checksum-cache doctrine.
_CONTEXT_SCHEMA_VALIDATOR_CACHE: dict[str, "Draft202012Validator"] = {}
_CONTEXT_SCHEMA_VALIDATOR_CACHE_LOCK = threading.Lock()


def _context_schema_validator(schema: Mapping[str, Any]) -> "Draft202012Validator":
    key = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    with _CONTEXT_SCHEMA_VALIDATOR_CACHE_LOCK:
        cached = _CONTEXT_SCHEMA_VALIDATOR_CACHE.get(key)
    if cached is not None:
        return cached
    from jsonschema import Draft202012Validator

    compiled = Draft202012Validator(dict(schema))
    with _CONTEXT_SCHEMA_VALIDATOR_CACHE_LOCK:
        return _CONTEXT_SCHEMA_VALIDATOR_CACHE.setdefault(key, compiled)


def validate_event_context(
    context_schema: Mapping[str, Any] | None, context: Mapping[str, Any]
) -> None:
    """Validate an action's resolved ``context`` against its declared schema.

    Adversarial (S7) review finding #12: the sidecar's
    ``events[<name>].context_schema`` (``jsonschema`` Draft 2020-12, no
    network — the SAME engine ``validate_components`` already uses) is
    enforced HERE, server-side, before the dispatcher persists or delivers
    the action — not merely declared and ignored. A no-op when the sidecar
    declares no schema for this event (the S1 field is optional; server-side
    enforcement only applies when the catalog actually asks for it).

    Raises:
        A2UIEventContextInvalidError: If ``context`` fails the schema, naming
            the failing JSON Pointer.
    """

    if not context_schema:
        return
    validator = _context_schema_validator(context_schema)
    errors = list(validator.iter_errors(dict(context)))
    if errors:
        failure = _most_specific_error(errors)
        pointer = "/" + "/".join(str(part) for part in failure.absolute_path)
        raise A2UIEventContextInvalidError(pointer, failure.message)


#: Schemes a URL-keyed A2UI literal may carry. ``artifact:``/``resource:`` are
#: CLIO references the viewer resolves through the service (A2 remote media);
#: ``plugin-asset:`` names a file a resolved plugin bundles (:mod:`..plugin_assets`);
#: ``study:`` names a live study source a view reads (Addendum B).
A2UI_URL_SCHEMES = frozenset({"https", "artifact", "resource", "plugin-asset", "study"})

#: Schemes a viewer's media field loads: gact-tui's ``A2UI_ALLOWED_URL_SCHEMES``
#: (``packages/core/src/v3/a2ui/client-metadata.ts``), which every media
#: component checks before it draws. A bare ``artifact_``/``res_`` id is also
#: accepted; ``http:``, ``data:`` and ``study:`` are not.
A2UI_MEDIA_URL_SCHEMES = frozenset({"https", "artifact", "resource", "plugin-asset"})

#: The media fields of each component, as paths inside the component (``*`` is
#: any list index): the fields the renderer checks with ``useA2uiUrlGuard``. A
#: field listed here is a URL field whatever its property name, so
#: ``clio.compare.v1``'s ``before``/``after`` are checked and exported like ``url``.
A2UI_MEDIA_URL_FIELDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "Image": (("url",),),
    "Video": (("url",),),
    "AudioPlayer": (("url",),),
    "clio.artifact.v1": (("uri",),),
    "clio.compare.v1": (("before",), ("after",)),
    "clio.steps.v1": (("steps", "*", "visual", "uri"),),
}

_MEDIA_ACCEPTED = (
    "an https: URL, an artifact:, resource: or plugin-asset: reference, or a bare artifact_/res_ id"
)


def media_url_field(component: str, field: Sequence[str | int]) -> bool:
    """Whether ``field`` (a path inside a ``component``) is one of its media fields."""

    for pattern in A2UI_MEDIA_URL_FIELDS.get(component, ()):
        if len(pattern) == len(field) and all(
            token == "*" or token == str(part) for token, part in zip(pattern, field, strict=True)
        ):
            return True
    return False


def is_url_field(component: str, field: Sequence[str | int]) -> bool:
    """Whether a literal at ``field`` inside ``component`` is a URL a viewer loads."""

    if not field:
        return False
    return str(field[-1]).lower() in A2UI_URL_KEYS or media_url_field(component, field)


def field_label(component: str, component_id: str, field: Sequence[str | int]) -> str:
    """Name a field for a refusal: its component and JSON Pointer inside it."""

    pointer = "/" + "/".join(str(part) for part in field)
    if component:
        return f"{component} {component_id!r} field {pointer}"
    return f"field {pointer}"


#: The catalog function that opens a link for the person. Its ``url`` alone may
#: also be a plain ``http:`` page on this machine (:func:`is_loopback_link`), such
#: as a local server's sign-in page; nothing fetches it until the person opens it.
OPEN_URL_FUNCTION = "openUrl"
_LOOPBACK_LINK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def is_loopback_link(value: str) -> bool:
    """``http://`` on a loopback literal with a port and no user info, nothing else."""

    if any(ord(char) <= 0x20 or char == "\\" for char in value):
        return False
    parts = urlsplit(value)
    if parts.scheme.lower() != "http" or "@" in parts.netloc:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    return port is not None and (parts.hostname or "").lower() in _LOOPBACK_LINK_HOSTS


def is_allowed_a2ui_url(value: str, *, media: bool = False) -> bool:
    """Whether ``value`` is an allowed A2UI URL: an allowed scheme or a bare CLIO id.

    ``media`` applies the narrower set a viewer's media field loads
    (:data:`A2UI_MEDIA_URL_SCHEMES`).
    """

    from clio_agent.gact.artifacts.references import is_bare_reference_id  # noqa: PLC0415

    schemes = A2UI_MEDIA_URL_SCHEMES if media else A2UI_URL_SCHEMES
    return is_bare_reference_id(value) or urlsplit(value).scheme.lower() in schemes


def _validate_url(value: str, *, where: str, link: bool = False, media: bool = False) -> None:
    if link and is_loopback_link(value):
        return
    if is_allowed_a2ui_url(value, media=media):
        return
    if media:
        accepted = _MEDIA_ACCEPTED
    else:
        accepted = (
            "an https:, artifact:, resource:, plugin-asset: or study: URL, or a bare "
            "artifact_/res_ id; an openUrl link may also be http on 127.0.0.1, [::1] "
            "or localhost"
        )
    raise A2UIValidationError(
        f"{where} is {value[:120]!r}, which does not use an allowed non-executable "
        f"scheme. It accepts {accepted}. A file inside this session's workspace may be "
        "given by its path: the surface tools export it as an artifact."
    )


def _validate_function_call(value: Mapping[str, Any], *, entry: "CatalogEntry | None") -> None:
    """A ``{"call": name, ...}`` object is allowed iff its catalog declares it."""

    name = str(value.get("call") or "")
    functions = entry.file.get("functions", {}) if entry is not None else {}
    if name not in functions:
        catalog_id = entry.catalog_id if entry is not None else "<unresolved>"
        raise A2UIFunctionNotInCatalogError(name, catalog_id)


def _walk_app_arguments(
    value: Any, *, component_id: str, depth: int, max_depth: int, max_string: int
) -> None:
    if depth > max_depth:
        raise A2UIMcpAppArgumentsError(
            "a2ui_mcp_app_arguments_too_deep",
            component_id,
            f"nest deeper than the A2UI nesting limit of {max_depth} levels",
        )
    if isinstance(value, str):
        if len(value) > max_string:
            raise A2UIMcpAppArgumentsError(
                "a2ui_mcp_app_arguments_too_large",
                component_id,
                f"hold a string of {len(value)} characters; the limit is {max_string}",
            )
        return
    children: Any = ()
    if isinstance(value, list):
        children = value
    elif isinstance(value, Mapping):
        if not all(isinstance(child_key, str) for child_key in value):
            raise A2UIValidationError("A2UI object keys must be strings")
        children = value.values()
    for child in children:
        _walk_app_arguments(
            child,
            component_id=component_id,
            depth=depth + 1,
            max_depth=max_depth,
            max_string=max_string,
        )


def _validate_app_arguments(
    arguments: Any, *, component_id: str, depth: int, max_depth: int, max_string: int
) -> None:
    """Bound a ``clio.mcp-app.v1`` component's ``arguments`` without the safety scan.

    GG-F1: the renderer never interprets these values. It passes them, as
    authored, to the opening tool through the gated call path (a ``{"path"}``
    there is the tool's own value, not a binding). So the forbidden-key,
    URL-scheme, binding and function-call rules do not apply: a tool's
    ``style`` argument (Geo's layer colours) is data for that tool. The value
    keeps the payload's nesting limit, the per-string limit and an encoded
    size limit, each a typed :class:`A2UIMcpAppArgumentsError`.
    """

    _walk_app_arguments(
        arguments,
        component_id=component_id,
        depth=depth,
        max_depth=max_depth,
        max_string=max_string,
    )
    size = len(json.dumps(arguments, separators=(",", ":"), ensure_ascii=False).encode())
    if size > MAX_MCP_APP_ARGUMENT_BYTES:
        raise A2UIMcpAppArgumentsError(
            "a2ui_mcp_app_arguments_too_large",
            component_id,
            f"are {size} bytes; the limit is {MAX_MCP_APP_ARGUMENT_BYTES}",
        )


def validate_value(
    value: Any,
    *,
    entry: "CatalogEntry | None",
    key: str = "",
    depth: int = 0,
    max_depth: int,
    max_string: int,
    link: bool = False,
    component: tuple[str, str] | None = None,
    field: tuple[str | int, ...] = (),
) -> None:
    """Walk one A2UI value, enforcing CLIO's catalog-aware safety policy.

    Every SAFETY rule (forbidden keys, function calls, URL literals,
    string/nesting bounds) applies uniformly to the whole payload, including
    an action/event ``context`` subtree -- there is no longer a structural
    Action-envelope shape this walk enforces (deleted with
    ``_validate_action``, adversarial S2 review removed the now-dead
    ``free_form`` parameter that used to gate it).

    Args:
        value: The (sub)value to walk.
        entry: The message's resolved catalog entry, if known (``None`` for
            zones validated before a catalog can be resolved, e.g. a
            ``createSurface`` whose own catalogId is still being checked).
        key: The property name ``value`` was reached under (for URL-key and
            binding-path checks).
        depth: Current recursion depth.
        max_depth: Nesting bound (caller resolves config once).
        max_string: Per-string character bound (caller resolves config once).
        link: ``value`` is an ``openUrl`` call's ``args`` or their ``url``, which
            may also be a loopback ``http:`` page.
        component: ``(name, id)`` of the component ``value`` sits in, if any.
        field: Path of ``value`` inside that component (or inside the walked
            payload), named in a refusal and matched against
            :data:`A2UI_MEDIA_URL_FIELDS`.

    Raises:
        A2UIValidationError: On any safety-policy violation.
    """

    if depth > max_depth:
        raise A2UIValidationError("A2UI value exceeds the nesting limit")
    if isinstance(value, str):
        if len(value) > max_string:
            raise A2UIValidationError("A2UI string exceeds the size limit")
        name, component_id = component or ("", "")
        media = media_url_field(name, field)
        if media or key.lower() in A2UI_URL_KEYS:
            _validate_url(
                value,
                where=field_label(name, component_id, field),
                link=link and key == "url" and not media,
                media=media,
            )
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            validate_value(
                item,
                entry=entry,
                key=key,
                depth=depth + 1,
                max_depth=max_depth,
                max_string=max_string,
                component=component,
                field=(*field, index),
            )
        return
    if not isinstance(value, Mapping):
        return
    if set(value) == {"path"}:
        # The official spec defines RELATIVE binding paths (no leading "/")
        # in collection/template scope -- e.g. a List template's "name"
        # resolves against the current item, not the surface root. Only
        # updateDataModel.path (gact/a2ui.py, a different rule) must be an
        # absolute JSON Pointer; a binding just needs a non-empty string.
        binding_path = value.get("path")
        if not isinstance(binding_path, str) or not binding_path:
            raise A2UIValidationError("A2UI data bindings must be a non-empty string path")
    if "call" in value and isinstance(value.get("call"), str):
        _validate_function_call(value, entry=entry)
    # GG-F1: only a component of an updateComponents message, never a lookalike
    # object in a data-model value or an action context.
    app_component = (
        depth == _COMPONENT_DEPTH
        and key == "components"
        and value.get("component") == MCP_APP_COMPONENT
    )
    open_url = value.get("call") == OPEN_URL_FUNCTION
    # A component of an updateComponents message starts its own field path.
    if depth == _COMPONENT_DEPTH and key == "components" and "component" in value:
        component = (str(value.get("component") or ""), str(value.get("id") or ""))
        field = ()
    for child_key, child_value in value.items():
        if not isinstance(child_key, str):
            raise A2UIValidationError("A2UI object keys must be strings")
        if app_component and child_key == "arguments":
            _validate_app_arguments(
                child_value,
                component_id=str(value.get("id") or ""),
                depth=depth + 1,
                max_depth=max_depth,
                max_string=max_string,
            )
            continue
        if child_key in _FORBIDDEN_KEYS:
            raise A2UIValidationError(f"A2UI property is prohibited: {child_key}")
        # The scheme allowlist (_validate_url, below) applies to LITERAL URL
        # strings only. A property like Image.url is a DynamicString, so a
        # bound value ({"path": "/productImage"}) or a declared functionCall
        # is legal here -- the renderer's kernel media/artifact components
        # enforce the same allowlist on the resolved value at render time and
        # report VALIDATION_FAILED (owner decision 11, S6 deliverable).
        validate_value(
            child_value,
            entry=entry,
            key=child_key,
            depth=depth + 1,
            max_depth=max_depth,
            max_string=max_string,
            link=(open_url and child_key == "args") or (link and child_key == "url"),
            component=component,
            field=(*field, child_key),
        )
    if str(value.get("component") or "") == "clio.mermaid.v1":
        source = value.get("source")
        if isinstance(source, str):
            try:
                validate_diagram_source(source)
            except ValueError as error:
                raise A2UIValidationError(
                    f"A2UI Mermaid source contains an executable or HTML directive or invalid folder target: {error}"
                ) from error


__all__ = [
    "A2UI_MEDIA_URL_FIELDS",
    "A2UI_MEDIA_URL_SCHEMES",
    "A2UI_URL_KEYS",
    "A2UI_URL_SCHEMES",
    "A2UIFunctionNotInCatalogError",
    "A2UIMcpAppArgumentsError",
    "A2UIValidationError",
    "MAX_MCP_APP_ARGUMENT_BYTES",
    "MCP_APP_COMPONENT",
    "OPEN_URL_FUNCTION",
    "field_label",
    "is_allowed_a2ui_url",
    "is_loopback_link",
    "is_url_field",
    "media_url_field",
    "validate_components",
    "validate_value",
]
