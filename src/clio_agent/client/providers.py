"""One class per CLIO model provider, generated from the provider catalog.

Do not edit: ``scripts/generate_client_providers.py`` writes this file from
``clio_agent/providers/catalog.py`` (each entry's ``sdk_name``), and
``tests/test_client/test_providers.py`` fails when they disagree.

Example:
    >>> from clio import ClaudeCode, ClioClient, ClioOptions
    >>> options = ClioOptions(provider=ClaudeCode(model="claude-sonnet-5-5"))
"""

from __future__ import annotations

from clio_agent.client.provider import Provider
from clio_agent.client.secret import Secret


class LMStudio(Provider):
    """LM Studio (``lm_studio``). Locally-hosted models via LM Studio. Clear the model field to
    auto-discover the loaded model from /v1/models.

    No key: a server at ``api_base`` (default ``http://127.0.0.1:1234/v1``).
    """

    def __init__(self, model: str, *, api_base: str | None = None) -> None:
        super().__init__("lm_studio", model, api_base=api_base)


class Ollama(Provider):
    """Ollama (``ollama``). Locally-hosted models via Ollama.

    No key: a server at ``api_base`` (default ``http://127.0.0.1:11434``).
    """

    def __init__(self, model: str, *, api_base: str | None = None) -> None:
        super().__init__("ollama", model, api_base=api_base)


class LlamaCpp(Provider):
    """llama.cpp server (``llama_cpp``). A local or remote llama.cpp OpenAI-compatible server.

    No key: a server at ``api_base`` (default ``http://127.0.0.1:8088/v1``).
    """

    def __init__(self, model: str, *, api_base: str | None = None) -> None:
        super().__init__("llama_cpp", model, api_base=api_base)


class OpenAI(Provider):
    """OpenAI API (``openai``). Direct OpenAI API. Requires an OPENAI_API_KEY. Defaults to
    gpt-4o-mini for low cost; swap in gpt-4o or gpt-4-turbo for heavier work.

    Key: ``api_key=``, else ``OPENAI_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("openai", model, api_key=api_key, api_base=api_base)


class Anthropic(Provider):
    """Anthropic API (``anthropic``). Direct Anthropic API. Requires an ANTHROPIC_API_KEY.

    Key: ``api_key=``, else ``ANTHROPIC_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("anthropic", model, api_key=api_key, api_base=api_base)


class AzureOpenAI(Provider):
    """Azure OpenAI (``azure_openai``). Azure-hosted OpenAI models through LiteLLM.

    Key: ``api_key=``, else ``AZURE_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("azure_openai", model, api_key=api_key, api_base=api_base)


class Gemini(Provider):
    """Google Gemini (``gemini``). Gemini AI Studio models through LiteLLM.

    Key: ``api_key=``, else ``GOOGLE_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("gemini", model, api_key=api_key, api_base=api_base)


class VertexAI(Provider):
    """Google Vertex AI (``vertex_ai``). Vertex AI models using Application Default
    Credentials.

    Signs in with this machine's Google Cloud credentials; no key.
    """

    def __init__(self, model: str, *, api_base: str | None = None) -> None:
        super().__init__("vertex_ai", model, api_base=api_base)


class Bedrock(Provider):
    """AWS Bedrock (``bedrock``). Bedrock models using the host AWS credential chain.

    Signs in with this machine's AWS credentials; no key.
    """

    def __init__(self, model: str, *, api_base: str | None = None) -> None:
        super().__init__("bedrock", model, api_base=api_base)


class NvidiaNIM(Provider):
    """NVIDIA NIM (``nvidia_nim``). NVIDIA-hosted or self-hosted NIM endpoints through LiteLLM.

    Key: ``api_key=``, else ``NVIDIA_NIM_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("nvidia_nim", model, api_key=api_key, api_base=api_base)


class OpenRouter(Provider):
    """OpenRouter (``openrouter``). OpenAI-compatible gateway over many providers. Free tier
    models (suffixed :free) work without spend but are heavily rate-limited.

    Key: ``api_key=``, else ``OPENROUTER_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("openrouter", model, api_key=api_key, api_base=api_base)


class Inception(Provider):
    """Inception (Mercury) (``inception``). Inception's Mercury diffusion language models.
    Requires an INCEPTION_API_KEY. Turn on Show diffusion to watch an answer denoise in
    place while it streams.

    Key: ``api_key=``, else ``INCEPTION_API_KEY`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("inception", model, api_key=api_key, api_base=api_base)


class AmSCGateway(Provider):
    """AmSC Model Access Gateway (``amsc_mag``). American Science Cloud's Model Access Gateway
    for Genesis Mission projects. Connect with a myAmSC Personal Access Token (AMSC_TOKEN).
    Available models come from your project allocation. MAG model modifiers pass through
    unchanged, for example gpt-6-luna:high@openai or claude-sonnet@amazon.

    Key: ``api_key=``, else ``AMSC_TOKEN`` in the environment.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | Secret | None = None,
        api_base: str | None = None,
    ) -> None:
        super().__init__("amsc_mag", model, api_key=api_key, api_base=api_base)


class Codex(Provider):
    """Codex (``codex``). Calls the Codex backend directly from CLIO's own process, signed in
    with your Codex account (CLIO's own sign-in, else the Codex CLI login). Usage counts
    against your Codex plan limits.

    Signs in with the account signed in to it on this machine; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("codex", model)


class ClaudeCode(Provider):
    """Claude Code (``claude_code``). Uses the Claude Agent SDK with Claude Code subscription
    auth instead of direct Anthropic API keys. Authenticate Claude Code once on this
    machine; the SDK owns the model session and streaming lifecycle.

    Signs in with the account signed in to it on this machine; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("claude_code", model)


class GitHubCopilot(Provider):
    """GitHub Copilot (``copilot``). Uses your GitHub Copilot plan through the GitHub Copilot
    SDK, signed in with CLIO's GitHub account (never this machine's own Copilot login). The
    models your plan and organization policy allow are listed live; premium models draw on
    the monthly premium-request allowance.

    Signs in with the account signed in to it on this machine; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("copilot", model)


class ALCFSophia(Provider):
    """ALCF Sophia (``argonne_sophia``). Argonne's Sophia inference gateway (vLLM, OpenAI-
    compatible). Auth is a Globus access token minted on demand from the user's anl.gov /
    alcf.anl.gov identity. Run `python -m clio_agent.providers.argonne_auth authenticate`
    once per machine; tokens auto-refresh.

    Signs in with Globus Auth; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("argonne_sophia", model)


class ALCFMetis(Provider):
    """ALCF Metis (``argonne_metis``). Argonne's Metis inference gateway (FastCoE 'api'
    framework, OpenAI-compatible chat-completions). Useful fallback when Sophia is in
    maintenance; typically loads gpt-oss-120b and Llama-4-Maverick. Same Globus tokens as
    Sophia/Polaris.

    Signs in with Globus Auth; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("argonne_metis", model)


class ALCFMinerva(Provider):
    """ALCF Minerva (``argonne_minerva``). Argonne's Minerva inference gateway. Uses the same
    Globus inference sign-in as Sophia and Metis. Models and deployment capabilities are
    discovered from this cluster.

    Signs in with Globus Auth; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("argonne_minerva", model)


class ALCFTara(Provider):
    """ALCF Tara (``argonne_tara``). Argonne's Tara inference gateway. Uses the same Globus
    inference sign-in as Sophia and Metis. Models and deployment capabilities are discovered
    from this cluster.

    Signs in with Globus Auth; no key.
    """

    def __init__(self, model: str) -> None:
        super().__init__("argonne_tara", model)


class VLLM(Provider):
    """vLLM (``vllm``). Any local OpenAI-compatible vLLM server. No Globus needed; the server
    commonly accepts the literal 'EMPTY' API key. Override api_base with the bound port.

    No key: a server at ``api_base`` (default ``http://127.0.0.1:8000/v1``).
    """

    def __init__(self, model: str, *, api_base: str | None = None) -> None:
        super().__init__("vllm", model, api_base=api_base)


#: Each provider class by its catalog id.
PROVIDER_CLASSES: dict[str, type[Provider]] = {
    "lm_studio": LMStudio,
    "ollama": Ollama,
    "llama_cpp": LlamaCpp,
    "openai": OpenAI,
    "anthropic": Anthropic,
    "azure_openai": AzureOpenAI,
    "gemini": Gemini,
    "vertex_ai": VertexAI,
    "bedrock": Bedrock,
    "nvidia_nim": NvidiaNIM,
    "openrouter": OpenRouter,
    "inception": Inception,
    "amsc_mag": AmSCGateway,
    "codex": Codex,
    "claude_code": ClaudeCode,
    "copilot": GitHubCopilot,
    "argonne_sophia": ALCFSophia,
    "argonne_metis": ALCFMetis,
    "argonne_minerva": ALCFMinerva,
    "argonne_tara": ALCFTara,
    "vllm": VLLM,
}

__all__ = [
    "PROVIDER_CLASSES",
    "ALCFMetis",
    "ALCFMinerva",
    "ALCFSophia",
    "ALCFTara",
    "AmSCGateway",
    "Anthropic",
    "AzureOpenAI",
    "Bedrock",
    "ClaudeCode",
    "Codex",
    "Gemini",
    "GitHubCopilot",
    "Inception",
    "LMStudio",
    "LlamaCpp",
    "NvidiaNIM",
    "Ollama",
    "OpenAI",
    "OpenRouter",
    "VLLM",
    "VertexAI",
]
