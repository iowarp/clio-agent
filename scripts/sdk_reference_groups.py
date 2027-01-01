"""What ``gen_sdk_reference.py`` cannot read from the code: the order of the Reference page's
sections, and what to say of a name whose docstring speaks to CLIO's own developers.

A public name of ``clio`` that is in no section fails the check. To add one, put it in the
section of the page that explains it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    """One section of the page.

    Attributes:
        title: Its heading.
        page: The page that explains its names.
        intro: Text under the heading (MDX).
        names: Names shown in full: signature, arguments and methods.
        table: Names shown as rows of a table.
        columns: The heads of that table.
        module: Where the names are imported from, when that is not ``clio``.
    """

    title: str
    page: str = ""
    intro: str = ""
    names: tuple[str, ...] = ()
    table: tuple[str, ...] = ()
    columns: tuple[str, ...] = ("Name", "What it is", "Attributes")
    module: str = "clio"


SECTIONS: tuple[Section, ...] = (
    Section(
        "Agents",
        "/docs/python/define-an-agent/",
        "The agents and plugins CLIO ships are in `clio.marketplace.default`: "
        "`from clio.marketplace.default import StandardAgent, hdf5`.",
        tuple("Agent Requires Prefers AgentSpec".split()),
    ),
    Section(
        "External agents",
        "/docs/python/define-an-agent/",
        "A peer uses the ordinary agent run and session methods. Its trusted plugin supplies "
        "the transport. `from clio.marketplace.default import ClioCoder` selects the coding peer.",
        tuple(
            (
                "ExternalAgent AcpExternalAgent A2aExternalAgent PeerProtocol PeerWorkspace "
                "CodeTask CodeReport CodeFile CodeCommand CommandStatus CodeCommit"
            ).split()
        ),
    ),
    Section(
        "Plugins and marketplaces",
        "/docs/python/plugins-and-marketplaces/",
        names=("Marketplace", "Url", "PluginRef"),
    ),
    Section(
        "What a script brings",
        "/docs/python/bring-your-own/",
        "Tools and hooks have [a page of their own](/docs/python/tools-and-hooks/).",
        tuple(
            (
                "Skill McpServer Transport PluginRoot PluginData Subagent Effects Derive "
                "tool Callers hook On HookEvent HOOK_EVENTS Power Shows Purpose Unattended ModelView "
                "command PluginHost Capability"
            ).split()
        ),
    ),
    Section(
        "Models",
        "/docs/python/models-and-keys/",
        names=("Provider", "PROVIDER_CLASSES", "Effort", "Sampling", "Main"),
    ),
    Section(
        "Running",
        "/docs/python/run/",
        names=tuple(
            (
                "AgentSession RunStream RunHandle Scratch Context SettingValue "
                "AsyncRunSession AsyncRunStream AsyncRunHandle"
            ).split()
        ),
    ),
    Section(
        "Events",
        "/docs/python/run/#follow-a-run",
        "What a stream yields. Each is a `StreamEvent`, with its own attributes beside "
        "`type`, `occurred_at` and `payload`, the event as the server sent it. An event with "
        "no class of its own arrives as a plain `StreamEvent`.",
        table=tuple(
            (
                "MessagePartDelta MessagePartCompleted MessagePartAdded MessagePartUpdated "
                "MessageCreated MessageCompleted MessageDeleted MessageCanvas "
                "ToolInputDelta ToolCallStarted ToolCallProgress ToolCallCompleted TaskStarted "
                "TaskSettled TaskUpdated FileDiffApplied FileDiffReverted UserQuestionCreated "
                "UserQuestionUpdated UserQuestionAnswered UserQuestionCancelled "
                "UserQuestionExpired PermissionRequested PermissionResolved SessionStatusChanged "
                "SessionUpdated SessionSnapshot SessionCleared TurnRetryRequested McpServerError "
                "McpServerReconnected LMProviderFailed ServerConnected ServerHeartbeat "
                "StreamEvent EventStream"
            ).split()
        ),
        columns=("Event", "When", "Attributes"),
    ),
    Section(
        "Answering the agent",
        "/docs/python/answer-the-agent/",
        names=tuple(
            (
                "Attended Approval Allow Deny AskedQuestion AskedPermission AskedInput "
                "InputKind UserQuestionOption"
            ).split()
        ),
    ),
    Section(
        "Serving",
        "/docs/python/serve/",
        names=("A2A", "A2ASkill", "ACP", "Serving", "ask_caller"),
        module="clio.serve",
    ),
    Section(
        "Results",
        "/docs/python/results/",
        names=tuple(
            (
                "RunResult Status ErrorInfo Artifact Change ChangeKind RunTask TaskKind TaskStatus "
                "Usage TraceEvent"
            ).split()
        ),
    ),
    Section(
        "Tools, sandbox and network",
        "/docs/python/settings/",
        names=tuple("ToolPolicy All Mode Sandbox Network Host UnattendedTrust".split()),
    ),
    Section(
        "Data sources",
        "/docs/python/data-and-compute/",
        "`from clio import data`, then `data.folder(...)` and its siblings. Each returns a "
        "`DataSource`, for the `data` setting.",
        names=tuple("folder s3 sftp github globus drive ndp obsidian DataSource Access".split()),
        module="clio.data",
    ),
    Section(
        "Where CLIO runs",
        "/docs/python/where-clio-runs/",
        "Import `Local`, `Remote` and `Ssh` from `clio.deploy`. The others are in `clio` too.",
        names=tuple("connect use Local Remote Ssh Telemetry".split()),
        module="clio.deploy",
    ),
    Section(
        "Secrets and set-up",
        "/docs/python/setup-and-secrets/",
        names=tuple("Secret check setup Missing MissingKind Question".split()),
    ),
    Section(
        "The client of a server",
        "/docs/python/manage-a-server/",
        "An agent connects by itself. These are for the rest of a server.",
        names=tuple(
            (
                "ClioClient ClioOptions AsyncClioClient RunSession Action TaskOrder "
                "LandStrategy LandOutcome Landing PeerSource PeerCard StoredPeerCard PeerSkill "
                "PeerProblem PeerAuth PeerInterface PeerTextSource"
            ).split()
        ),
    ),
    Section(
        "What the client returns",
        "/docs/python/manage-a-server/",
        "Records of the server. One may carry more fields than its class names: they are in "
        "`model_extra`.",
        table=tuple(
            (
                "AgentInfo Session Message Part Tokens Workspace Tool PostMessageAck "
                "PermissionRequest PermissionList UserQuestion ArtifactReview DocumentManifest "
                "DocumentWorkingCopy DocumentAnchor Health Integration Capabilities Metrics "
                "MetricsSessions MetricsMessages MetricsTokens MetricsCost MetricsLatencyStat "
                "LMProvider LMProviderPreset ModelUse SessionsAPI MessagesAPI WorkspacesAPI "
                "PermissionsAPI DocumentsAPI ResourcesAPI"
            ).split()
        ),
        columns=("Record", "What it is", "Fields"),
    ),
    Section(
        "Errors",
        "/docs/python/errors/",
        table=tuple(
            (
                "ClioSDKError ServerSetupError SetupRequired MissingSetting MissingModel "
                "ModelNotReachable ProviderNotAllowed ProviderNotConfigured AgentNotAvailable MarketplaceNotInstalled "
                "DataSourceUnavailable SecretNotDelivered SessionAttended SettingRefused "
                "ServerUnavailable ServerStartFailed PolicyNotLoaded VersionMismatch SshUnavailable "
                "ServerClaimFailed AgentDefinitionError PluginDefinitionError ProviderParseError "
                "SecretUnavailable RunFailed OutputUnavailable ResultUnavailable RunInFlight NothingRunning SteeringRefused "
                "RetryRefused UploadFailed ModelCannotSeeImages ClioConnectionError ClioAPIError "
                "NotFoundError InvalidRequestError ConflictError PermissionDeniedError "
                "UnsupportedError ServiceUnavailableError InternalServerError WorkflowError"
            ).split()
        ),
        columns=("Error", "Raised when", "A kind of"),
    ),
    Section(
        "For plugin authors",
        "/docs/plugins/reference/",
        "`clio` also holds what a plugin is written with: its class, its values and its fixed "
        "words. A script that runs agents needs none of it.",
        table=tuple("Flow Workflow Step".split()),
        columns=("Name", "What it is"),
    ),
)

#: What a name is, where its docstring does not say it to the reader of the website.
SAYS: dict[str, str] = {
    "Agent": "The base class of every agent. A subclass is an agent, and an instance is that "
    "agent with settings.",
    "AgentSpec": "What an agent is made of, as data: `Triage.spec()`. Its `plugins` lists each "
    "plugin with the class that added it.",
    "Requires": "What a model must support for the agent. What is left out requires nothing.",
    "Prefers": "What the agent would like of a model. It guides the choice and never stops a run.",
    "PluginRef": "A plugin by its id, with an optional version range and marketplace. "
    "`PluginRef.parse` reads the text form, such as `my-market/notes@^2`.",
    "PluginRoot": "The folder that holds what an `McpServer` ships with `files`: "
    '`PluginRoot / "stats_server/main.py"`.',
    "PluginData": 'A folder of the agent\'s own that stays between runs: `PluginData / "cache"`.',
    "Subagent": "A helper with a prompt and plugins of its own, which the agent starts when its "
    "`description` fits the work.",
    "tool": "Makes a function a tool of the agent. Usable bare (`@tool`) or with options.",
    "hook": "Makes a function a hook on an event, one of `HOOK_EVENTS`. The function returns "
    "nothing to let the event go on, or an action such as `hook.deny(reason)`, `hook.add(text)` or "
    "`hook.replace(output)`.",
    "HookEvent": "What a hook is given.",
    "Power": "What a hook may do, for `may`: `@hook(On.tool_call, may=[Power.ask])`. A hook that "
    "returns something `may` does not list is refused.",
    "Shows": "How a reply is shown while a hook that may change it has not run yet: held back "
    "(`Shows.after`), or shown as it comes and then replaced (`Shows.live`).",
    "Purpose": "What a request to the model is for, to narrow a model hook with `purposes`.",
    "Unattended": "What a behavior wants of its question where nobody can be reached.",
    "ModelView": "What the model is about to read, which a `before_model` hook may change.",
    "command": "Makes a function a command of a plugin, which a person runs by its name.",
    "PluginHost": "What a plugin's code can use of CLIO: one attribute per capability its class "
    "lists.",
    "Plugin": "What a plugin brings, as attributes of a class. Its id comes from the class name "
    "and its description from the docstring. An attribute that is not in these tables is an "
    "error, unless its name starts with an underscore.",
    "Capability": "A part of CLIO a plugin's code may use, for `capabilities` on its class.",
    "HOOK_EVENTS": "The events a hook can be on. A script's hooks take all but `session_start` "
    "and `session_end`.",
    "Provider": "The base of every provider class. Use the class of your provider, or "
    "`Provider.parse` for text from a command line.",
    "PROVIDER_CLASSES": "Every provider class, by its provider id.",
    "Main": "The agent's own model, whatever a run makes it. For `subagent_models`.",
    "All": "Every tool the agent has. `All.except_(...)` leaves some out.",
    "AgentSession": "One conversation of an agent, from `Triage.session(...)`. Use it in a "
    "`with` block: leaving the block stops a run that is still going.",
    "RunStream": "The events of a run, from `stream(...)`. Iterate it once; the last item is the "
    "`RunResult`.",
    "RunHandle": "A run under way, from `chat.start(...)`.",
    "SettingValue": "A setting's value and who gave it: `run`, `instance`, `class:<name>`, "
    "`session`, `server`, or `default` for what the script's side fills in.",
    "AsyncRunSession": "The conversation for async code, from `await Triage().asession()`: the "
    "same methods, awaited.",
    "AsyncRunStream": "`RunStream` for async code, from `Triage.astream(...)`: use `async for`.",
    "AsyncRunHandle": "`RunHandle` for async code.",
    "Context": "When a conversation is compacted, which puts a summary in place of its older "
    "messages to free the model's context window.",
    "UserQuestionOption": "A choice the agent offers with a question.",
    "ErrorInfo": "Why a run failed, in `result.error`, or why the server refused a request.",
    "Usage": "Tokens and cost of a run, its subagents included. It is a dict of the server's "
    "numbers, with these as attributes.",
    "TraceEvent": "One event of a run's trace.",
    "RunSession": "A conversation from `client.session(...)`. It has the methods of "
    "`AgentSession` except `change` and `settings`.",
    "ClioClient": "A client of one CLIO server. `clio.connect()` makes one.",
    "ClioOptions": "The settings of a `ClioClient` made without `clio.connect()`.",
    "AsyncClioClient": "`ClioClient` for async code: the same methods, awaited.",
    "ModelUse": "The model a run uses, and whether the script or the server named it",
    "Network": "The hosts a run may reach, and no others.",
    # Events
    "MessagePartDelta": "The agent writes: more of its text, or of its thinking",
    "MessagePartCompleted": "A part of the message is finished; `final_text` is all of it",
    "MessagePartAdded": "A new part of the message begins: text, thinking or a tool call",
    "MessagePartUpdated": "A part was replaced by another version of it",
    "MessageCreated": "A message begins, yours or the agent's",
    "MessageCompleted": "The agent's message is finished",
    "MessageDeleted": "A message was removed",
    "MessageCanvas": "A diffusion model shows its whole answer so far, in place of the one before",
    "ToolInputDelta": "The agent writes what it will give a tool; shown before the call runs",
    "ToolCallStarted": "The agent calls a tool",
    "ToolCallProgress": "A running call reports progress or writes output",
    "ToolCallCompleted": "A call ended; `ok` says whether it worked",
    "TaskStarted": "A subagent starts",
    "TaskSettled": "A subagent ended; `status` says how",
    "TaskUpdated": "Something about a subagent or background work changed",
    "FileDiffApplied": "The agent changed a file with a file tool",
    "FileDiffReverted": "A change was undone",
    "UserQuestionCreated": "The agent asks a question",
    "UserQuestionUpdated": "A question changed. The base of the other question events",
    "UserQuestionAnswered": "A question was answered",
    "UserQuestionCancelled": "A question was withdrawn",
    "UserQuestionExpired": "Nobody answered a question in time",
    "PermissionRequested": "The agent asks for permission",
    "PermissionResolved": "A permission was given or refused, with or without asking",
    "SessionStatusChanged": "The conversation starts or stops working",
    "SessionUpdated": "Something about the conversation changed, such as its title",
    "SessionSnapshot": "How the conversation is as the stream begins",
    "SessionCleared": "The conversation's messages were removed",
    "TurnRetryRequested": "Someone asked for a turn to run again",
    "McpServerError": "An MCP server failed",
    "McpServerReconnected": "An MCP server answers again",
    "LMProviderFailed": "The server could not switch to a model provider",
    "ServerConnected": "The stream is open",
    "ServerHeartbeat": "Nothing happened, and the server is there",
    "StreamEvent": "Any event; the base of the others",
    "EventStream": "Not an event: the events of one conversation, whoever runs it, from "
    "`client.sessions.events(session_id)`",
    # Records
    "AgentInfo": "An agent the server has",
    "Session": "A conversation",
    "Message": "A message of a conversation; `message.text()` is what it says",
    "Part": "A part of a message: text, thinking, a tool call or its result",
    "Tokens": "The tokens of a message",
    "Workspace": "A folder that agents work in",
    "Tool": "A tool the server has",
    "PostMessageAck": "The receipt of a message sent",
    "PermissionRequest": "Something an agent asked permission for",
    "PermissionList": "Permission requests, newest first",
    "UserQuestion": "A question an agent asked",
    "ArtifactReview": "A comment on an artifact",
    "DocumentManifest": "A document an agent made, and how it can be shown",
    "DocumentWorkingCopy": "A document under edit",
    "DocumentAnchor": "The place in a document that a comment is about",
    "Health": "Whether the server works",
    "Integration": "One part of the server, and whether it works",
    "Capabilities": "What the server can do, and its versions",
    "Metrics": "Numbers of the server since it started",
    "MetricsSessions": "Its conversations",
    "MetricsMessages": "Its messages",
    "MetricsTokens": "Its tokens",
    "MetricsCost": "Its cost",
    "MetricsLatencyStat": "How long something takes",
    "LMProvider": "The model the server uses when nobody names one",
    "LMProviderPreset": "A provider the server knows, and how to reach it",
    "SessionsAPI": "The class of `client.sessions`",
    "MessagesAPI": "The class of `client.messages`",
    "WorkspacesAPI": "The class of `client.workspaces`",
    "PermissionsAPI": "The class of `client.permissions`: requests that wait for an answer",
    "DocumentsAPI": "The class of `client.documents`: reviews and working copies of documents",
    "ResourcesAPI": "The class of `client.resources`: files uploaded to a workspace",
    # Errors
    "ClioSDKError": "The base of every error below, except those that are a `ValueError`",
    "ServerSetupError": "Something was missing or wrong before the run; nothing ran",
    "SetupRequired": "Keys, sign-ins or secrets are missing; `.missing` lists them",
    "MissingSetting": "Only inputs of the agent's plugins are missing",
    "MissingModel": "Neither the script nor the server names a model",
    "ModelNotReachable": "The server cannot use the model",
    "ProviderNotAllowed": "The organization's policy does not allow the model's provider",
    "ProviderNotConfigured": "Another name of `MissingModel`",
    "AgentNotAvailable": "The server cannot run the agent; the message lists why",
    "MarketplaceNotInstalled": "A marketplace could not be installed, or lacks the plugin named",
    "DataSourceUnavailable": "A data source could not be attached or read",
    "SecretNotDelivered": "A workflow's step needs a secret that its server cannot be given",
    "SessionAttended": "The conversation was started in the app, where a person answers",
    "SettingRefused": "The server does not have a launch setting the script asks for",
    "ServerUnavailable": "No CLIO server answers, or it refused the token",
    "ServerStartFailed": "A server could not be started",
    "PolicyNotLoaded": "The managed policy of the server's computer cannot be used",
    "VersionMismatch": "The script and the server are different CLIO versions",
    "SshUnavailable": "The machine cannot be reached with `ssh`; `.reason` says why",
    "ServerClaimFailed": "The port on the other machine is taken",
    "AgentDefinitionError": "An agent class is wrong",
    "PluginDefinitionError": "A plugin class is wrong",
    "ProviderParseError": "`Provider.parse` could not read its text",
    "SecretUnavailable": "A `Secret` names something that is not there",
    "RunFailed": "`result.raise_for_status()` on a run that did not complete",
    "OutputUnavailable": "`result.output` on a run that has none",
    "ResultUnavailable": "Part of a result is read after the connection closed, or too early",
    "RunInFlight": "A conversation is asked to run while it runs",
    "NothingRunning": "`steer()` on a conversation that is not running",
    "SteeringRefused": "A peer takes no message while it works; `.reason` says why",
    "RetryRefused": "The server did not run a turn again; `.reason` says why",
    "UploadFailed": "A file could not be given to the run",
    "ModelCannotSeeImages": "Images were given to a model that takes none",
    "ClioConnectionError": "The server did not answer, or the connection broke",
    "ClioAPIError": "The server refused a request; the base of those below",
    "NotFoundError": "There is no such thing on the server",
    "InvalidRequestError": "The server does not accept a value",
    "ConflictError": "Something is busy, or changed meanwhile",
    "PermissionDeniedError": "A rule, or the server's sign-in, refuses it",
    "UnsupportedError": "The server cannot do this",
    "ServiceUnavailableError": "A part of the server is not there now",
    "InternalServerError": "The server failed",
    "WorkflowError": "A workflow cannot run as written",
    # Plugin authors
    "Pack": "A plugin that only names other plugins",
    "PromptFile": 'A prompt read from a file of the plugin: `PromptFile("prompts/reviewer.md")`',
    "native_tool": "Claims a tool CLIO has for the plugin that brings it",
    "host_call": "The server's side of a call from code the agent runs",
    "Flow": "What a message runs, in place of the agent's own loop",
    "Workflow": "Steps, each done by an agent, and which step waits for which",
    "Step": "One step of a workflow",
}

#: What an argument or a field is, where the code does not say.
ARGUMENTS: dict[str, dict[str, str]] = {
    "Requires": {
        "tool_calling": "It can call tools.",
        "vision": "It takes images.",
        "context_tokens": "Its context window holds at least so many tokens.",
        "output_tokens": "It can write at least so many tokens.",
    },
    "Prefers": {
        "model": "A model id.",
        "provider": "A provider id.",
        "effort": "How hard it thinks, as `Effort` names it.",
        "role": "A role whose model is chosen in CLIO's settings, such as `explore`.",
    },
    "AgentSpec": {"dropped": "What a class dropped with `without`."},
    "PluginRef": {
        "id": "The plugin's id.",
        "range": "`^2`, `~2.1`, `>=2.1,<3`; empty for any version.",
        "marketplace": "The marketplace's name; empty for any.",
    },
    "McpServer": {"values": "`env` of a program, `headers` of a server on the web."},
    "Subagent": {
        "id": "Its name: lowercase letters, digits and `-`.",
        "prompt": "What it is told to do and be.",
        "plugins": "The plugins it carries, imported or by id.",
        "description": "What it is for. The agent reads this to decide when to use it.",
        "tools": "The only tools it may call. Default: all that its plugins bring.",
        "prefers": "The model or effort it would like (`Prefers`).",
        "flow": "What it runs. Default: the agent's own loop.",
        "max_iters": "The most steps it may take; `0` for no limit of its own.",
        "structured_outputs": "The fields of a typed answer, each with its type.",
        "internal": "For a plugin's own use. Leave it out in a script.",
        "derive": "`caller`: it carries what the agent that starts it carries.",
        "effects": "`read`: it can read and not change anything.",
    },
    "tool": {
        "name": "Its name, when it is not the function's.",
        "description": "What the agent reads, when it is not the docstring.",
        "title": "What the app shows for a call.",
        "read_only": "`True`: it changes nothing. `False`: it changes files, which a plugin's card then says.",
        "defer": "`True`: the agent is told only its name, and looks up the rest.",
        "callers": "`direct`, `code` or `both`: who may call it.",
        "permission": "`allow`, `ask` or `deny`: the default for it.",
        "timeout": "The most seconds one call may take.",
        "replaces": "In a plugin: the tool this one runs in place of, such as "
        "`workspace.tools.fs_read_file`.",
    },
    "hook": {
        "event": "When it is called, one of `HOOK_EVENTS`.",
        "id": "Its name, when it is not the function's.",
        "before": "Hooks that this one goes before, by id.",
        "after": "Hooks that this one goes after, by id.",
        "title": "What it is called where a person sees it.",
        "may": "The powers it uses, as names: `[Power.ask]`. Anything else it returns is refused.",
        "tools": "Only calls of these: tools, as in `[shell.tools.shell_bash]`, or a regular "
        "expression over their whole names.",
        "purposes": "Only requests to the model for these, by `Purpose` or the name of a role.",
        "shows": "How a reply is shown until a hook that may change it has run (`Shows`).",
        "timeout": "The most seconds it may take.",
        "fail_closed": "`True`: an exception in it, or a script that has ended, refuses.",
    },
    "Sampling": {
        "temperature": "Higher is more varied.",
        "top_p": "Choose among the likeliest words that add up to this share.",
        "top_k": "Choose among this many words.",
        "min_p": "Leave out words less likely than this share of the likeliest.",
        "presence_penalty": "Against words that were used at all.",
        "frequency_penalty": "Against words by how often they were used.",
        "repetition_penalty": "Against repetition, as local servers take it.",
        "seed": "The same seed asks for the same choices.",
    },
    "Scratch": {},
    "Allow": {"for_session": "Also allow the same for the rest of the conversation."},
    "Deny": {"reason": "What the agent reads."},
    "AskedQuestion": {"prompt": "The question."},
    "AskedPermission": {
        "summary": "What it wants, in a line.",
        "session_id": "The conversation whose agent asks: the run's own, or a subagent's.",
    },
    "ToolPolicy": {},
    "RunResult": {
        "session_id": "The conversation, which can be opened in CLIO or continued.",
        "error": "Why the run failed or was cancelled (`ErrorInfo`), else `None`.",
        "approved": "What a tool or an offer asked and got its declared answer: each question "
        "and its answer.",
        "refused": "What needed a person, or the script's functions refused: `what`, `why`, "
        "`reason` and `session_id`.",
        "unattended_answers": "What was trusted or refused with nobody there: `answer`, `about`, "
        "`subject`, `question`, `plugin`, `hook`, `reason`, `session_id` and `times`.",
        "message_id": "The completed message's ID, for `chat.rewind(to=...)`. If a Stop hook "
        "elicits a duplicate answer, `text` returns the original and this ID stays with the "
        "final message.",
        "usage": "Tokens and cost (`Usage`).",
    },
    "ErrorInfo": {
        "message": "What went wrong, for a person.",
        "details": "More, by key. It depends on the code.",
        "recoverable": "Whether trying again can work.",
        "retry_after_s": "Seconds to wait before that, when the server knows.",
    },
    "ClioClient": {
        "options": "Settings for the whole client. Default: CLIO on this machine.",
        "timeout": "The most seconds an ordinary request may take.",
        "stream_read_timeout": "Seconds without a sign of life after which a stream is dead.",
        "retries": "How often a request that only reads is sent again when the connection broke.",
        "transport": "For tests: serves the requests in place of a server.",
        "on": "Where CLIO runs, as for `clio.connect`.",
    },
    "ClioOptions": {
        "url": "The server's address. Default: CLIO on this machine.",
        "token": "The server's token. Default: the one this machine has for it, else the "
        "variable `CLIO_GACT_BEARER_TOKEN`.",
        "launch": "Start a server on this machine when none answers.",
        "workspace": "The folder that runs work in. Default: the current one.",
        "agent": "An agent class, or the id of an agent the server has.",
        "model": "The model as text: `<provider>/<model>`.",
        "max_turns": "The most model steps a run may take, subagents included.",
        "max_budget_usd": "The most a run may spend, subagents included.",
        "banner": "Print what is about to run, to stderr.",
        "provider": "The model as a provider class. `model` wins over it.",
    },
    "connect": {"on": "Where CLIO runs. Default: what `clio.use` set, else `Local()`."},
}

#: What a method does, where its docstring speaks of the class alone.
METHOD_SAYS: dict[str, str] = {
    "Agent.run": "Do `prompt` in a new conversation, wait, and return the `RunResult`.",
    "Agent.stream": "The same, as an iterator of events that ends with the result (`RunStream`).",
    "Agent.session": "One conversation for several runs (`AgentSession`); `id` continues an "
    "earlier one.",
    "Agent.close": "Let go of the agent's conversations, stopping a run that is going, and remove "
    "its scratch folder.",
    "Agent.arun": "`run`, awaited. Cancelling the task cancels the run.",
    "Agent.astream": "`stream`, for `async for`.",
    "Agent.asession": "`session`: `async with await Triage().asession() as chat`.",
    "Agent.spec": "What the agent is made of (`AgentSpec`). On the class only.",
    "HookEvent.args": "The arguments of the tool call.",
    "AgentSession.schedule": "Send a prompt to the conversation later: once, or on a schedule",
    "Usage.tokens_input": "Tokens the models read",
    "Usage.tokens_output": "Tokens the models wrote",
    "Usage.turns": "Times an agent took up a message",
    "ErrorInfo.code": "The kind of error, such as `run_limit_reached`. Test for this one.",
}

#: Names of types in signatures that say nothing to a reader, spelled out.
TYPES: dict[str, str] = {
    "FileArg": "str | os.PathLike[str]",
    "StopChildren": '"stop" | "keep"',
    "ExportMode": '"transcript" | "effects" | "full"',
    "SourceMode": '"read_only" | "working_copy" | "write_enabled"',
    "SessionMode": '"edit" | "plan"',
    "Conversation": '"science" | "coding"',
    "Text": "str | PluginPath",
    "AllTools": "All",
    "Iterable\\[Tool\\]": "list of tools",
}

#: Providers whose key is neither CLIO's to hold nor a sign-in.
OTHER_KEYS = {
    "vertex_ai": "Google's application default credentials",
    "bedrock": "The machine's AWS credentials",
}

#: Methods and properties to show, by class, in reading order.
METHODS: dict[str, tuple[str, ...]] = {
    "Agent": tuple("run stream session close arun astream asession spec".split()),
    "Marketplace": ("path", "plugin", "agent"),
    "Skill": ("dir", "text"),
    "McpServer": ("stdio", "http"),
    "Provider": ("parse",),
    "Secret": ("env", "vault", "file", "reveal"),
    "AgentSession": tuple(
        (
            "run stream start steer cancel change settings tasks rewind retry retrying fork "
            "compact export schedule close"
        ).split()
    ),
    "RunStream": ("cancel", "finish", "close"),
    "RunHandle": ("done", "result", "cancel"),
    "RunResult": tuple(
        "output raise_for_status artifacts changes tasks trace provenance context_frames".split()
    ),
    "Artifact": ("read_bytes", "save"),
    "Change": ("revert",),
    "RunTask": ("result", "cancel", "pause", "resume"),
    "Usage": tuple(
        "cost_usd tokens_input tokens_output tokens_cached turns sessions by_model".split()
    ),
    "HookEvent": ("tool", "args", "result"),
    "Network": ("allow", "none"),
    "All": ("except_",),
    "ErrorInfo": ("code",),
    "ClioClient": ("run", "session", "request", "close"),
}

#: Classes a script does not construct: no signature is shown.
NOT_CALLED = frozenset(
    (
        "AgentSession RunSession RunStream RunHandle AsyncRunSession AsyncRunStream "
        "AsyncRunHandle RunResult ErrorInfo Artifact Change RunTask Usage TraceEvent "
        "AskedQuestion AskedPermission AskedInput UserQuestionOption HookEvent AgentSpec "
        "Missing Question SettingValue DataSource McpServer Skill AsyncClioClient CodeReport "
        "CodeFile CodeCommand CodeCommit"
    ).split()
)

__all__ = [
    "ARGUMENTS",
    "METHODS",
    "METHOD_SAYS",
    "NOT_CALLED",
    "OTHER_KEYS",
    "SAYS",
    "SECTIONS",
    "TYPES",
    "Section",
]
