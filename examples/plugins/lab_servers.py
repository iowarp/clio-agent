"""Two MCP servers: one that needs a key, and one that signs in to other machines as you.

NOT RUN by CLIO's tests: neither server exists. They stand for your lab's own.
"""

from clio import McpServer, Plugin, Secret, Setting


class LabServers(Plugin):
    """The lab's wiki, and the jobs on its cluster."""

    settings = [
        Setting("CLUSTER", "Cluster address", "login.example.org", description="For its jobs"),
    ]
    mcp = [
        McpServer.http(
            "wiki",
            "https://wiki.example.org/mcp",
            headers={"Authorization": Secret.env("WIKI_AUTHORIZATION")},
        ),
        McpServer.stdio(
            "cluster",
            "uvx",
            ["lab-cluster-mcp", "--host", "${CLUSTER}"],
            env={"SSH_AUTH_SOCK": "${CLIO_SSH_AGENT:-}"},
        ),
    ]
