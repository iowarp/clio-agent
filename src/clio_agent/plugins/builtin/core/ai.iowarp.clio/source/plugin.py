"""The core plugin: carried by every agent whose class does not leave it out."""

from clio import Plugin, native_tool

from .flows.workflow import WorkflowFlow


class Core(Plugin):
    """What CLIO gives an agent, unless its class leaves it out: operating guidelines,
    rendering, the task lifecycle, conversation runtime tools and the workflow flow."""

    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["core", "runtime"]
    requires = ["fleet", "streaming"]
    catalogs = ["clio-workspace"]
    flows = [WorkflowFlow]
    # Conversation runtime tools every agent has: tasks, questions, planning state.
    tools = [
        # Shared task controls (query, observe, wait, cancel, collect) and agent controls. The
        # controls an agent reaches for rarely are deferred: named in the prompt, loaded with
        # search_tools when needed.
        native_tool("query_tasks"),
        native_tool("observe_tasks", defer=True),
        native_tool("wait_tasks"),
        native_tool("cancel_tasks", defer=True),
        native_tool("get_task_result", defer=True),
        native_tool("send_agent_message"),
        native_tool("pause_agent", defer=True),
        native_tool("resume_agent", defer=True),
        native_tool("restart_agent", defer=True),
        # Questions, planning state and artifacts.
        native_tool("ask_user"),
        native_tool("plan_enter"),
        native_tool("plan_update"),
        native_tool("plan_exit"),
        native_tool("write_todos"),
        # Listed, not deferred: designation is the only way a file the agent makes becomes an
        # artifact the person can open (#966.1), so its schema must be in every turn's tool list.
        native_tool("create_artifact", defer=False),
        native_tool("raise_alert_card"),
        native_tool("recall_context"),
        native_tool("load_skill"),
        native_tool("search_tools"),
        # A value one of the person's connectors needs, given in the conversation (CN6).
        native_tool("set_connector_value"),
        # A plugin or connector not in this conversation, offered when a request needs it. Listed,
        # not deferred: the session facts name what it offers, and the call is its only use.
        native_tool("offer_plugin", defer=False),
        # The pixels and the last report of an app view open in the conversation (CM1).
        native_tool("look_at_view", defer=True),
        # Bring a browser tab, workspace file/folder, or artifact on screen when the person asks.
        native_tool("show_in_workbench", defer=False),
        native_tool("run_python"),
        native_tool("manage_runtime_package"),
        # Goals, loops and schedules.
        native_tool("set_goal"),
        native_tool("wait_for"),
        native_tool("goal_status"),
        native_tool("set_loop"),
        native_tool("loop_wakeup"),
        native_tool("cron_create", defer=True),
        native_tool("cron_list", defer=True),
        native_tool("cron_delete", defer=True),
        # Uploaded workspace resources.
        native_tool("workspace_resource_list"),
        native_tool("workspace_resource_inspect"),
        native_tool("workspace_resource_wait"),
        native_tool("workspace_resource_read"),
        native_tool("workspace_resource_search"),
        native_tool("workspace_resource_structure"),
        # Site-agnostic remote CLIO deployment over clio-relay + JARVIS + unified grants.
        native_tool("deploy_remote_clio", defer=False),
        native_tool("run_remote_clio_turn", defer=False),
        native_tool("stop_remote_clio", defer=True),
    ]
