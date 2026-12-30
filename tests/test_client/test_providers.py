"""Provider classes: generated from the provider catalog, one per entry, never drifting."""

from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path

import pytest

import clio
from clio_agent.client import providers
from clio_agent.providers.catalog import iter_providers

ROOT = Path(__file__).resolve().parents[2]


def _generator():
    path = ROOT / "scripts" / "generate_client_providers.py"
    spec = importlib.util.spec_from_file_location("generate_client_providers", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_generated_modules_match_the_catalog() -> None:
    generator = _generator()
    for target, expected in (
        (generator.TARGET, generator.render()),
        (generator.NAMES_TARGET, generator.render_names()),
    ):
        assert target.read_text(encoding="utf-8") == expected, (
            f"{target.relative_to(ROOT)} is out of date with the provider catalog: "
            "run `uv run python scripts/generate_client_providers.py`"
        )


def test_every_catalog_provider_has_its_class_in_clio() -> None:
    entries = list(iter_providers())
    assert set(providers.PROVIDER_CLASSES) == {entry.id for entry in entries}
    for entry in entries:
        cls = getattr(clio, entry.sdk_name)
        assert cls is providers.PROVIDER_CLASSES[entry.id]
        assert issubclass(cls, clio.Provider)
        assert cls(model="m").id == entry.id


@pytest.mark.parametrize("entry", list(iter_providers()), ids=lambda entry: entry.id)
def test_each_class_takes_only_what_its_provider_needs(entry) -> None:
    params = set(inspect.signature(providers.PROVIDER_CLASSES[entry.id]).parameters)
    assert ("api_key" in params) == bool(entry.requires_api_key)
    assert ("api_base" in params) == (entry.auth_method not in ("subscription", "oauth"))


def test_a_provider_class_is_a_provider_for_the_options() -> None:
    signed_in = clio.ClaudeCode(model="claude-sonnet-5-5")
    assert signed_in.server_env() == {
        "CLIO_LM_PROVIDER": "claude_code",
        "CLIO_LM_MODEL": "claude-sonnet-5-5",
    }
    assert clio.ClioOptions(provider=signed_in).session_model == "claude_code/claude-sonnet-5-5"
    keyed = clio.Anthropic(model="claude-sonnet-5-5", api_key="sk-test")
    assert keyed.server_env()["ANTHROPIC_API_KEY"] == "sk-test"
    assert "sk-test" not in repr(keyed)
