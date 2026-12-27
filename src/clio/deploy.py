"""Where CLIO runs: :class:`Local`, :class:`Remote`, :func:`connect` and :func:`use`.

Example:
    >>> from clio.deploy import Local, Remote
    >>> Triage(on=Local(isolated=True)).run("...")                  # a CLIO of its own
    >>> Triage(on=Remote("https://clio.lab.example")).run("...")    # one that already runs
    >>> Triage(on=Remote(Ssh("polaris"))).run("...")               # there, or started there

An agent runs on ``on``, else on what :func:`use` set, else on ``Local()``: the CLIO server
on this machine, started for the script when there is none.
"""

from clio_agent.client.deploy import (
    Local,
    Remote,
    Ssh,
    Telemetry,
    connect,
    default_target,
    shared_client,
    use,
)

__all__ = [
    "Local",
    "Remote",
    "Ssh",
    "Telemetry",
    "connect",
    "default_target",
    "shared_client",
    "use",
]
