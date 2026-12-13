"""Saved local and self-hosted servers: the store and ``/v1/providers/servers``.

The store writes the user ``config.yaml`` (redirected to a tmp file here);
the routes are driven through ``build_app`` with the live handshake replaced,
so each test states exactly what the server at an address answered.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact import local_server_store as store
from clio_agent.gact.app import build_app
from clio_agent.gact.lazy_routes import ensure_group_mounted
from clio_agent.gact.routes import local_servers


@pytest.fixture()
def config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config" / "config.yaml"
    monkeypatch.setattr(store, "user_config_path", lambda: path)
    return path


@pytest.fixture()
def probes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Replace the live handshake: ``:9999`` answers with two models, anything else is down."""
    calls: list[tuple[str, str]] = []

    async def fake_check(preset: Any, address: str, server_id: str = "") -> dict[str, Any]:
        calls.append((preset.id, address))
        up = ":9999" in address
        return {
            "reachable": up,
            "connectivity": "ok" if up else "unreachable",
            "models": ["qwen3-8b", "gemma-3"] if up else [],
            "error": "" if up else "connection refused",
            "checked_at": "2026-09-26T00:00:00+00:00",
        }

    monkeypatch.setattr(local_servers, "check_address", fake_check)
    return calls


@pytest.fixture()
def client(tmp_path: Path, config_file: Path, probes: list[tuple[str, str]]) -> TestClient:
    return TestClient(build_app(sessions_path=tmp_path / "s.json"))


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #


def test_address_normalization() -> None:
    assert store.normalize_server_address("127.0.0.1:1235") == "http://127.0.0.1:1235/v1"
    assert store.normalize_server_address("https://gpu-7:8000/v1/") == "https://gpu-7:8000/v1"
    with pytest.raises(store.LocalServerStoreError):
        store.normalize_server_address("")
    with pytest.raises(store.LocalServerStoreError):
        store.normalize_server_address("ftp://host/x")


def test_ollama_saved_address_preserves_native_api_root(config_file: Path) -> None:
    """Ollama's /api endpoints are relative to the host, not OpenAI's /v1."""
    entry = store.add_server(address="gpu-7:11434", preset_id="ollama")
    assert entry.address == "http://gpu-7:11434"
    changed = store.update_server("ollama", address="http://gpu-8:11434/")
    assert changed.address == "http://gpu-8:11434"
    assert store.saved_address_for_preset("ollama") == changed.address


def test_ollama_saved_address_keeps_an_explicit_proxy_path(config_file: Path) -> None:
    """An explicit proxy prefix stays intact through an address edit."""
    entry = store.add_server(address="https://gpu-7/ollama/", preset_id="ollama")
    assert entry.address == "https://gpu-7/ollama"
    changed = store.update_server("ollama", address="https://gpu-8/ollama/")
    assert changed.address == "https://gpu-8/ollama"


def test_store_keeps_every_other_key_in_the_user_config(config_file: Path) -> None:
    config_file.parent.mkdir(parents=True)
    config_file.write_text(
        yaml.safe_dump({"debug": {"level": "high"}, "providers": {"other": 1}}), encoding="utf-8"
    )

    store.add_server(address="127.0.0.1:1235", preset_id="lm_studio", label="LM Studio")

    document = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert document["debug"] == {"level": "high"}
    assert document["providers"]["other"] == 1
    assert document["providers"]["servers"] == [
        {
            "id": "lm_studio",
            "preset_id": "lm_studio",
            "label": "LM Studio",
            "address": "http://127.0.0.1:1235/v1",
        }
    ]


def test_a_catalog_runtime_has_one_entry_and_custom_servers_get_unique_ids(
    config_file: Path,
) -> None:
    store.add_server(address="127.0.0.1:1235", preset_id="lm_studio")
    store.add_server(address="127.0.0.1:1236", preset_id="lm_studio")
    first = store.add_server(address="gpu-7:8000", label="GPU node")
    second = store.add_server(address="gpu-8:8000", label="GPU node")

    assert [e.id for e in store.list_servers()] == ["lm_studio", first.id, second.id]
    assert store.saved_address_for_preset("lm_studio") == "http://127.0.0.1:1236/v1"
    assert first.id == "server-gpu-node" and second.id == "server-gpu-node-2"
    assert first.preset_id == store.CUSTOM_SERVER_PRESET_ID
    # A custom server never overrides its preset's own address.
    assert store.saved_address_for_preset(store.CUSTOM_SERVER_PRESET_ID) is None


def test_a_turn_config_uses_the_saved_runtime_address_not_the_preset_default(
    config_file: Path,
) -> None:
    """F011: a ModelRef names only the provider; the turn must reach the saved server."""
    from clio_agent.config import LMProviderConfig  # noqa: PLC0415

    assert LMProviderConfig(provider_id="vllm", model="m").api_base == "http://127.0.0.1:8000/v1"
    store.add_server(address="127.0.0.1:37153", preset_id="vllm")

    assert LMProviderConfig(provider_id="vllm", model="m").api_base == "http://127.0.0.1:37153/v1"
    explicit = LMProviderConfig(provider_id="vllm", model="m", api_base="http://h:1/v1")
    assert explicit.api_base == "http://h:1/v1"


def test_update_and_remove(config_file: Path) -> None:
    entry = store.add_server(address="gpu-7:8000", label="GPU node")
    updated = store.update_server(entry.id, address="gpu-7:9000", label="Big node")
    assert (updated.address, updated.label) == ("http://gpu-7:9000/v1", "Big node")
    store.remove_server(entry.id)
    assert store.list_servers() == []
    with pytest.raises(KeyError):
        store.remove_server(entry.id)
    with pytest.raises(KeyError):
        store.update_server("nope", address="x:1")


def test_a_malformed_section_is_a_typed_error_and_discovery_ignores_it(config_file: Path) -> None:
    config_file.parent.mkdir(parents=True)
    config_file.write_text("providers:\n  servers: 7\n", encoding="utf-8")
    with pytest.raises(store.LocalServerStoreError):
        store.list_servers()
    assert store.saved_address_for_preset("lm_studio") is None


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


def test_add_a_catalog_runtime_address_checks_it_and_it_becomes_the_probed_address(
    client: TestClient, probes: list[tuple[str, str]]
) -> None:
    body = client.post(
        "/v1/providers/servers", json={"preset_id": "lm_studio", "address": "127.0.0.1:9999"}
    ).json()

    assert body["id"] == "lm_studio" and body["custom"] is False
    assert body["label"] == "LM Studio"
    assert body["check"]["reachable"] is True
    assert body["check"]["models"] == ["qwen3-8b", "gemma-3"]
    assert probes == [("lm_studio", "http://127.0.0.1:9999/v1")]
    # The saved address is what the provider list and discovery now use.
    presets = {p["id"]: p for p in client.get("/v1/providers/lm").json()["presets"]}
    assert presets["lm_studio"]["api_base"] == "http://127.0.0.1:9999/v1"
    from clio_agent.gact.provider_catalog_snapshot import _resolve_presets

    assert isinstance(client.app, FastAPI)
    assert _resolve_presets(client.app)["lm_studio"].api_base == "http://127.0.0.1:9999/v1"


def test_ollama_endpoint_edit_checks_native_root(
    client: TestClient, probes: list[tuple[str, str]]
) -> None:
    """The save route checks and publishes Ollama's native root immediately."""
    response = client.post(
        "/v1/providers/servers",
        json={"address": "gpu-7:11434", "preset_id": "ollama"},
    )
    assert response.status_code == 200
    assert response.json()["address"] == "http://gpu-7:11434"
    assert probes == [("ollama", "http://gpu-7:11434")]
    presets = {p["id"]: p for p in client.get("/v1/providers/lm").json()["presets"]}
    assert presets["ollama"]["api_base"] == "http://gpu-7:11434"


def test_add_a_custom_server_list_check_and_remove(client: TestClient) -> None:
    added = client.post(
        "/v1/providers/servers", json={"address": "gpu-7:8000", "label": "GPU node"}
    ).json()
    assert added["custom"] is True and added["preset_id"] == "vllm"
    assert added["check"] == {
        "reachable": False,
        "connectivity": "unreachable",
        "models": [],
        "error": "connection refused",
        "checked_at": "2026-09-26T00:00:00+00:00",
    }

    listed = client.get("/v1/providers/servers").json()["servers"]
    assert [s["id"] for s in listed] == [added["id"]]
    assert listed[0]["check"]["reachable"] is False

    moved = client.patch(
        f"/v1/providers/servers/{added['id']}", json={"address": "gpu-7:9999"}
    ).json()
    assert moved["address"] == "http://gpu-7:9999/v1" and moved["check"]["reachable"] is True

    assert client.post(f"/v1/providers/servers/{added['id']}/check").json()["check"]["reachable"]
    assert client.delete(f"/v1/providers/servers/{added['id']}").json() == {"removed": added["id"]}
    assert client.get("/v1/providers/servers").json() == {"servers": []}


def test_a_managed_deployment_bound_again_moves_its_entry_not_a_duplicate(
    config_file: Path,
) -> None:
    """Live bug: vllm@spotter redeployed on a new port and bound again became ``-2``."""
    ref = "managed-server:polaris:vllm@spotter"
    first = store.add_server(address="127.0.0.1:41001", label="vLLM (spotter)", credential_ref=ref)
    other = store.add_server(address="127.0.0.1:41005", label="vLLM (spotter)")  # not managed
    store.update_server(first.id, label="Spotter")  # the person renamed it

    again = store.add_server(address="127.0.0.1:41002", label="vLLM (spotter)", credential_ref=ref)

    assert again.id == first.id == "server-vllm-spotter"
    assert again.address == "http://127.0.0.1:41002/v1" and again.label == "Spotter"
    assert again.credential_ref == ref
    entries = store.list_servers()
    assert [e.id for e in entries] == [first.id, other.id]
    assert other.id == "server-vllm-spotter-2"  # an unmanaged one with that label still adds
    # Another deployment's key never moves this entry.
    third = store.add_server(
        address="127.0.0.1:41009", label="vLLM (spotter)", credential_ref=ref + "x"
    )
    assert third.id == "server-vllm-spotter-3"


def test_binding_a_redeployed_named_instance_updates_its_saved_server(client: TestClient) -> None:
    from clio_agent.gact.infrastructure.models import ServiceRecord  # noqa: PLC0415

    ensure_group_mounted(client.app, "session_extras")  # the infrastructure runtime's group
    infrastructure = client.app.state.infrastructure_store  # type: ignore[attr-defined]

    def deployed(port: int) -> None:
        infrastructure.put_service(
            ServiceRecord(
                id="polaris:vllm@spotter",
                service_id="vllm@spotter",
                target_id="polaris",
                variant_id="native-cuda",
                configuration={"model": "/data/models/q", "port": str(port)},
                state="running",
                connection_url=f"http://127.0.0.1:{port}",
            )
        )

    deployed(41001)
    bound = client.post(
        "/v1/providers/servers", json={"preset_id": "vllm", "address": "http://127.0.0.1:41001/v1"}
    ).json()
    deployed(41002)  # redeployed: a fresh free port
    rebound = client.post(
        "/v1/providers/servers", json={"preset_id": "vllm", "address": "http://127.0.0.1:41002/v1"}
    ).json()

    assert bound["id"] == rebound["id"] == "server-vllm-spotter"
    assert rebound["credential_ref"] == "managed-server:polaris:vllm@spotter"
    assert rebound["address"] == "http://127.0.0.1:41002/v1"
    listed = client.get("/v1/providers/servers").json()["servers"]
    assert [entry["id"] for entry in listed] == ["server-vllm-spotter"]


def test_a_llama_cpp_instance_is_saved_as_its_own_server_with_its_key(client: TestClient) -> None:
    from clio_agent.gact.infrastructure.models import ServiceRecord  # noqa: PLC0415

    ensure_group_mounted(client.app, "session_extras")  # the infrastructure runtime's group
    client.app.state.infrastructure_store.put_service(  # type: ignore[attr-defined]
        ServiceRecord(
            id="polaris:llama_cpp@coder",
            service_id="llama_cpp@coder",
            target_id="polaris",
            variant_id="native-linux-cuda",
            configuration={"model_path": "/data/q.gguf", "port": "41003"},
            state="running",
            connection_url="http://127.0.0.1:41003",
        )
    )
    saved = client.post(
        "/v1/providers/servers",
        json={"preset_id": "llama_cpp", "address": "http://127.0.0.1:41003/v1"},
    ).json()

    assert saved["label"] == "llama.cpp server (coder)" and saved["custom"] is True
    assert saved["credential_ref"] == "managed-server:polaris:llama_cpp@coder"
    assert store.get_server("llama_cpp") is None  # the engine's own entry is untouched


def test_list_with_check_probes_every_saved_address(
    client: TestClient, probes: list[tuple[str, str]]
) -> None:
    client.post("/v1/providers/servers", json={"preset_id": "ollama", "address": "10.0.0.5:11434"})
    client.post("/v1/providers/servers", json={"address": "gpu-7:9999"})
    probes.clear()

    servers = client.get("/v1/providers/servers", params={"check": "true"}).json()["servers"]

    assert sorted(probes) == [
        ("ollama", "http://10.0.0.5:11434"),
        ("vllm", "http://gpu-7:9999/v1"),
    ]
    assert [s["check"]["reachable"] for s in servers] == [False, True]


def test_errors_are_typed(client: TestClient) -> None:
    unknown = client.post("/v1/providers/servers", json={"preset_id": "nope", "address": "x:1"})
    assert unknown.status_code == 404
    invalid = client.post("/v1/providers/servers", json={"address": "ftp://x/y"})
    assert invalid.status_code == 422
    assert "invalid_server" in invalid.text
    assert client.patch("/v1/providers/servers/missing", json={"address": "x:1"}).status_code == 404
    assert client.delete("/v1/providers/servers/missing").status_code == 404
    assert client.post("/v1/providers/servers/missing/check").status_code == 404


def test_removing_a_runtime_address_puts_the_preset_back_at_its_own(client: TestClient) -> None:
    client.post(
        "/v1/providers/servers", json={"preset_id": "lm_studio", "address": "127.0.0.1:9999"}
    )
    client.delete("/v1/providers/servers/lm_studio")
    presets = {p["id"]: p for p in client.get("/v1/providers/lm").json()["presets"]}
    assert presets["lm_studio"]["api_base"] == "http://127.0.0.1:1234/v1"


def test_a_keyless_server_is_probed_with_the_placeholder_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A keyless OpenAI-compatible preset (vLLM, a custom server) must actually be
    asked: the handshake skips a probe that carries no key at all."""
    from clio_agent.gact.provider_catalog import KEYLESS_PROBE_API_KEY, probe_api_key
    from clio_agent.providers import model_discovery
    from clio_agent.providers.catalog import as_lm_presets

    presets = {p.id: p for p in as_lm_presets()}
    monkeypatch.setattr(model_discovery, "resolve_cloud_api_key", lambda _id: "")
    assert probe_api_key(presets["vllm"]) == KEYLESS_PROBE_API_KEY
    # A provider that needs a key is never sent a made-up one.
    assert probe_api_key(presets["openrouter"]) == ""
    monkeypatch.setattr(model_discovery, "resolve_cloud_api_key", lambda _id: "sk-stored")
    assert probe_api_key(presets["vllm"]) == "sk-stored"


async def test_a_custom_server_is_probed_with_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved vllm@<name> carries its deployment's key; the preset's key would be refused."""
    from types import SimpleNamespace

    from clio_agent.providers import handshake, model_discovery

    sent: list[str] = []

    async def fake_handshake(context: Any, force: bool = False) -> Any:
        sent.append(context.api_key)
        return SimpleNamespace(
            connectivity=SimpleNamespace(value="ok"), models=[], error="", generated_at=""
        )

    keys = {"vllm": "main-key", "server-vllm-spotter": "spotter-key"}
    monkeypatch.setattr(handshake, "run_handshake", fake_handshake)
    monkeypatch.setattr(model_discovery, "resolve_cloud_api_key", lambda pid: keys.get(pid, ""))
    preset = SimpleNamespace(
        id="vllm", provider="openai", auth_method="api_key", requires_api_key=False
    )
    await local_servers.check_address(preset, "http://127.0.0.1:35507/v1", "server-vllm-spotter")
    await local_servers.check_address(preset, "http://127.0.0.1:8000/v1", "vllm")
    assert sent == ["spotter-key", "main-key"]


def test_the_bound_runtime_follows_its_saved_address(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saving where the bound runtime serves rebinds it; a binding pinned elsewhere stays."""
    app = client.app
    assert isinstance(app, FastAPI)
    binds: list[Any] = []

    async def bind(req: Any) -> Any:
        binds.append(req)
        app.state.lm_config = {**app.state.lm_config, "api_base": req.api_base}
        return type("Info", (), {"state": "ready"})()

    route = next(
        r for r in app.routes if getattr(r, "path", "") == "/v1/providers/lm" and "PUT" in r.methods
    )
    monkeypatch.setattr(route, "endpoint", bind)
    app.state.lm_config = {
        "provider_id": "vllm",
        "provider": "openai",
        "api_base": "http://127.0.0.1:8000/v1",
        "model": "qwen3-8b",
        "temperature": None,
        "max_tokens": 0,
        "parallel": 2,
    }

    saved = client.post(
        "/v1/providers/servers", json={"preset_id": "vllm", "address": "127.0.0.1:9999"}
    )
    assert saved.json()["binding"] == {
        "followed": True,
        "provider_id": "vllm",
        "api_base": "http://127.0.0.1:9999/v1",
        "state": "ready",
    }
    assert (binds[-1].model, binds[-1].parallel, binds[-1].temperature) == ("qwen3-8b", 2, None)

    removed = client.delete("/v1/providers/servers/vllm").json()
    assert removed["binding"]["api_base"] == "http://127.0.0.1:8000/v1"

    app.state.lm_config["api_base"] = "http://127.0.0.1:8001/v1"
    pinned = client.post(
        "/v1/providers/servers", json={"preset_id": "vllm", "address": "127.0.0.1:9999"}
    )
    assert "binding" not in pinned.json() and len(binds) == 2


def test_a_saved_custom_server_lists_its_models_by_its_own_id(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conversation pinned to a saved server asks for its models by the server's id.

    ``GET /v1/providers/server-<slug>/models`` answered 404 because only the catalog
    presets were looked up, so the composer of such a conversation logged errors. It is
    now discovered at the server's own address under its own id.
    """
    from types import SimpleNamespace

    from clio_agent.providers import handshake

    asked: list[tuple[str, str, str]] = []

    async def fake_handshake(context: Any, force: bool = False) -> Any:
        asked.append((context.provider_id, context.provider_kind, context.api_base))
        return SimpleNamespace(
            models_wire=lambda: {"models": [{"id": "rainfall-model"}], "source": "live_handshake"}
        )

    monkeypatch.setattr(handshake, "run_handshake", fake_handshake)
    added = client.post(
        "/v1/providers/servers", json={"address": "gpu-7:9999", "label": "Lab model server"}
    ).json()
    assert added["id"] == "server-lab-model-server"

    response = client.get("/v1/providers/server-lab-model-server/models")

    assert response.status_code == 200
    assert response.json()["models"] == [{"id": "rainfall-model"}]
    assert asked == [("server-lab-model-server", "openai", "http://gpu-7:9999/v1")]
    # An id that is neither a preset nor a saved server still names no provider.
    assert client.get("/v1/providers/server-unknown/models").status_code == 404
