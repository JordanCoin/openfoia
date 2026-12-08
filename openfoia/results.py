"""The search-result contract: one row shape for every search output.

Every search output builds its rows here, and nowhere else: ``openfoia search``
(``--json`` and ``--csv``), ``openfoia records search`` (``--json`` and
``--csv``), ``openfoia crossref --csv``, the agent's ``search_records`` tool and
the MCP ``openfoia_search`` tool. A human's spreadsheet and an agent's JSON then
carry the same fields, so any result can be cited and traced to its source, the
time it was received and the network route it took (CLAUDE.md principle 5).
The fields are documented for users in ``docs/SEARCH_RESULTS.md``; keep the two
in step.

:data:`FIELDS`, in order:

``schema_version``
    :data:`SCHEMA_VERSION`, on every row, so a row copied out of its file or
    envelope still says which contract it follows.
``source``
    The records source that returned it: the registry name (``sec``,
    ``nonprofits``), or the crossref source (``icij``, ``opensanctions-local``).
``id``
    The source's own identifier for the record, as ``records fetch`` takes it.
    None when the source gives none (and for crossref, which does not keep one).
``title``
    The record's name or title, as the source gave it. ``""`` when it had none.
``url``
    Where the record can be seen at the source. None when the source gives none.
``snippet``
    Up to :data:`SNIPPET_MAX` characters of text the source returned about the
    record (a highlight, a description, crossref's match details). ``""`` if none.
``date``
    The record's own date as the source gave it (filed, published, created),
    not when it was retrieved. None when there is none.
``type``
    The record's type as the adapter normalised it (``DOCUMENT``,
    ``ORGANIZATION``...). None when not known.
``query``
    The search term this machine sent (or, for a local source, looked up). For
    crossref, the subject name that was checked. ``""`` for a search made only
    with filters (``--docket``, ``--ancestor``); filters are not recorded here.
``retrieved_at``
    When this machine finished receiving the source's answer, by this machine's
    clock, in UTC (``YYYY-MM-DDTHH:MM:SSZ``).
``egress``
    How the request travelled: ``tor`` (through the Tor proxy), ``direct``
    (from this machine's own IP address), ``local`` (answered from data on
    this machine; nothing was sent) or ``loopback`` (sent to a service on this
    machine, the ``web`` source's own SearXNG, which then sent the query on by
    whatever route it is configured with; OpenFOIA cannot see that route).
``credentials``
    ``personal`` (the user's own API key or token went with the request),
    ``withheld`` (the user has one, but it was not sent because the route is
    Tor), ``none`` (no personal key was sent), or None when not recorded.
``confidence``
    A match score in 0..1 when the source gives a real one (OpenSanctions).
    None otherwise: no score is ever invented.

Empty values are ``None`` in JSON and empty cells in CSV, except ``title``,
``snippet`` and ``query``, which are always strings.

Values are untrusted third-party text and are kept as received; each output
makes them safe for where it goes (``termsafe`` for a terminal,
``ensure_ascii`` JSON for a pipe, :func:`csv_cell` for a spreadsheet).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

#: Bump when a field is renamed, removed, reordered or changes meaning. Adding
#: a field at the end is also a bump: readers may check the column count.
SCHEMA_VERSION = 1

FIELDS: tuple[str, ...] = (
    "schema_version",
    "source",
    "id",
    "title",
    "url",
    "snippet",
    "date",
    "type",
    "query",
    "retrieved_at",
    "egress",
    "credentials",
    "confidence",
)

EGRESS_VALUES = ("tor", "direct", "local", "loopback")
CREDENTIAL_VALUES = ("personal", "withheld", "none")
SNIPPET_MAX = 200

_UTC_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

#: extra_data keys an adapter may use for the record's own date, most specific first.
DATE_KEYS = (
    "created_at",
    "submitted",
    "filing_date",
    "date_issued",
    "posted_date",
    "publication_date",
    "date",
)


def utc_now() -> str:
    """Current UTC time as ISO-8601 with a Z suffix, to the second."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _opt_str(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)


def _confidence(value: Any) -> float | None:
    """*value* as a float when it is a real score in 0..1, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0 <= value <= 1 else None


def build_row(
    *,
    source: str,
    query: str,
    retrieved_at: str,
    egress: str,
    id: Any = None,
    title: Any = "",
    url: Any = None,
    snippet: Any = "",
    date: Any = None,
    type: Any = None,
    credentials: str | None = None,
    confidence: Any = None,
) -> dict[str, Any]:
    """One result row, with exactly :data:`FIELDS` in order.

    Raises ValueError for an *egress*, *credentials* or *retrieved_at* outside
    the contract: a row that cannot say how it was fetched is not emitted.
    """
    if egress not in EGRESS_VALUES:
        raise ValueError(f"egress must be one of {EGRESS_VALUES}, got {egress!r}")
    if credentials is not None and credentials not in CREDENTIAL_VALUES:
        raise ValueError(f"credentials must be one of {CREDENTIAL_VALUES}, got {credentials!r}")
    if not isinstance(retrieved_at, str) or not _UTC_STAMP.match(retrieved_at):
        raise ValueError(f"retrieved_at must be UTC YYYY-MM-DDTHH:MM:SSZ, got {retrieved_at!r}")
    snippet = "" if snippet is None else str(snippet)
    return {
        "schema_version": SCHEMA_VERSION,
        "source": str(source),
        "id": _opt_str(id),
        "title": "" if title is None else str(title),
        "url": _opt_str(url),
        "snippet": snippet[:SNIPPET_MAX],
        "date": _opt_str(date),
        "type": _opt_str(type),
        "query": "" if query is None else str(query),
        "retrieved_at": retrieved_at,
        "egress": egress,
        "credentials": credentials,
        "confidence": _confidence(confidence),
    }


# --- records adapters ---------------------------------------------------------------


def entity_id(entity: Any) -> Any:
    """The record's identifier: the first value in ``entity.identifiers``."""
    return next(iter((getattr(entity, "identifiers", None) or {}).values()), None)


def entity_date(entity: Any) -> Any:
    """The record's own date from ``extra_data`` (see :data:`DATE_KEYS`), or None."""
    x = getattr(entity, "extra_data", None) or {}
    return next((x.get(k) for k in DATE_KEYS if x.get(k)), None)


def entity_snippet(entity: Any) -> str:
    """The first highlight, else the description, else the snippet; at most SNIPPET_MAX."""
    x = getattr(entity, "extra_data", None) or {}
    text = (x.get("highlights") or [None])[0] or x.get("description") or x.get("snippet")
    return str(text or "")[:SNIPPET_MAX]


def credential_state(adapter: Any, egress: str) -> str | None:
    """``personal``, ``withheld`` or ``none`` for a records adapter; None if unknown.

    Read from :class:`openfoia.records.base.RecordAdapter`'s bookkeeping in
    ``_personal_credential``, which every adapter that takes a user's key uses.
    An object that is not such an adapter reports None (not recorded) rather
    than a guess. Nothing is sent for a ``local`` row, so it is ``none``.
    """
    if adapter is None or not hasattr(adapter, "personal_credential_used"):
        return None
    if egress == "local":
        return "none"
    if getattr(adapter, "credentials_withheld", False):
        return "withheld"
    if getattr(adapter, "personal_credential_used", False):
        return "personal"
    return "none"


def entity_row(
    entity: Any,
    *,
    source: str,
    query: str,
    egress: str,
    retrieved_at: str,
    adapter: Any = None,
) -> dict[str, Any]:
    """The row for one ``RecordEntity`` from any records adapter.

    Uses only the generic ``RecordEntity`` fields (``name``, ``source_url``,
    ``identifiers``, ``entity_type``, ``extra_data``), so a new adapter's rows
    need no change here. *source* is the registry name the search used. A real
    score comes only from the adapter's optional ``match_confidence(entity)``.
    """
    score = getattr(adapter, "match_confidence", None)
    return build_row(
        source=source,
        id=entity_id(entity),
        title=getattr(entity, "name", ""),
        url=getattr(entity, "source_url", None),
        snippet=entity_snippet(entity),
        date=entity_date(entity),
        type=getattr(entity, "entity_type", None),
        query=query,
        retrieved_at=retrieved_at,
        egress=egress,
        credentials=credential_state(adapter, egress),
        confidence=score(entity) if callable(score) else None,
    )


# --- CSV ----------------------------------------------------------------------------


def csv_cell(value: Any) -> str:
    """Make one value safe for a spreadsheet and a terminal.

    Drops control characters (terminal escape injection via `cat file.csv`) and
    prefixes formula triggers so a cell like =HYPERLINK(...) never executes.
    None is an empty cell. A bare "-" placeholder is left alone.
    """
    v = "" if value is None else str(value)
    v = "".join(ch for ch in v if ch.isprintable() or ch in " \t")
    if v != "-" and v.lstrip(" \t")[:1] in ("=", "+", "-", "@"):
        return "'" + v
    return v


def csv_values(row: dict[str, Any]) -> list[Any]:
    """*row*'s values in :data:`FIELDS` order (cells are neutralised when written)."""
    return [row[name] for name in FIELDS]
