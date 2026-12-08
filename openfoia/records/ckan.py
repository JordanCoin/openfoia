"""CKAN open-data portals: search datasets on the portals you choose, fetch one dataset's record.

CKAN runs many national and city open-data portals. Its Action API needs no
key: ``GET <portal>/api/3/action/package_search?q=...`` searches one portal and
``package_show?id=...`` returns one dataset with its resource list. There is no
cross-portal index, so a search goes to each chosen portal separately, and
each portal's operator sees the query and the address it came from (your IP,
or a Tor exit's).

Which portals: ``records.ckan_portals`` in config.json (or
``OPENFOIA_CKAN_PORTALS``, comma-separated), else :data:`DEFAULT_CKAN_PORTALS`
(three portals); ``--portal`` on ``records search`` / ``records fetch``
replaces the list for one run. At most :data:`portal_api.MAX_PORTALS`. Only the
user picks them: the agent tool and the MCP server use the configured list and
cannot add a host. ``[]`` turns the source off.

Checked against the live portals on 2026-12-08 (a few requests each):

- ``package_search`` answered HTTP 200 ``{"success": true, "result": {"count",
  "results": [...]}}`` on data.humdata.org, open.africa, data.gov.ie,
  ckan.opendata.swiss, open.canada.ca/data, data.gov.au/data and
  ckan.publishing.service.gov.uk. Fields read here (``id``, ``name``,
  ``title``, ``notes``, ``organization.title``, ``license_title``,
  ``metadata_created``/``metadata_modified``, ``resources[*].name/format/
  size/url/last_modified``) were present on all of them; data.gov.ie gives
  ``title_translated``/``notes_translated`` dicts instead of ``notes``;
  data.gov.uk's ``notes`` carry HTML.
- Some portals live under a path: ``open.canada.ca/api/3/...`` and
  ``data.gov.au/api/3/...`` are 404 HTML pages; the API is under ``/data``.
- data.gov.uk answers ``301`` to www.data.gov.uk, which answers ``301`` to
  ckan.publishing.service.gov.uk. Redirects are never followed (each would be
  a second, unchecked host), so :data:`KNOWN_PORTALS` maps such names to the
  address the API answers on, and the warning names that real host.
- ``package_show`` for an unknown id: HTTP 404 ``{"success": false, "error":
  {"__type": "Not Found Error"}}`` (data.gov.ie). A malformed parameter:
  HTTP 409 ``{"error": {"__type": "Validation Error", "rows": [...]}}``; a bad
  Solr query: HTTP 409 ``"Search Error"``.
- Not usable as CKAN that day: catalog.data.gov (HTTP 404 JSON ``Not Found``
  on ``/api/3/action/package_search``; the US catalog no longer serves this
  API), dados.gov.br (HTTP 401, needs a key), datos.gob.mx (308 then a 404
  page), datos.gob.ar (HTTP 500).
- No rate limit was published or seen. ``rows`` above 1,000 is accepted by
  some portals (data.gov.ie returned 290 of 290 for ``rows=5000``); this
  adapter asks for at most :data:`PAGE_MAX` per portal and caps every
  response at :data:`portal_api.MAX_RESPONSE_BYTES`.

Downloading a resource file (CSV, XLSX) is not done here: the stored record
lists each file's URL, format and size, and resource URLs often point to a
third host (the publisher's own site), which this source never contacts.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from .base import AdapterRequestError, RecordAdapter, RecordEntity, SearchResult
from .portal_api import (
    MAX_PORTALS,
    get_json,
    line,
    parse_portal,
    portal_host,
    text,
    web_link,
)
from .store import store_text_document

SOURCE = "ckan"
PAGE_MAX = 50
MAX_RESOURCES = 500
MAX_TAGS = 30

#: Names whose CKAN API answers elsewhere (seen 2026-12-08). The warning names the target.
KNOWN_PORTALS = {
    "data.gov.uk": "ckan.publishing.service.gov.uk",
    "www.data.gov.uk": "ckan.publishing.service.gov.uk",
    "open.canada.ca": "open.canada.ca/data",
    "data.gov.au": "data.gov.au/data",
    "opendata.swiss": "ckan.opendata.swiss",
}

#: Search filters other sources take; refused here rather than silently ignored.
_UNSUPPORTED = ("jurisdiction", "filing_type", "agency", "since", "until", "docket")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")

NO_PORTALS = (
    "no CKAN portals chosen: set records.ckan_portals in config.json "
    "(or OPENFOIA_CKAN_PORTALS), or pass --portal"
)


def portals_from(value: Any) -> list[str]:
    """Checked, de-duplicated portals from a config or CLI value; ValueError if any is bad."""
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = value.split(",")
    elif isinstance(value, list | tuple):
        items = [part for item in value for part in str(item).split(",")]
    else:
        raise ValueError("records.ckan_portals must be a list of portal host names.")
    portals: list[str] = []
    for item in items:
        if not str(item).strip():
            continue
        portal = parse_portal(item, KNOWN_PORTALS)
        if portal not in portals:
            portals.append(portal)
    if len(portals) > MAX_PORTALS:
        raise ValueError(
            f"{len(portals)} CKAN portals chosen; at most {MAX_PORTALS} are searched at once."
        )
    return portals


def parse_identifier(identifier: Any) -> tuple[str, str]:
    """(portal, dataset name or id) from ``portal:name`` or a dataset page URL; ValueError.

    URLs: ``https://<portal>/dataset/<name>`` (also under a path, such as
    ``https://open.canada.ca/data/dataset/<id>``, and www.data.gov.uk's
    ``/dataset/<id>/<slug>``). The name is checked against CKAN's character
    set, so it can never change the API path; it is sent as a query parameter.
    """
    raw = str(identifier or "").strip()
    shown = line(raw, 200)
    if raw.lower().startswith(("https://", "http://")):
        parts = urlsplit(raw)
        path = parts.path or ""
        if "/dataset/" not in path:
            raise ValueError(f"Not a CKAN dataset URL: {shown!r} (expected .../dataset/<name>).")
        prefix, _, rest = path.partition("/dataset/")
        name = unquote(rest.split("/", 1)[0])
        portal = parse_portal(f"{parts.scheme}://{parts.netloc}{prefix}", KNOWN_PORTALS)
    else:
        raw = raw.removeprefix("ckan:")
        portal_part, sep, name = raw.rpartition(":")
        if not sep or not portal_part:
            raise ValueError(
                f"Not a CKAN dataset id: {shown!r}. Give portal:name, e.g. "
                "data.gov.ie:procurement-of-hot-school-meals, or the dataset's URL."
            )
        portal = parse_portal(portal_part, KNOWN_PORTALS)
    if not _NAME.match(name):
        raise ValueError(f"Not a CKAN dataset name: {line(name, 120)!r}.")
    return portal, name


def canonical_id(identifier: Any) -> str:
    portal, name = parse_identifier(identifier)
    return f"{portal}:{name}"


def _translated(value: Any) -> Any:
    """CKAN's ``*_translated`` dicts: English if present, else the first non-empty value."""
    if isinstance(value, dict):
        if isinstance(value.get("en"), str) and value["en"].strip():
            return value["en"]
        for v in value.values():
            if isinstance(v, str) and v.strip():
                return v
    return None


def _when(value: Any) -> str:
    return line(value, 40) if isinstance(value, str) else ""


def _size(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def human_size(size: int | None) -> str:
    if size is None:
        return "size not listed"
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if size >= step:
            return f"{size / step:.1f} {unit} ({size:,} bytes)"
    return f"{size:,} bytes"


def _error_text(status: int, data: Any) -> str:
    """CKAN's own error message, cleaned: ``{"error": {"__type", "message", field: [...]}}``."""
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        kind = line(error.get("__type"), 60)
        message = line(error.get("message"), 200)
        if not message:
            fields = [
                f"{line(k, 40)}: {line('; '.join(map(str, v)) if isinstance(v, list) else v, 80)}"
                for k, v in error.items()
                if k != "__type"
            ]
            message = "; ".join(fields)[:200]
        return ": ".join(x for x in (kind, message) if x)
    if isinstance(error, str):
        return line(error, 200)
    if isinstance(data, dict):
        return line(data.get("message") or data.get("detail"), 200)
    return ""


class CKANAdapter(RecordAdapter):
    """Search the chosen CKAN portals for datasets; fetch one dataset's metadata.

    Usage::

        adapter = CKANAdapter(portals=["data.gov.ie", "open.canada.ca"])
        results = await adapter.search("procurement")
        entity = await adapter.fetch("data.gov.ie:procurement-of-hot-school-meals")
    """

    source_name = SOURCE
    takes_portals = True

    def __init__(self, portals: Any = None, *, egress=None) -> None:
        super().__init__(egress=egress)
        if portals is None:
            from ..config import load_config  # lazy: monkeypatched in tests

            portals = load_config().records.ckan_portals
        self._portal_error: str | None = None
        try:
            self.portals = portals_from(portals)
        except ValueError as exc:
            self.portals = []
            self._portal_error = f"bad CKAN portal: {exc}"
        if not self.portals and not self._portal_error:
            self._portal_error = NO_PORTALS

    def unavailable_reason(self) -> str | None:
        return self._portal_error

    def search_hosts(self) -> list[str]:
        """Every host a search sends the query to, in order."""
        return list(dict.fromkeys(portal_host(p) for p in self.portals))

    @property
    def search_notice(self) -> str:
        return (
            "each CKAN portal receives the query separately, and its operator can log it with "
            "the address it came from."
        )

    def fetch_hosts(self, identifiers: list[str]) -> list[str]:
        """Hosts ``fetch`` would contact for *identifiers*; ValueError for a bad or unchosen one."""
        hosts: list[str] = []
        for ident in identifiers:
            portal, _ = parse_identifier(ident)
            self._check_chosen(portal)
            if portal_host(portal) not in hosts:
                hosts.append(portal_host(portal))
        return hosts

    def _check_chosen(self, portal: str) -> None:
        if portal not in self.portals:
            raise ValueError(
                f"{portal} is not one of the CKAN portals chosen for this run "
                f"({', '.join(self.portals) or 'none'}). Add --portal {portal} to fetch from it."
            )

    async def _action(self, portal: str, action: str, params: dict[str, Any]) -> Any:
        """One Action API call; the ``result`` value. None for package_show's 404."""
        label = f"CKAN portal {portal}"
        status, data = await get_json(
            self._egress, f"https://{portal}/api/3/action/{action}", params, label=label
        )
        if not isinstance(data, dict):
            raise AdapterRequestError(f"{label} returned JSON that is not a CKAN response.")
        error = data.get("error")
        if (
            status == 404
            and action == "package_show"
            and isinstance(error, dict)
            and error.get("__type") == "Not Found Error"
        ):
            return None
        if status == 429:
            raise AdapterRequestError(f"{label} is rate limiting (HTTP 429). Try again later.")
        if status != 200 or data.get("success") is not True:
            detail = _error_text(status, data)
            hint = ""
            if status == 404 and "success" not in data:
                hint = (
                    " It may not run CKAN, or its API is under a path "
                    "(open.canada.ca/data, data.gov.au/data)."
                )
            raise AdapterRequestError(
                f"{label} answered HTTP {status}" + (f": {detail}." if detail else ".") + hint
            )
        return data.get("result")

    async def _search_portal(
        self, portal: str, params: dict[str, Any]
    ) -> tuple[str, int | None, list[RecordEntity], str | None]:
        try:
            result = await self._action(portal, "package_search", params)
        except AdapterRequestError as exc:
            return portal, None, [], str(exc)
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("results"), list)
            or not isinstance(result.get("count"), int)
            or isinstance(result.get("count"), bool)
        ):
            return portal, None, [], f"CKAN portal {portal} returned an unexpected search result."
        entities = [e for e in (_entity(portal, pkg) for pkg in result["results"]) if e]
        return portal, max(0, result["count"]), entities, None

    async def search(
        self, query: str, page: int = 1, page_size: int = 10, **kwargs: Any
    ) -> SearchResult:
        """One page from every chosen portal, interleaved. A portal that fails sets ``error``.

        The others' results are still returned with it, so a failure never
        hides what did answer, and never reads as "no results".
        """
        rows = max(1, min(int(page_size), PAGE_MAX))
        if self._portal_error:
            return self._failed(query, self._portal_error, page=page, per_page=rows)
        unsupported = [k for k in _UNSUPPORTED if kwargs.get(k)]
        if unsupported:
            return self._failed(
                query,
                f"ckan does not filter by {', '.join(unsupported)}; nothing was sent.",
                page=page,
                per_page=rows,
            )
        query = (query or "").strip()
        if not query:
            return self._failed(query, "Give a search term for CKAN.", page=page, per_page=rows)
        params = {"q": query, "rows": rows, "start": (max(1, int(page)) - 1) * rows}
        outcomes = await asyncio.gather(*(self._search_portal(p, params) for p in self.portals))

        per_portal: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        total = 0
        lists: list[list[RecordEntity]] = []
        for portal, count, entities, error in outcomes:
            if error:
                per_portal[portal] = {"error": error}
                errors.append(error)
                continue
            per_portal[portal] = {"count": count, "returned": len(entities)}
            total += count or 0
            lists.append(entities)
        merged = [e for group in _round_robin(lists) for e in group]
        raw = {"portals": per_portal}
        if errors and not lists:
            return self._failed(query, " | ".join(errors), page=page, per_page=rows)
        error = None
        if errors:
            error = (
                f"{len(errors)} of {len(self.portals)} CKAN portals failed (results from the "
                "others are shown): " + " | ".join(errors)
            )
        return SearchResult(
            source=self.source_name,
            query=query,
            total_results=total,
            entities=merged,
            page=page,
            per_page=rows,
            raw_response=raw,
            error=error,
        )

    async def fetch(self, identifier: str, **kwargs: Any) -> RecordEntity | None:
        """One dataset's record with its resource list. None if the portal has no such dataset.

        Raises AdapterRequestError for a malformed id, a portal not chosen for
        this run (nothing is sent), or a failed request.
        """
        try:
            portal, name = parse_identifier(identifier)
            self._check_chosen(portal)
        except ValueError as exc:
            raise AdapterRequestError(str(exc)) from None
        result = await self._action(portal, "package_show", {"id": name})
        if result is None:
            return None
        entity = _entity(portal, result, full=True) if isinstance(result, dict) else None
        if entity is None:
            raise AdapterRequestError(f"CKAN portal {portal} returned an unexpected dataset.")
        entity.extra_data["retrieved_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        entity.extra_data["full_text"] = dataset_text(entity)
        entity.extra_data["text_length"] = len(entity.extra_data["full_text"])
        return entity

    def store(
        self, entity: RecordEntity, case_id: str | None = None
    ) -> tuple[str | None, str | None]:
        """Save the dataset record as a local Document (CKAN-<portal>:<name>)."""
        ident = entity.identifiers["ckan_id"]
        return store_text_document(
            entity,
            request_number=f"CKAN-{ident}",
            filename=re.sub(r"[^A-Za-z0-9._-]+", "_", f"ckan-{ident}")[:200] + ".txt",
            body=f"Dataset record from the CKAN portal {entity.extra_data['portal']}: "
            f"{entity.source_url}",
            case_id=case_id,
        )

    async def pull_text(
        self, identifier: str, case_id: str | None = None
    ) -> tuple[str | None, str | None]:
        entity = await self.fetch(identifier)
        if not entity:
            return None, None
        return self.store(entity, case_id)


def _round_robin(lists: list[list[RecordEntity]]) -> list[list[RecordEntity]]:
    """Rows of one result per portal, so a limit keeps every portal represented."""
    longest = max((len(x) for x in lists), default=0)
    return [[x[i] for x in lists if i < len(x)] for i in range(longest)]


def _entity(portal: str, pkg: Any, *, full: bool = False) -> RecordEntity | None:
    """A dataset as a RecordEntity: every string cleaned, the name checked before it is in a URL."""
    if not isinstance(pkg, dict):
        return None
    name = pkg.get("name") if isinstance(pkg.get("name"), str) else ""
    uuid = pkg.get("id") if isinstance(pkg.get("id"), str) else ""
    ident = name if _NAME.match(name) else uuid if _NAME.match(uuid) else ""
    if not ident:
        return None
    org = pkg.get("organization") if isinstance(pkg.get("organization"), dict) else {}
    publisher = line(org.get("title") or org.get("name"), 200) or line(pkg.get("author"), 200)
    title = line(pkg.get("title"), 500) or line(_translated(pkg.get("title_translated")), 500)
    description = text(pkg.get("notes")) or text(_translated(pkg.get("notes_translated")))
    created, modified = _when(pkg.get("metadata_created")), _when(pkg.get("metadata_modified"))
    raw_resources = pkg.get("resources") if isinstance(pkg.get("resources"), list) else []
    resources = [r for r in (_resource(r) for r in raw_resources[:MAX_RESOURCES]) if r]
    formats = sorted({r["format"] for r in resources if r["format"]})
    license_name = line(pkg.get("license_title"), 200) or line(pkg.get("license_id"), 100)
    snippet = " | ".join(
        x
        for x in (
            publisher and f"Publisher: {publisher}",
            formats and "Formats: " + ", ".join(formats[:8]),
            line(description, 300),
        )
        if x
    )
    identifiers = {"ckan_id": f"{portal}:{ident}"}
    if uuid and uuid != ident and _NAME.match(uuid):
        identifiers["ckan_uuid"] = uuid
    tags = [
        t
        for t in (
            line(tag.get("display_name") or tag.get("name"), 60)
            for tag in (pkg.get("tags") or [])[:MAX_TAGS]
            if isinstance(tag, dict)
        )
        if t
    ]
    extra: dict[str, Any] = {
        "portal": portal,
        "portal_host": portal_host(portal),
        "publisher": publisher or None,
        "organization": line(org.get("name"), 100) or None,
        "license": license_name or None,
        "license_url": web_link(pkg.get("license_url")) or None,
        "metadata_created": created or None,
        "metadata_modified": modified or None,
        "date": (modified or created)[:10] if _DATE.match(modified or created) else None,
        "num_resources": len(raw_resources),
        "formats": formats,
        "tags": tags,
        "snippet": snippet,
        "publisher_link": web_link(pkg.get("url")) or None,
    }
    if full:
        extra["description_text"] = description
        extra["resources"] = resources
    return RecordEntity(
        entity_type="DATASET",
        name=title or ident,
        source=SOURCE,
        source_url=f"https://{portal}/dataset/{quote(ident, safe='')}",
        identifiers=identifiers,
        extra_data=extra,
    )


def _resource(res: Any) -> dict[str, Any] | None:
    if not isinstance(res, dict):
        return None
    return {
        "name": line(res.get("name"), 300) or line(_translated(res.get("name_translated")), 300),
        "format": line(res.get("format"), 40).upper(),
        "size": _size(res.get("size")),
        "url": web_link(res.get("url")),
        "created": _when(res.get("created")),
        "last_modified": _when(res.get("last_modified")),
        "description": line(res.get("description"), 500)
        or line(_translated(res.get("description_translated")), 500),
    }


def dataset_text(entity: RecordEntity) -> str:
    """The plain-text record stored locally and searched with ``docs grep``."""
    x = entity.extra_data
    lines = [
        f"CKAN dataset: {entity.name}",
        f"Portal: {x['portal']}",
        f"Identifier: {entity.identifiers['ckan_id']}",
        f"Dataset page: {entity.source_url}",
    ]
    if x.get("publisher"):
        lines.append(f"Publisher: {x['publisher']}")
    if x.get("license"):
        lines.append(
            f"License: {x['license']}" + (f" ({x['license_url']})" if x.get("license_url") else "")
        )
    if x.get("metadata_created"):
        lines.append(f"Created: {x['metadata_created']}")
    if x.get("metadata_modified"):
        lines.append(f"Last modified: {x['metadata_modified']}")
    if x.get("publisher_link"):
        lines.append(f"Publisher's link: {x['publisher_link']}")
    if x.get("tags"):
        lines.append("Tags: " + ", ".join(x["tags"]))
    lines += ["", "Description", x.get("description_text") or "(none given)"]
    resources = x.get("resources") or []
    shown = f"{len(resources)}" + (
        f" of {x['num_resources']}" if x["num_resources"] > len(resources) else ""
    )
    lines += ["", f"Resources ({shown})"]
    for i, r in enumerate(resources, 1):
        lines.append(
            f"{i}. {r['name'] or '(no name)'} [{r['format'] or 'format not listed'}, "
            f"{human_size(r['size'])}]"
        )
        lines.append(f"   URL: {r['url'] or '(none, or not an http(s) link)'}")
        if r["last_modified"] or r["created"]:
            lines.append(f"   Last modified: {r['last_modified'] or r['created']}")
        if r["description"]:
            lines.append(f"   {r['description']}")
    lines += [
        "",
        f"Retrieved from https://{x['portal']}/api/3/action/package_show at "
        f"{x.get('retrieved_at', '?')}. Resource files were not downloaded; their URLs may "
        "point to other hosts.",
    ]
    return "\n".join(lines) + "\n"
