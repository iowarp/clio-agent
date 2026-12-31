"""Read-only NDP discovery with exact catalog and resource identities."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from collections import Counter
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator, model_validator

from clio_agent.gact.storage import ndp_discovery_client as catalog_client
from clio_agent.gact.storage.models import StorageModel
from clio_agent.gact.storage.ndp_ckan import PUBLIC_CATALOG_URL, NDPCkanCatalog, catalog_description
from clio_agent.gact.storage.ndp_record_coverage import record_coverage
from clio_agent.runtime.certificates import tls_context
from clio_agent.runtime.fresh_loop import run_in_new_loop

# Resources kept per dataset; also the most resource IDs one selection may carry.
MAX_DATASET_RESOURCES = 1000
# Resources each search hit lists. A tiled dataset holds hundreds, and listing them all
# put megabytes into every search; the rest are paged with ``resource_page``.
SEARCH_RESOURCES = 20
#: Characters of a resource's own description kept for search results.
RESOURCE_TEXT = 300
RESOURCE_PAGE = 200

# Former built-in Endpoint API default. It never was a public service and no longer answers.
_RETIRED_DEFAULT_API_URL = "http://155.101.6.191:8003"


class NDPEndpoint(StorageModel):
    """An explicitly configured catalog and credential destination, never a resource-supplied host."""

    id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(max_length=4096)
    server: Literal["local", "global"] = "local"
    authenticated: bool = False
    catalog_url: str = ""

    @model_validator(mode="before")
    @classmethod
    def retire_default_api_url(cls, data: Any) -> Any:
        """Keep selections saved under the old built-in default bound to the public catalog."""
        if (
            isinstance(data, dict)
            and data.get("id") == "ndp"
            and str(data.get("url", "")).rstrip("/") == _RETIRED_DEFAULT_API_URL
            and str(data.get("catalog_url", "")).rstrip("/") == PUBLIC_CATALOG_URL
        ):
            return {**data, "url": PUBLIC_CATALOG_URL}
        return data

    @property
    def has_api(self) -> bool:
        """Whether an NDP Endpoint API sits behind this catalog (Pelican, S3, account roles)."""
        return self.url != self.catalog_url

    @field_validator("catalog_url")
    @classmethod
    def validate_catalog_url(cls, value: str) -> str:
        """An optional public CKAN catalog is operator-owned, never taken from dataset metadata."""
        return cls.validate_url(value) if value else ""

    def same_destination(self, other: NDPEndpoint) -> bool:
        """Keep existing source identity when only the public metadata transport improves."""
        return self.model_dump(exclude={"catalog_url"}) == other.model_dump(exclude={"catalog_url"})

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """Keep catalog requests on a single configured origin without userinfo or query strings."""
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Choose an HTTP(S) Endpoint URL without credentials or query parameters"
            )
        return value.rstrip("/")


class NDPResource(StorageModel):
    """One stable catalog resource; URLs are kept privately in the selected-source snapshot."""

    id: str
    path: str
    name: str
    url: str
    format: str = ""
    size: int = 0
    revision: str = ""
    #: The record's own words for the resource (cut at RESOURCE_TEXT characters).
    description: str = ""


class NDPDataset(StorageModel):
    """A dataset identity scoped to its catalog Endpoint."""

    id: str
    name: str
    title: str
    description: str = ""
    organization: str = ""
    endpoint: NDPEndpoint
    resources: list[NDPResource]
    access: Literal["viewer", "request_access"] | None = None
    #: Where and when the record says its data is, as the record states it
    #: (:mod:`ndp_record_coverage`); empty when the catalog path gives no extras.
    coverage: dict[str, Any] = Field(default_factory=dict)


class NDPSelection(StorageModel):
    """Durable resource selection, fetched by the server rather than accepted as arbitrary URLs."""

    id: str
    dataset: NDPDataset


def _name_suffix(item: NDPResource) -> str:
    """The file suffix of a resource's name or URL path (``.img``), or ``""``."""
    for text in (item.name, urlsplit(item.url).path):
        tail = text.rsplit("/", 1)[-1]
        if "." in tail:
            suffix = "." + tail.rsplit(".", 1)[-1].lower()
            if 1 < len(suffix) <= 8 and suffix[1:].isalnum():
                return suffix
    return ""


def _format_label(item: NDPResource) -> str:
    """The record's format; when the record leaves it blank, the file suffix, so labelled."""
    if item.format:
        return item.format
    suffix = _name_suffix(item)
    return f"unspecified ({suffix} from the file name)" if suffix else "unspecified"


def _visible_resource(item: NDPResource) -> dict[str, Any]:
    """A resource without its URL; a blank record format carries the file's suffix.

    NDP records often leave ``format`` blank for tiled rasters and point clouds. The
    suffix of the file name (``.img``, ``.laz``) is what the data says it is; it is
    reported as such, and the record's own field is left as the record states it.
    """
    row = item.model_dump(exclude={"url"})
    if not item.format and (suffix := _name_suffix(item)):
        row["name_suffix"] = suffix
    return row


class NDPCatalog:
    """Adapt existing science discovery to saved-account and selected-source custody."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._results: dict[tuple[str, str], NDPDataset] = {}
        self._public_catalog = NDPCkanCatalog()

    @staticmethod
    def endpoints() -> list[NDPEndpoint]:
        """Load operator-owned endpoints; without one, the public catalog is the only default."""
        raw = os.environ.get("CLIO_STORAGE_NDP_ENDPOINTS", "")
        if raw:
            try:
                endpoints = [NDPEndpoint.model_validate(item) for item in json.loads(raw)]
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    "CLIO_STORAGE_NDP_ENDPOINTS must contain an array of Endpoint settings"
                ) from exc
            if len({item.id for item in endpoints}) != len(endpoints) or len(endpoints) > 50:
                raise ValueError("NDP Endpoint IDs must be unique (maximum 50)")
            if any(
                item.authenticated and not item.url.startswith("https://") for item in endpoints
            ):
                raise ValueError("Authenticated NDP Endpoints require HTTPS")
            return endpoints
        return [
            NDPEndpoint(
                id="ndp",
                name="NDP catalog",
                url=catalog_client.configured_api_url() or PUBLIC_CATALOG_URL,
                server="global",
                catalog_url=PUBLIC_CATALOG_URL,
            )
        ]

    @staticmethod
    def access(
        endpoint: NDPEndpoint, token: str | None
    ) -> tuple[Literal["viewer", "request_access"] | None, str]:
        """Ask the Endpoint/AAI for its live effective role; never infer it from JWT claims."""
        if not token or not endpoint.authenticated:
            return None, ""
        try:
            with httpx.Client(timeout=15, follow_redirects=False, verify=tls_context()) as client:
                response = client.get(
                    endpoint.url + "/user/info", headers={"Authorization": "Bearer " + token}
                )
            if response.status_code == 403:
                return "request_access", ""
            if not response.is_success:
                return (
                    None,
                    "NDP could not check Endpoint access. Catalog browsing is still available.",
                )
            role = response.json().get("effective_role")
            if role in {"viewer", "writer", "admin"}:
                return "viewer", ""
            if role == "none":
                return "request_access", ""
            return None, ""
        except (httpx.HTTPError, ValueError):
            return None, "NDP could not check Endpoint access. Catalog browsing is still available."

    def search(
        self,
        query: str,
        endpoint_id: str = "",
        *,
        only_groups: bool = False,
        token: str | None = None,
        organization: str = "",
        offset: int = 0,
        limit: int = 50,
        resource_format: str = "",
    ) -> dict[str, Any]:
        """Search configured catalogs and preserve exact selections without downloading bytes.

        ``resource_format`` keeps datasets with at least one resource of that format
        (the record's ``format``, case-insensitive): a catalog filter on public
        catalogs, a filter of the returned rows on an Endpoint's own search.
        """
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("Use a nonnegative offset and a page size from 1 to 100")
        endpoints = [item for item in self.endpoints() if not endpoint_id or item.id == endpoint_id]
        if not endpoints:
            raise ValueError("Choose a configured NDP Endpoint")
        datasets: list[NDPDataset] = []
        warnings: list[str] = []
        total, has_more = 0, False
        for endpoint in endpoints:
            count = 0
            access, warning = self.access(endpoint, token)
            if warning:
                warnings.append(warning)
            if only_groups and access != "viewer":
                if access is None:
                    warnings.append(
                        "Only my groups requires a successful live Endpoint access check."
                    )
                continue
            coverage: dict[str, dict[str, Any]] = {}
            try:
                client = catalog_client.NDPClient(base_url=endpoint.url)
                client.timeout = httpx.Timeout(15, connect=5)
                if endpoint.catalog_url:
                    records, count = self._public_catalog.search(
                        endpoint.catalog_url,
                        query,
                        organization,
                        offset,
                        limit,
                        resource_format=resource_format,
                    )
                    coverage = {
                        str(record.get("id")): record_coverage(record) for record in records
                    }
                    rows = [
                        catalog_client.Dataset(
                            **{
                                **record,
                                "notes": record.get("notes") or record.get("description"),
                                "owner_org": (record.get("organization") or {}).get("name")
                                or record.get("owner_org"),
                                # CKAN extras are a list; the picker does not need them.
                                "extras": None,
                            }
                        )
                        for record in records
                    ]
                elif organization:
                    rows = run_in_new_loop(
                        client.search_datasets_advanced(
                            owner_org=organization, server=endpoint.server
                        )
                    )
                    if query:
                        terms = re.findall(r"\w+", query.casefold())
                        rows = [
                            row
                            for row in rows
                            if all(
                                term
                                in " ".join(
                                    [
                                        row.name,
                                        row.title,
                                        row.notes or "",
                                        json.dumps(row.resources),
                                    ]
                                ).casefold()
                                for term in terms
                            )
                        ]
                else:
                    rows = run_in_new_loop(
                        client.search_datasets_simple(terms=[query], server=endpoint.server)
                    )
                if not endpoint.catalog_url and resource_format:
                    wanted = resource_format.casefold()
                    rows = [
                        row
                        for row in rows
                        if any(
                            str((item or {}).get("format") or "").casefold() == wanted
                            for item in row.resources
                        )
                    ]
                if not endpoint.catalog_url:
                    count = min(len(rows), 500)
                    if len(rows) > 500:
                        warnings.append(
                            f"{endpoint.name}: this Endpoint exposes only the first 500 matching datasets. Refine the query or organization."
                        )
                    rows = rows[offset : min(offset + limit, 500)]
            except Exception as exc:
                cause = exc if isinstance(exc, httpx.HTTPStatusError) else exc.__cause__
                status = (
                    f" (HTTP {cause.response.status_code})"
                    if isinstance(cause, httpx.HTTPStatusError)
                    else ""
                )
                raise ValueError(
                    f"{endpoint.name} could not complete this search{status}. "
                    "Try again later or choose another Endpoint."
                ) from exc
            total += count
            has_more = has_more or offset + limit < count
            for item in rows:
                resources = []
                if len(item.resources) > MAX_DATASET_RESOURCES:
                    # No silent truncation: say how many tiles/files cannot be selected.
                    warnings.append(
                        f"{item.title}: CLIO keeps the first {MAX_DATASET_RESOURCES} of "
                        f"{len(item.resources)} resources; the rest cannot be selected here."
                    )
                for index, resource in enumerate(item.resources[:MAX_DATASET_RESOURCES]):
                    url = str(resource.get("url", ""))
                    identifier = str(resource.get("id") or hashlib.sha256(url.encode()).hexdigest())
                    name = str(
                        resource.get("name") or urlsplit(url).path.rsplit("/", 1)[-1] or "resource"
                    )
                    filename = re.sub(r"[^\w. -]", "_", name).strip(" .")[:100] or "resource"
                    if filename.split(".")[0].upper() in {
                        "CON",
                        "PRN",
                        "AUX",
                        "NUL",
                        *[f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(1, 10)],
                    }:
                        filename = "resource_" + filename
                    size = resource.get("size", 0)
                    resources.append(
                        NDPResource(
                            id=identifier,
                            path=f"{index + 1}-{filename}",
                            name=name,
                            url=url,
                            size=int(size) if str(size).isdigit() else 0,
                            format=str(resource.get("format") or ""),
                            description=" ".join(str(resource.get("description") or "").split())[
                                :RESOURCE_TEXT
                            ],
                            revision=hashlib.sha256(
                                json.dumps(resource, sort_keys=True).encode()
                            ).hexdigest(),
                        )
                    )
                dataset = NDPDataset(
                    id=item.id,
                    name=item.name,
                    title=item.title,
                    description=catalog_description(item.notes or ""),
                    organization=item.owner_org or "",
                    endpoint=endpoint,
                    resources=resources,
                    access=access,
                    coverage=coverage.get(str(item.id), {}),
                )
                datasets.append(dataset)
        with self._lock:
            # Bound the private selection cache. Attaching reuses exactly what was shown.
            if len(self._results) + len(datasets) > 2000:
                self._results.clear()
            self._results.update({(item.endpoint.id, item.id): item for item in datasets})
        return {
            "datasets": [self.visible(item) for item in datasets],
            "warnings": list(dict.fromkeys(warnings)),
            "total": total,
            "next_offset": offset + limit if has_more else None,
        }

    def organizations(self, query: str = "", endpoint_id: str = "") -> dict[str, Any]:
        """List catalog organization identities without granting membership or fetching data."""
        endpoints = [item for item in self.endpoints() if not endpoint_id or item.id == endpoint_id]
        if not endpoints:
            raise ValueError("Choose a configured NDP Endpoint")
        organizations: list[dict[str, str]] = []
        for endpoint in endpoints:
            client = catalog_client.NDPClient(base_url=endpoint.url)
            client.timeout = httpx.Timeout(15, connect=5)
            try:
                names = (
                    self._public_catalog.organizations(endpoint.catalog_url)
                    if endpoint.catalog_url
                    else run_in_new_loop(
                        client.list_organizations(name_filter=query or None, server=endpoint.server)
                    )
                )
            except Exception as exc:
                raise ValueError(
                    f"{endpoint.name} could not list organizations. Try again later."
                ) from exc
            organizations.extend(
                {"id": name, "endpoint_id": endpoint.id, "endpoint_name": endpoint.name}
                for name in names[:1000]
                if not query or query.casefold() in name.casefold()
            )
        return {"organizations": organizations}

    @staticmethod
    def visible(
        dataset: NDPDataset, resource_offset: int = 0, resource_limit: int = SEARCH_RESOURCES
    ) -> dict[str, Any]:
        """Expose catalog labels and stable IDs without leaking signed download URLs.

        Lists ``resource_limit`` resources from ``resource_offset``. When that is not
        all of them, says which range is listed, tallies the formats of all of them,
        and gives ``next_resource_offset`` for ``resource_page``.
        """
        resources = dataset.resources
        shown = resources[resource_offset : resource_offset + resource_limit]
        end = resource_offset + len(shown)
        out: dict[str, Any] = {
            **dataset.model_dump(exclude={"endpoint", "resources"}),
            "endpoint_id": dataset.endpoint.id,
            "endpoint_name": dataset.endpoint.name,
            "resources": [_visible_resource(item) for item in shown],
            "resource_count": len(resources),
        }
        if resource_offset or end < len(resources):
            formats = Counter(_format_label(item) for item in resources)
            out["resources_listed"] = f"{resource_offset + 1}-{end} of {len(resources)}"
            out["resource_formats"] = dict(formats.most_common(10))
            if end < len(resources):
                out["next_resource_offset"] = end
        return out

    def resource_page(
        self, dataset_id: str, endpoint_id: str = "", resource_offset: int = 0
    ) -> dict[str, Any]:
        """One page of a searched dataset's resources, as its search kept them."""
        dataset = self.observed(dataset_id, endpoint_id)
        if resource_offset >= max(1, len(dataset.resources)):
            raise ValueError(
                f"{dataset.title} has {len(dataset.resources)} resources; "
                "use a resource_offset below that"
            )
        return {
            "datasets": [self.visible(dataset, resource_offset, RESOURCE_PAGE)],
            "warnings": [],
            "total": 1,
        }

    def observed(self, dataset_id: str, endpoint_id: str = "") -> NDPDataset:
        """Return a dataset exactly as a search showed it, without contacting NDP."""
        with self._lock:
            found = {
                endpoint: item
                for (endpoint, identifier), item in self._results.items()
                if identifier == dataset_id and (not endpoint_id or endpoint == endpoint_id)
            }
        matches = list(found.values())
        if not matches:
            raise ValueError(
                "Search for this NDP dataset with connected_data_search_ndp first; "
                "CLIO only works on datasets a search returned"
            )
        if len(matches) > 1:
            catalogs = ", ".join(sorted(found))
            raise ValueError(
                f"This dataset appears in several catalogs ({catalogs}); pass one as endpoint_id"
            )
        return matches[0]

    def selected(self, endpoint_id: str, dataset_id: str, resources: list[str]) -> NDPDataset:
        """Resolve selected IDs only from server-observed catalog data."""
        with self._lock:
            dataset = self._results.get((endpoint_id, dataset_id))
        if dataset is None:
            raise ValueError("Search for this NDP dataset again before attaching it")
        if not resources:
            raise ValueError(
                "Choose at least one resource ID from this NDP dataset's resource list"
            )
        if len(resources) != len(set(resources)):
            raise ValueError("Repeated NDP resource IDs; include each selected resource only once")
        unknown = set(resources) - {item.id for item in dataset.resources}
        if unknown:
            raise ValueError(
                f"Unknown resource IDs for dataset {dataset.id}: {', '.join(sorted(unknown)[:5])}. "
                "CLIO rejected this selection before contacting NDP. Search for the dataset "
                "again with connected_data_search_ndp and copy its returned resources[].id "
                "values exactly; names, paths and reconstructed IDs are not resource IDs."
            )
        return dataset.model_copy(
            update={"resources": [item for item in dataset.resources if item.id in resources]}
        )

    def refresh(self, dataset: NDPDataset) -> NDPDataset:
        """Refresh selected catalog identities without broadening the approved resource set."""
        if not any(current.same_destination(dataset.endpoint) for current in self.endpoints()):
            raise PermissionError("This NDP Endpoint changed; attach the dataset again")
        self.search(dataset.name, dataset.endpoint.id)
        updated = self.selected(
            dataset.endpoint.id, dataset.id, [item.id for item in dataset.resources]
        )
        paths = {item.id: item.path for item in dataset.resources}
        return updated.model_copy(
            update={
                "resources": [
                    item.model_copy(update={"path": paths[item.id]}) for item in updated.resources
                ]
            }
        )
