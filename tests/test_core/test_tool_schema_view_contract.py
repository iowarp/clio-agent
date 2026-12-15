"""A tool schema with a top-level combinator reaches a provider as one object schema.

The model sees the merged view; the bound tool keeps the server's own schema, and the
model's arguments reach the server untouched.
"""

from __future__ import annotations

import copy
from typing import Any

from clio_agent.gact.agents.clio_react import _function_tool
from clio_agent.lm.tool_schema_view import merge_top_level_combinator, provider_view
from clio_agent.tools.mcp_dspy_tools import _make_dspy_tool

ONE_OF: dict[str, Any] = {
    "type": "object",
    "description": "Drive the widget.",
    "$defs": {"point": {"type": "object", "properties": {"x": {"type": "number"}}}},
    "oneOf": [
        {
            "type": "object",
            "properties": {
                "action": {"const": "move", "type": "string"},
                "to": {"$ref": "#/$defs/point"},
                "speed": {"type": "number"},
            },
            "required": ["action", "to"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "action": {"enum": ["look"], "type": "string"},
                "speed": {"type": "integer"},
                "zoom": {"type": "boolean"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"action": {"const": "move"}, "speed": {"type": "number"}},
            "required": ["action", "speed"],
            "additionalProperties": False,
        },
    ],
}


def test_one_of_becomes_one_object() -> None:
    merged = merge_top_level_combinator(ONE_OF)
    assert merged["type"] == "object" and "oneOf" not in merged
    assert merged["properties"]["action"] == {"type": "string", "enum": ["move", "look"]}
    assert merged["properties"]["speed"] == {"anyOf": [{"type": "number"}, {"type": "integer"}]}
    assert merged["properties"]["zoom"] == {"type": "boolean"}
    assert merged["required"] == ["action"]
    assert merged["additionalProperties"] is False
    assert merged["$defs"] == ONE_OF["$defs"]
    assert merged["description"].startswith("Drive the widget.\n")
    assert "depend on `action`" in merged["description"]
    assert '- action="look": requires nothing more' in merged["description"]
    assert '- action="move": requires to' in merged["description"]


def test_plain_object_is_returned_as_is() -> None:
    plain = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    assert merge_top_level_combinator(plain) is plain
    assert provider_view(plain, tool_name="t", provider_id="anthropic") is plain


def test_any_of_and_all_of() -> None:
    any_of = {
        "anyOf": [
            {"properties": {"a": {"type": "string"}}, "required": ["a"]},
            {"properties": {"b": {"type": "string"}}},
        ]
    }
    merged = merge_top_level_combinator(any_of)
    assert set(merged["properties"]) == {"a", "b"} and "required" not in merged
    all_of = {
        "properties": {"top": {"type": "string"}},
        "required": ["top"],
        "allOf": [
            {"properties": {"a": {"type": "string"}}, "required": ["a"]},
            {"properties": {"b": {"type": "string"}}, "required": ["b"]},
        ],
    }
    merged = merge_top_level_combinator(all_of)
    assert merged["required"] == ["top", "a", "b"]
    assert set(merged["properties"]) == {"top", "a", "b"}


def test_ref_branches_resolve_and_nested_combinators_stay() -> None:
    schema = {
        "$defs": {
            "a": {
                "type": "object",
                "properties": {"k": {"oneOf": [{"type": "string"}, {"type": "null"}]}},
                "required": ["k"],
            },
            "b": {
                "type": "object",
                "properties": {
                    "k": {"oneOf": [{"type": "string"}, {"type": "null"}]},
                    "n": {"type": "integer"},
                },
                "required": ["k", "n"],
            },
        },
        "oneOf": [{"$ref": "#/$defs/a"}, {"$ref": "#/$defs/b"}],
    }
    merged = merge_top_level_combinator(schema)
    assert merged["properties"]["k"] == {"oneOf": [{"type": "string"}, {"type": "null"}]}
    assert merged["required"] == ["k"]
    assert set(merged["properties"]) == {"k", "n"}
    broken = {"oneOf": [{"$ref": "#/$defs/missing"}]}
    assert merge_top_level_combinator(broken) is broken


def test_refusing_provider_sees_the_merge_and_the_server_gets_the_original() -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    def call(name: str, arguments: Any) -> str:
        sent.append((name, dict(arguments)))
        return "ok"

    original = copy.deepcopy(ONE_OF)
    tool = _make_dspy_tool("widget_drive", {"name": "widget_drive", "inputSchema": ONE_OF}, call)

    shown = _function_tool(tool, "anthropic").parameters
    assert "oneOf" not in shown and shown["properties"]["action"]["enum"] == ["move", "look"]

    bound = tool.format_as_litellm_function_call()["function"]["parameters"]
    assert bound["oneOf"] == original["oneOf"]

    arguments = {"action": "look", "speed": 3, "zoom": True}
    tool(**arguments)
    assert sent == [("widget_drive", arguments)]
