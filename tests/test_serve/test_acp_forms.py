"""A tool's form, as an agent served over ACP asks its client to show it.

The form is read by the protocol's own model, and its choices come back as the tool has them.
"""

from __future__ import annotations

from acp import schema
from acp.utils import serialize_params
from pydantic import TypeAdapter

from clio.serve.acp_models import as_asked, input_form
from clio_agent.client.attended import AskedInput
from clio_agent.client.names import InputKind
from clio_agent.gact.elicitation_schema import translate_form_schema

FORM = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 20, "default": "run"},
        "cores": {"type": "integer", "description": "How many", "default": 4},
        "draft": {"type": "boolean"},
        "priority": {"enum": [1, 2], "default": 2},
        "queue": {
            "oneOf": [
                {"const": "gpu", "title": "GPU nodes", "description": "Fast"},
                {"const": "cpu", "title": "CPU"},
            ]
        },
        "nodes": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}, "minItems": 1},
        "steps": {
            "type": "array",
            "items": {
                "anyOf": [{"const": "s1", "title": "First"}, {"const": "s2", "title": "Second"}]
            },
        },
    },
    "required": ["name", "nodes"],
}


def test_a_tools_form_is_one_the_protocol_knows() -> None:
    fields = translate_form_schema(FORM, {}).fields
    assert [row["name"] for row in fields] == list(FORM["properties"])
    asked = AskedInput(kind=InputKind.form, title="Start", prompt="", fields=tuple(fields))
    form = input_form(asked)
    assert form.required == ["name", "nodes"]
    sent = serialize_params(form)
    adapter = TypeAdapter(schema.ElicitationSchema)
    read = adapter.validate_python(sent)
    assert adapter.dump_python(read, by_alias=True, exclude_unset=True) == sent
    shown = read.properties
    assert isinstance(shown["cores"], schema.ElicitationIntegerPropertySchema)
    assert [row.title for row in shown["queue"].one_of] == ["GPU nodes", "CPU"]
    assert [row.title for row in shown["steps"].items.any_of] == ["First", "Second"]
    assert shown["nodes"].items.enum == ["a", "b"] and shown["nodes"].min_items == 1

    answered = {"priority": "2", "queue": "gpu", "nodes": ["a"], "name": "2"}
    assert as_asked(fields, answered)["priority"] == 2
    assert answered["name"] == "2" and answered["nodes"] == ["a"]
