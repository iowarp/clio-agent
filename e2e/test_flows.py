"""The flows CLIO ships run whole: a workflow's steps, a council's vote, a research report.

A flow is a plain class, and what it is written with holds no engine. The two flows that ask
the model something themselves (a council's synthesis, the research flow's planner, writer
and reviewer) do it here as they do for a person: in the server, on the run's model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import Clio

from clio import Status, Step, Workflow
from clio.marketplace.default import StandardAgent

pytestmark = pytest.mark.e2e

MARKETPLACE = Path(__file__).resolve().parents[1] / "external" / "clio-agent-marketplace"


def _fields(**fields: Any) -> dict[str, str]:
    """A reply with the fields a step of a flow asks for."""

    texts = {k: v if isinstance(v, str) else json.dumps(v) for k, v in fields.items()}
    body = "\n\n".join(f"[[ ## {name} ## ]]\n{text}" for name, text in texts.items())
    return {"text": f"{body}\n\n[[ ## completed ## ]]"}


def test_a_workflow_runs_its_steps_in_order(clio: Clio) -> None:
    clio.model.play(
        [
            # What a step hands on, besides its text.
            {
                "when": {"system": "Typed semantic workflow state"},
                "reply": _fields(reasoning="Nothing to add.", workflow_state={}),
            },
            {
                "when": {"system": "Write one line from: Two meshes, 4 and 8."},
                "reply": {"text": "The study used two meshes."},
            },
            {
                "when": {"system": "Survey the mesh notes for the report"},
                "reply": {"text": "Two meshes, 4 and 8."},
            },
        ]
    )
    steps = Workflow(
        steps=[
            Step("survey", "self", input="Survey the mesh notes for $task"),
            Step("write", "self", input="Write one line from: $survey", after=["survey"]),
        ]
    )
    with clio.client() as client:
        result = client.run_workflow(steps, "the report")

    assert result.status is Status.completed, clio.explain()
    assert "The study used two meshes." in result.text, clio.explain()


def test_a_council_answers_with_its_own_synthesis(clio: Clio) -> None:
    class Panel(StandardAgent):
        """Asks several views."""

        plugins = ["orchestration"]

    clio.model.play(
        [
            {
                "when": {"system": "[[ ## verdict ## ]]"},
                "reply": _fields(
                    reasoning="Both say eight.", verdict="Agreed", answer="Use eight nodes."
                ),
            },
            {"when": {"system": "How many nodes?"}, "reply": {"text": "Eight."}},
        ]
    )
    with clio.client() as client:
        result = client.run_flow(
            "council",
            "How many nodes?",
            options={"members": ["self", "self"]},
            agent=Panel,
        )

    assert result.status is Status.completed, clio.explain()
    assert "Use eight nodes." in result.text, clio.explain()
    asked = [row for row in clio.model.requests() if row["user"].startswith("[[ ## question ## ]]")]
    assert asked and asked[-1]["user"].count("Eight.") == 2, "the synthesis reads both views"


def test_the_research_flow_plans_writes_and_reviews_its_report(clio: Clio) -> None:
    installed = clio.post("/v1/plugins/marketplaces", {"source": str(MARKETPLACE)}, timeout=300)
    clio.post(f"/v1/plugins/marketplaces/{installed['marketplace']}/trust", timeout=300)

    class Researcher(StandardAgent):
        """Researches."""

        plugins = ["deep-research"]

    # The one direction needs a number only the person has, so nobody searches the web.
    direction = {
        "question": "What budget does the group have?",
        "name": "The budget",
        "closure_kind": "external_input",
    }
    block = {"text": "# Buying a cluster\n\nPlan for eight nodes.", "kind": "proposal"}
    clio.model.play(
        [
            {
                "when": {"system": "[[ ## directions ## ]]"},
                "reply": _fields(reasoning="One question.", directions=[direction]),
            },
            {"when": {"system": "[[ ## blocks ## ]]\n{blocks}"}, "reply": _fields(blocks=[block])},
            {"when": {"system": "[[ ## issues ## ]]"}, "reply": _fields(issues=[])},
        ]
    )
    with clio.client() as client:
        result = client.run_flow(
            "deep-research",
            "What cluster should we buy?",
            agent=Researcher,
        )

    assert result.status is Status.completed, clio.explain()
    assert "Plan for eight nodes." in result.text, clio.explain()
    assert "What budget does the group have?" in result.text, "the open question is reported"
    (report,) = (clio.workspace / "deep-research").glob("*.md")
    assert "Plan for eight nodes." in report.read_text(encoding="utf-8")
