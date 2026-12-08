"""Socrata open-data portals: search datasets through Socrata's catalog, fetch one dataset's record.

Socrata (owned by Tyler Technologies since 2018) hosts most US state and city
portals (data.ny.gov, data.texas.gov, data.cityofchicago.org...) and some
elsewhere (www.datos.gov.co in Colombia; EU portals on a separate catalog).
Its Discovery API searches every portal in one call and needs no key:
``GET https://api.us.socrata.com/api/catalog/v1?q=...``. A ``domains=``
parameter limits the results to some portals.

**Who receives the query: the catalog host only** (api.us.socrata.com, or
api.eu.socrata.com with ``records.socrata_region: "eu"``). Limiting the search
to some portals does not send anything to those portals; the catalog sees the
query and the list of portals either way. ``fetch`` asks the same catalog for
one dataset (``ids=``), so it contacts no other host either. The dataset's
export links (CSV, SODA JSON) are listed, not downloaded.

Which portals: ``records.socrata_domains`` (or ``OPENFOIA_SOCRATA_DOMAINS``),
empty by default (every portal in the catalog); ``--portal`` replaces it for
one run. At most :data:`portal_api.MAX_PORTALS`.

Checked against the live API on 2026-12-08 (a few requests):

- ``/api/catalog/v1?q=...&limit=&offset=&only=dataset`` answers HTTP 200
  ``{"results": [...], "resultSetSize": n, "timings": {...}, "warnings": []}``.
  Each result has ``resource`` (``id``, ``name``, ``description``,
  ``attribution``, ``createdAt``, ``updatedAt``, ``data_updated_at``,
  ``columns_name``/``columns_field_name``/``columns_datatype``,
  ``download_count``, ``type``), ``classification`` (``domain_category``,
  ``tags``, ``domain_tags``), ``metadata`` (``domain``, sometimes
  ``license``), ``permalink`` and ``link``.
- ``domains=data.ny.gov,data.texas.gov`` limits results to those portals. An
  unknown domain is HTTP 404 ``{"error": "Domain not found: <name>"}``; an EU
  portal (cohesiondata.ec.europa.eu) is "not found" on the US catalog and
  found on api.eu.socrata.com.
- ``ids=k397-673e`` returns that dataset; an unknown id is HTTP 200 with
  ``results: []``.
- ``offset + limit`` over 10,000 is HTTP 400 ``{"error": "Sum of `offset`
  and `limit` cannot exceed 10000..."}``. A non-numeric ``limit`` is HTTP 500
  ``{"error": "We're sorry. Something went wrong."}``.
- ``only=nonsense`` is HTTP 200 with 0 results, not an error, so the type is
  fixed to ``dataset`` here and never taken from input.
- ``limit=100000`` returned 4,639 results, 38 MB: the server applies no cap.
  This adapter asks for at most :data:`PAGE_MAX` and caps the response size.
- ``https://<domain>/resource/<id>.json`` and
  ``https://<domain>/api/views/<id>/rows.csv?accessType=DOWNLOAD`` served data
  for a data.ny.gov dataset; they are listed in the stored record as export
  links, never fetched by this adapter.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .base import AdapterRequestError, RecordAdapter, RecordEntity, SearchResult
from .portal_api import MAX_PORTALS, get_json, line, parse_host, text, web_link
from .store import store_text_document

SOURCE = "socrata"
#: Discovery API hosts by region. Nothing else is ever contacted by this adapter.
CATALOGS = {"us": "api.us.socrata.com", "eu": "api.eu.socrata.com"}
API_PATH = "/api/catalog/v1"
PAGE_MAX = 100
WINDOW_MAX = 10_000  # offset + limit, the API's own limit
MAX_COLUMNS = 500

_FXF = re.compile(r"^[a-z0-9]{4}-[a-z0-9]{4}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_UNSUPPORTED = ("jurisdiction", "filing_type", "agency", "since", "until", "docket")


def domains_from(value: Any) -> list[str]:
    """Checked, de-duplicated portal domains from a config or CLI value; ValueError if any is bad."""
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = value.split(",")
    elif isinstance(value, list | tuple):
        items = [part for item in value for part in str(item).split(",")]
    else:
        raise ValueError("records.socrata_domains must be a list of portal host names.")
    domains: list[str] = []
    for item in items:
        if str(item).strip():
            host = parse_host(item)
            if host not in domains:
                domains.append(host)
    if len(domains) > MAX_PORTALS:
        raise ValueError(f"{len(domains)} Socrata portals chosen; at most {MAX_PORTALS} at once.")
    return domains


def parse_identifier(identifier: Any) -> tuple[str | None, str]:
    """(portal domain or None, dataset id) from an id, ``domain:id`` or a dataset URL; ValueError.

    Socrata ids are two groups of four lowercase letters or digits
    (``k397-673e``). URLs: ``https://<domain>/d/<id>``, the long
    ``https://<domain>/<Category>/<Name>/<id>`` form, ``/resource/<id>.json``
    and ``/api/views/<id>``.
    """
    raw = str(identifier or "").strip()
    shown = line(raw, 200)
    if raw.lower().startswith(("https://", "http://")):
        parts = urlsplit(raw)
        if parts.scheme != "https":
            raise ValueError(f"Not an HTTPS Socrata URL: {shown!r}.")
        domain = parse_host(f"https://{parts.netloc}")
        segments = [s for s in (parts.path or "").split("/") if s]
        for seg in reversed(segments):
            candidate = re.sub(r"\.(json|csv|xml|geojson)$", "", seg.lower())
            if _FXF.match(candidate):
                return domain, candidate
        raise ValueError(f"No Socrata dataset id in {shown!r} (expected e.g. .../d/abcd-1234).")
    raw = raw.removeprefix("socrata:")
    domain_part, sep, fxf = raw.rpartition(":")
    fxf = fxf.lower()
    if not _FXF.match(fxf):
        raise ValueError(f"Not a Socrata dataset id: {shown!r} (expected e.g. k397-673e).")
    return (parse_host(domain_part) if sep else None), fxf


def canonical_id(identifier: Any) -> str:
    domain, fxf = parse_identifier(identifier)
    return f"{domain}:{fxf}" if domain else fxf


def _error_text(data: Any) -> str:
    if isinstance(data, dict):
        for key in ("error", "message", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return line(value, 200)
            if isinstance(value, dict):
                return line(value.get("message") or value.get("reason"), 200)
    return ""


class SocrataAdapter(RecordAdapter):
    """Search Socrata's catalog for datasets; fetch one dataset's record from the same catalog.

    Usage::

        adapter = SocrataAdapter(portals=["data.ny.gov"])
        results = await adapter.search("lottery")
        entity = await adapter.fetch("data.ny.gov:2vvn-pdyi")
    """

    source_name = SOURCE
    takes_portals = True

    def __init__(self, portals: Any = None, region: str | None = None, *, egress=None) -> None:
        super().__init__(egress=egress)
        if portals is None or region is None:
            from ..config import load_config  # lazy: monkeypatched in tests

            records = load_config().records
            portals = records.socrata_domains if portals is None else portals
            region = records.socrata_region if region is None else region
        self._error: str | None = None
        self.region = str(region or "us").strip().lower()
        self.catalog = CATALOGS.get(self.region, "")
        if not self.catalog:
            self._error = f"unknown Socrata region {line(region, 20)!r}: use " + " or ".join(
                f'"{k}"' for k in CATALOGS
            )
        try:
            self.domains = domains_from(portals)
        except ValueError as exc:
            self.domains = []
            self._error = self._error or f"bad Socrata portal: {exc}"

    def unavailable_reason(self) -> str | None:
        return self._error

    def search_hosts(self) -> list[str]:
        """The one host a search (or fetch) sends anything to."""
        return [self.catalog] if self.catalog else []

    @property
    def search_notice(self) -> str:
        scope = (
            "limited to " + ", ".join(self.domains)
            if self.domains
            else "searching every portal in that catalog"
        )
        return (
            f"the query goes only to {self.catalog or 'the Socrata catalog'} (Socrata's catalog, "
            f"run by Tyler Technologies), {scope}; the portals themselves are not contacted."
        )

    def fetch_hosts(self, identifiers: list[str]) -> list[str]:
        for ident in identifiers:
            parse_identifier(ident)
        return self.search_hosts()

    async def _catalog(self, params: dict[str, Any]) -> dict[str, Any]:
        """One Discovery API call; the decoded body, or AdapterRequestError."""
        if self._error:
            raise AdapterRequestError(self._error)
        label = f"Socrata catalog {self.catalog}"
        status, data = await get_json(
            self._egress, f"https://{self.catalog}{API_PATH}", params, label=label
        )
        detail = _error_text(data)
        if status == 404 and detail.lower().startswith("domain not found"):
            other = [k for k in CATALOGS if k != self.region]
            raise AdapterRequestError(
                f"{label}: {detail}. Check the portal name; a portal hosted in another region "
                f"is only in that catalog (records.socrata_region: {other[0]!r})."
            )
        if status == 429:
            raise AdapterRequestError(f"{label} is rate limiting (HTTP 429). Try again later.")
        if status != 200:
            raise AdapterRequestError(
                f"{label} answered HTTP {status}" + (f": {detail}." if detail else ".")
            )
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("results"), list)
            or not isinstance(data.get("resultSetSize"), int)
        ):
            raise AdapterRequestError(f"{label} returned an unexpected response.")
        return data

    async def search(
        self, query: str, page: int = 1, page_size: int = 10, **kwargs: Any
    ) -> SearchResult:
        """One page of datasets matching *query* (one request to the catalog)."""
        limit = max(1, min(int(page_size), PAGE_MAX))
        offset = (max(1, int(page)) - 1) * limit
        if self._error:
            return self._failed(query, self._error, page=page, per_page=limit)
        unsupported = [k for k in _UNSUPPORTED if kwargs.get(k)]
        if unsupported:
            return self._failed(
                query,
                f"socrata does not filter by {', '.join(unsupported)}; nothing was sent.",
                page=page,
                per_page=limit,
            )
        query = (query or "").strip()
        if not query:
            return self._failed(query, "Give a search term for Socrata.", page=page)
        if offset + limit > WINDOW_MAX:
            return self._failed(
                query,
                f"Socrata's catalog returns only the first {WINDOW_MAX:,} results of a search; "
                "narrow the query.",
                page=page,
                per_page=limit,
            )
        params: dict[str, Any] = {"q": query, "limit": limit, "offset": offset, "only": "dataset"}
        if self.domains:
            params["domains"] = ",".join(self.domains)
        try:
            data = await self._catalog(params)
        except AdapterRequestError as exc:
            return self._failed(query, str(exc), page=page, per_page=limit)
        entities, dropped = [], 0
        for hit in data["results"]:
            entity = _entity(hit)
            if entity is None:
                dropped += 1
            elif self.domains and entity.extra_data["domain"] not in self.domains:
                dropped += 1  # the server's filter is not trusted blindly
            else:
                entities.append(entity)
        total = max(0, data["resultSetSize"])
        return SearchResult(
            source=self.source_name,
            query=query,
            total_results=total,
            entities=entities,
            page=page,
            per_page=limit,
            raw_response={
                "catalog": self.catalog,
                "domains": list(self.domains),
                "dropped": dropped,
                "warnings": [line(w, 200) for w in data.get("warnings") or []][:5],
            },
        )

    async def fetch(self, identifier: str, **kwargs: Any) -> RecordEntity | None:
        """One dataset's record from the catalog. None if the catalog has no such dataset."""
        try:
            domain, fxf = parse_identifier(identifier)
        except ValueError as exc:
            raise AdapterRequestError(str(exc)) from None
        params: dict[str, Any] = {"ids": fxf}
        if domain:
            params["domains"] = domain
        data = await self._catalog(params)
        matches = [
            e
            for e in (_entity(hit, full=True) for hit in data["results"])
            if e
            and e.identifiers["socrata_fxf"] == fxf
            and (domain is None or e.extra_data["domain"] == domain)
        ]
        if not matches:
            return None
        entity = matches[0]
        x = entity.extra_data
        x["also_listed_on"] = sorted({m.extra_data["domain"] for m in matches[1:]} - {x["domain"]})
        x["catalog"] = self.catalog
        x["retrieved_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        x["full_text"] = dataset_text(entity)
        x["text_length"] = len(x["full_text"])
        return entity

    def store(
        self, entity: RecordEntity, case_id: str | None = None
    ) -> tuple[str | None, str | None]:
        """Save the dataset record as a local Document (SOCRATA-<domain>:<id>)."""
        ident = entity.identifiers["socrata_id"]
        return store_text_document(
            entity,
            request_number=f"SOCRATA-{ident}",
            filename=re.sub(r"[^A-Za-z0-9._-]+", "_", f"socrata-{ident}")[:200] + ".txt",
            body=f"Dataset record from Socrata's catalog ({entity.extra_data['catalog']}): "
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


def _strings(value: Any, limit: int, count: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [s for s in (line(v, limit) for v in value[:count] if isinstance(v, str)) if s]


def _entity(hit: Any, *, full: bool = False) -> RecordEntity | None:
    """A catalog result as a RecordEntity. The id and domain are checked before any URL is built."""
    if not isinstance(hit, dict):
        return None
    res = hit.get("resource") if isinstance(hit.get("resource"), dict) else {}
    meta = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
    cls = hit.get("classification") if isinstance(hit.get("classification"), dict) else {}
    fxf = res.get("id") if isinstance(res.get("id"), str) else ""
    if not _FXF.match(fxf):
        return None
    try:
        domain = parse_host(meta.get("domain"))
    except ValueError:
        return None
    owner = hit.get("owner") if isinstance(hit.get("owner"), dict) else {}
    publisher = line(res.get("attribution"), 200) or line(owner.get("display_name"), 200)
    description = text(res.get("description"))
    created = line(res.get("createdAt"), 40)
    updated = line(res.get("data_updated_at") or res.get("updatedAt"), 40)
    category = line(cls.get("domain_category"), 100)
    tags = list(
        dict.fromkeys(_strings(cls.get("tags"), 60, 30) + _strings(cls.get("domain_tags"), 60, 30))
    )
    downloads = res.get("download_count")
    names = res.get("columns_name") if isinstance(res.get("columns_name"), list) else []
    fields = res.get("columns_field_name")
    types = res.get("columns_datatype")
    fields = fields if isinstance(fields, list) else []
    types = types if isinstance(types, list) else []
    columns = [
        {
            "name": line(name, 200),
            "field": line(fields[i] if i < len(fields) else "", 100),
            "type": line(types[i] if i < len(types) else "", 40),
        }
        for i, name in enumerate(names[:MAX_COLUMNS])
    ]
    snippet = " | ".join(
        x
        for x in (
            f"Portal: {domain}",
            publisher and f"Publisher: {publisher}",
            line(description, 300),
        )
        if x
    )
    extra: dict[str, Any] = {
        "domain": domain,
        "publisher": publisher or None,
        "category": category or None,
        "license": line(meta.get("license"), 200) or None,
        "created_at_source": created or None,
        "data_updated_at": updated or None,
        "metadata_updated_at": line(res.get("metadata_updated_at"), 40) or None,
        "date": updated[:10] if _DATE.match(updated) else None,
        "dataset_type": line(res.get("type"), 40) or None,
        "provenance": line(res.get("provenance"), 40) or None,
        "download_count": downloads
        if isinstance(downloads, int) and not isinstance(downloads, bool)
        else None,
        "column_count": len(names),
        "tags": tags,
        "snippet": snippet,
        "attribution_link": web_link(res.get("attribution_link")) or None,
    }
    if full:
        extra["description_text"] = description
        extra["columns"] = columns
        extra["exports"] = {
            "CSV": f"https://{domain}/api/views/{fxf}/rows.csv?accessType=DOWNLOAD",
            "JSON (SODA API)": f"https://{domain}/resource/{fxf}.json",
        }
    return RecordEntity(
        entity_type="DATASET",
        name=line(res.get("name"), 500) or fxf,
        source=SOURCE,
        source_url=f"https://{domain}/d/{fxf}",
        identifiers={"socrata_id": f"{domain}:{fxf}", "socrata_fxf": fxf},
        extra_data=extra,
    )


def dataset_text(entity: RecordEntity) -> str:
    """The plain-text record stored locally and searched with ``docs grep``."""
    x = entity.extra_data
    lines = [
        f"Socrata dataset: {entity.name}",
        f"Portal: {x['domain']}",
        f"Identifier: {entity.identifiers['socrata_id']}",
        f"Dataset page: {entity.source_url}",
    ]
    for label, key in (
        ("Publisher", "publisher"),
        ("Category", "category"),
        ("License", "license"),
        ("Created", "created_at_source"),
        ("Data last updated", "data_updated_at"),
        ("Metadata last updated", "metadata_updated_at"),
        ("Provenance", "provenance"),
        ("Publisher's link", "attribution_link"),
    ):
        if x.get(key):
            lines.append(f"{label}: {x[key]}")
    if x.get("download_count") is not None:
        lines.append(f"Downloads (as counted by Socrata): {x['download_count']:,}")
    if x.get("tags"):
        lines.append("Tags: " + ", ".join(x["tags"]))
    if x.get("also_listed_on"):
        lines.append("Also listed on: " + ", ".join(x["also_listed_on"]))
    lines += ["", "Description", x.get("description_text") or "(none given)"]
    columns = x.get("columns") or []
    shown = f"{len(columns)}" + (
        f" of {x['column_count']}" if x["column_count"] > len(columns) else ""
    )
    lines += ["", f"Columns ({shown})"]
    lines += [f"- {c['name']} ({c['field'] or '?'}, {c['type'] or '?'})" for c in columns]
    lines += ["", "Exports (the whole table; size not listed by the catalog)"]
    lines += [f"- {kind}: {url}" for kind, url in (x.get("exports") or {}).items()]
    lines += [
        "",
        f"Retrieved from https://{x.get('catalog', '?')}{API_PATH} at "
        f"{x.get('retrieved_at', '?')}. No data rows were downloaded.",
    ]
    return "\n".join(lines) + "\n"
