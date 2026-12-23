"""``client.compute``: clusters reached through relay, and the jobs on them."""

from __future__ import annotations

import builtins
import json
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field

from clio_agent.client.api._base import CannotChange, Namespace, Row, given, segment

#: The longest the server asks a site for an answer.
_SITE_TIMEOUT_S = 60.0


class ComputeSites(Row):
    """The sites, and whether the relay plugin that reaches them can be used."""

    installed: bool = False
    trusted: bool = False
    server_ready: bool = False
    #: Each site's ``id``, ``name`` and state.
    sites: list[dict[str, Any]] = Field(default_factory=list)
    #: Where relay's command and its settings are, on the server's machine.
    relay: dict[str, str] = Field(default_factory=dict)


class Job(Row):
    """A job on a cluster."""

    #: What :meth:`Compute.cancel` and :meth:`Compute.pull_results` take.
    operation_id: str | None = None
    #: The scheduler's own id.
    job_id: str | None = None
    site_id: str | None = None
    label: str | None = None
    state: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    #: The task that follows it, for ``client.tasks``.
    handle: str | None = None
    session_id: str | None = None


class JobList(Row):
    """Jobs, and what could not be asked."""

    jobs: list[Job] = Field(default_factory=list)
    #: Why the sites could not be asked, else ``None``.
    live_error: str | None = None
    #: Each site that did not answer, and why.
    site_errors: list[dict[str, str]] = Field(default_factory=list)


class Compute(Namespace):
    """The clusters of the server."""

    def sites(self) -> ComputeSites:
        """The sites relay is set up for."""

        return ComputeSites.model_validate(self._get("/v1/compute/sites"))

    def add_site(
        self,
        site_id: str,
        *,
        adapter: str | None = None,
        config: Mapping[str, Any] | None = None,
        name: str | None = None,
        policy: Literal["open", "guarded"] | None = None,
        spend: Literal["always", "never"] | float | None = None,
    ) -> ComputeSites:
        """Add a site, with the relay that the server's plugin pins; the sites after it.

        It is kept for the person, for every later conversation. This runs relay's own
        command, so it works only for a server on this machine and needs uv. The first
        call downloads relay.

        Args:
            site_id: The name jobs and agents call it by.
            adapter: How relay reaches it: ``ssh``, ``globus``, ``tapis``, ``iri``,
                ``sky``, ``worker`` or ``local``. Default: relay's own.
            config: The adapter's settings, such as ``{"host": "polaris"}``.
            name: What people see.
            policy: ``guarded`` asks before more than reading. A script's run cannot be
                asked, so it is refused there.
            spend: When to ask before a job: ``always``, ``never``, or above so many
                node-hours.

        Raises:
            CannotChange: The server is on another machine, relay is not installed, or it
                refused the site; the message says why.
        """

        from clio_agent.client.relay_command import run_relay  # noqa: PLC0415 - rarely used

        given_options = {
            "adapter": adapter,
            "config": json.dumps(dict(config)) if config else None,
            "name": name,
            "policy": policy,
            "spend": None if spend is None else str(spend),
        }
        options = [
            text
            for key, value in given_options.items()
            if value is not None
            for text in (f"--{key}", value)
        ]
        run_relay(self._client, self.sites(), ["site", "add", site_id, *options])
        return self.sites()

    def jobs(self, *, site: str | None = None, live: bool = False) -> JobList:
        """The jobs CLIO knows of.

        ``live`` asks the sites how they are now, which takes up to a minute; a site that
        does not answer is in ``.site_errors``, and its jobs are as last seen.
        """

        params = given(site=site)
        if live:
            params.update(live="true", timeout_s=_SITE_TIMEOUT_S)
        response = self._client._request(
            "GET", "/v1/compute/jobs", params=params or None, timeout=2 * _SITE_TIMEOUT_S
        )
        return JobList.model_validate(response.json())

    def cancel(self, job: Job | str, *, site: str | None = None) -> dict[str, Any]:
        """Stop a job, given as :meth:`jobs` returned it or by its ``operation_id``.

        Raises:
            CannotChange: The site did not take the cancellation; the message says why.
        """

        operation, body = _addressed(job, site)
        path = f"/v1/compute/jobs/{segment(operation)}/cancel"
        answer = dict(self._send("POST", path, body, timeout=2 * _SITE_TIMEOUT_S))
        if not answer.get("cancelled"):
            raise CannotChange(f"job {operation} was not cancelled: {answer.get('detail')}")
        return answer

    def pull_results(
        self, job: Job | str, *, site: str | None = None, path: str | None = None
    ) -> builtins.dict[str, Any]:
        """Read a job's results, or one ``path`` of them, from the cluster: ``content`` is
        their text and ``structured`` their data."""

        operation, body = _addressed(job, site)
        body.update(given(path=path), timeout_s=_SITE_TIMEOUT_S)
        route = f"/v1/compute/jobs/{segment(operation)}/results/pull"
        return dict(self._send("POST", route, body, timeout=2 * _SITE_TIMEOUT_S))


def _addressed(job: Job | str, site: str | None) -> tuple[str, dict[str, Any]]:
    if isinstance(job, str):
        return job, given(site=site)
    if not job.operation_id:
        raise ValueError(f"job {job.job_id or job.label} was not started by relay")
    where = site or job.site_id
    return job.operation_id, given(site=where, job_id=job.job_id, handle=job.handle)


__all__ = ["Compute", "ComputeSites", "Job", "JobList"]
