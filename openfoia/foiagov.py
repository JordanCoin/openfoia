"""FOIA.gov agency directory: where and how to send a federal FOIA request.

FOIA.gov (run by the Department of Justice's Office of Information Policy)
publishes every federal agency component that handles FOIA requests: its FOIA
email, fax, mailing address, web portal, reading rooms and the median days it
took to answer simple and complex requests in its latest annual report.
``openfoia agency sync`` downloads that directory once, explicitly, and fills
in the local agency table, so filing a request works offline afterwards.

Checked live on 2026-12-08:

- ``GET https://api.foia.gov/api/agency_components`` (JSON:API) with
  ``include=agency`` returns components with their parent agency;
  ``page[limit]=50`` and ``page[offset]`` page through 617 components
  (409 active) in 13 requests, about 4 MB.
- An api.data.gov key is required. ``DEMO_KEY`` works and is shared and
  rate-limited per IP (it had under 10 requests left an hour on a shared
  address). The key is sent in the ``X-Api-Key`` header, never in the URL.
- The ``links.next`` URL the API returns drops the key, so it is not
  followed: page URLs are built here from the offset.
- ``portal_submission_format`` is ``email`` or ``api``; ``api`` means the
  request is submitted through FOIA.gov's own form (``submission_web``).
- Abbreviations are not unique (22 components are "OIG"), so a component is
  matched to an existing agency by its FOIA.gov id, then by an abbreviation
  only one active component has, then by exact name.

No search terms are sent: the whole directory is downloaded. The server sees
the IP address (a Tor exit with network.tor) and the key. A personal key in
OPENFOIA_API_DATA_GOV_KEY identifies its owner, so over Tor it is withheld and
DEMO_KEY is used, as for the other api.data.gov sources.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .net import EgressPolicy
from .records.base import AdapterRequestError
from .records.keyed_api import clean_line, error_detail, read_capped

API_HOST = "api.foia.gov"
COMPONENTS_URL = f"https://{API_HOST}/api/agency_components"
DEMO_KEY = "DEMO_KEY"
PAGE_SIZE = 50
#: Pages read at most (617 components fit in 13 today).
MAX_PAGES = 40
MAX_PAGE_BYTES = 8 * 1024 * 1024

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
_PHONE = re.compile(r"^[0-9+()./ x-]{7,30}$")
_YEAR = re.compile(r"^(19|20)\d{2}$")


class FoiaGovError(RuntimeError):
    """The directory could not be read; nothing was changed locally."""


@dataclass
class Component:
    """One FOIA.gov agency component, cleaned and validated."""

    foiagov_id: str
    name: str
    abbreviation: str | None
    parent_name: str | None
    parent_abbreviation: str | None
    active: bool
    email: str | None
    fax: str | None
    address: str | None
    portal_url: str | None
    submits_via_portal: bool
    median_days_simple: float | None
    median_days_complex: float | None
    stats_year: int | None

    @property
    def display_name(self) -> str:
        """The component's name, with its parent agency when the name alone is ambiguous."""
        parent = self.parent_abbreviation or self.parent_name
        if not parent or not self.parent_name:
            return self.name
        if self.name.casefold() == self.parent_name.casefold():
            return self.name
        if self.parent_name.casefold() in self.name.casefold():
            return self.name
        return f"{self.name} ({parent})"


def _days(value: Any) -> float | None:
    try:
        days = float(str(value).strip())
    except (TypeError, ValueError):
        return None  # "N/A", empty
    return days if 0 <= days < 100_000 else None


def _url(value: Any) -> str | None:
    uri = value.get("uri") if isinstance(value, dict) else value
    text = clean_line(uri, 500)
    if not re.match(r"^https?://[A-Za-z0-9.-]+(:\d+)?(/\S*)?$", text):
        return None
    return text


def _address(title: str, raw: Any) -> str | None:
    if not isinstance(raw, dict):
        return None
    lines = [
        clean_line(raw.get(k), 200) for k in ("address_line1", "address_line2", "address_line3")
    ]
    city = clean_line(raw.get("locality"), 100)
    region = clean_line(raw.get("administrative_area"), 20)
    postal = clean_line(raw.get("postal_code"), 20)
    last = ", ".join(x for x in (city, " ".join(x for x in (region, postal) if x)) if x)
    body = [x for x in (*lines, last) if x]
    if not body:
        return None
    return "\n".join([title, *body])


def parse_page(payload: dict[str, Any]) -> list[Component]:
    """Components from one JSON:API page; malformed entries are skipped, never guessed."""
    parents: dict[str, dict[str, Any]] = {}
    for item in payload.get("included") or []:
        if isinstance(item, dict) and item.get("type") == "agency":
            parents[str(item.get("id"))] = item.get("attributes") or {}
    out = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict) or item.get("type") != "agency_component":
            continue
        cid = str(item.get("id") or "")
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        name = clean_line(attrs.get("title"), 200)
        if not _UUID.match(cid) or not name:
            continue
        rel = ((item.get("relationships") or {}).get("agency") or {}).get("data") or {}
        parent = parents.get(str(rel.get("id"))) or {}
        emails = attrs.get("email") if isinstance(attrs.get("email"), list) else []
        email = next(
            (e for e in (clean_line(x, 255) for x in emails) if _EMAIL.match(e)),
            None,
        )
        fax = clean_line(attrs.get("submission_fax"), 30)
        year = clean_line(attrs.get("request_data_year"), 4)
        portal = _url(attrs.get("submission_web"))
        abbreviation = clean_line(attrs.get("abbreviation"), 40) or None
        out.append(
            Component(
                foiagov_id=cid,
                name=name,
                abbreviation=abbreviation,
                parent_name=clean_line(parent.get("name"), 200) or None,
                parent_abbreviation=clean_line(parent.get("abbreviation"), 40) or None,
                active=attrs.get("status") is True,
                email=email,
                fax=fax if _PHONE.match(fax) else None,
                address=_address(name, attrs.get("submission_address")),
                portal_url=portal or _url(attrs.get("website")),
                submits_via_portal=attrs.get("portal_submission_format") == "api" and bool(portal),
                median_days_simple=_days(attrs.get("request_data_simple_median_days")),
                median_days_complex=_days(attrs.get("request_data_complex_median_days")),
                stats_year=int(year) if _YEAR.match(year) else None,
            )
        )
    return out


def api_key_for(policy: EgressPolicy, personal: str | None) -> tuple[str, bool]:
    """(key to send, personal key withheld). Over Tor a personal key is never sent."""
    personal = personal if personal and personal != DEMO_KEY else None
    if personal and policy.is_tor:
        return DEMO_KEY, True
    return personal or DEMO_KEY, False


async def fetch_components(policy: EgressPolicy, api_key: str) -> list[Component]:
    """Every component, page by page. Raises FoiaGovError; never returns a partial list."""
    components: list[Component] = []
    for page in range(MAX_PAGES):
        params = {
            "include": "agency",
            "page[limit]": str(PAGE_SIZE),
            "page[offset]": str(page * PAGE_SIZE),
        }
        try:
            status, body, _ = await read_capped(
                policy,
                COMPONENTS_URL,
                params=params,
                headers={"X-Api-Key": api_key, "Accept": "application/vnd.api+json"},
                max_bytes=MAX_PAGE_BYTES,
                label="FOIA.gov",
                timeout=60.0,
            )
        except AdapterRequestError as exc:
            raise FoiaGovError(str(exc)) from exc
        except Exception as exc:  # transport: name the error type, never a partial result
            raise FoiaGovError(f"could not reach {API_HOST} ({type(exc).__name__})") from exc
        if status in (403, 429):
            hint = (
                "the shared DEMO_KEY is rate-limited per IP address; set your own free key in "
                "OPENFOIA_API_DATA_GOV_KEY (https://api.data.gov/signup/)"
                if api_key == DEMO_KEY
                else "check OPENFOIA_API_DATA_GOV_KEY"
            )
            raise FoiaGovError(f"{API_HOST} refused the request (HTTP {status}): {hint}")
        if status != 200:
            raise FoiaGovError(f"{API_HOST} answered HTTP {status}{error_detail(body)}")
        try:
            payload = json.loads(body)
        except ValueError:
            raise FoiaGovError(f"{API_HOST} did not answer with JSON") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise FoiaGovError(f"{API_HOST} answered with unexpected JSON")
        components.extend(parse_page(payload))
        if len(payload["data"]) < PAGE_SIZE:
            return components
    raise FoiaGovError(f"{API_HOST} returned more than {MAX_PAGES} pages; stopped")


# ---------------------------------------------------------------------------
# Applying the directory to the local agency table
# ---------------------------------------------------------------------------

#: Contact fields filled from FOIA.gov; a stored value is only replaced with overwrite=True.
CONTACT_FIELDS = ("foia_email", "foia_fax", "foia_address", "foia_portal_url")


@dataclass
class SyncReport:
    added: list[str] = field(default_factory=list)
    updated: list[tuple[str, list[str]]] = field(default_factory=list)
    unchanged: int = 0
    inactive_skipped: int = 0
    #: (agency, field, stored value, FOIA.gov value) left as stored (no --overwrite).
    conflicts: list[tuple[str, str, str, str]] = field(default_factory=list)


def same_value(field_name: str, stored: str, new: str) -> bool:
    """True when two values differ only in formatting (case, spacing, +1, trailing slash)."""
    if field_name == "foia_fax":
        digits = [re.sub(r"\D", "", v) for v in (stored, new)]
        digits = [d[1:] if len(d) == 11 and d.startswith("1") else d for d in digits]
        return digits[0] == digits[1]
    if field_name == "foia_email":
        return stored.strip().casefold() == new.strip().casefold()
    if field_name == "foia_portal_url":
        norm = [
            re.sub(r"^https?://(www\.)?", "", v.strip()).rstrip("/").casefold()
            for v in (stored, new)
        ]
        return norm[0] == norm[1]
    return " ".join(stored.split()).casefold() == " ".join(new.split()).casefold()


def _contact(c: Component) -> dict[str, str | None]:
    return {
        "foia_email": c.email,
        "foia_fax": c.fax,
        "foia_address": c.address,
        "foia_portal_url": c.portal_url,
    }


def _preferred(c: Component):
    from .models import DeliveryMethod  # lazy: ORM

    if c.submits_via_portal:
        return DeliveryMethod.WEB_PORTAL
    if c.email:
        return DeliveryMethod.EMAIL
    if c.address:
        return DeliveryMethod.MAIL
    if c.fax:
        return DeliveryMethod.FAX
    return DeliveryMethod.WEB_PORTAL


def apply_directory(
    session: Any,
    components: list[Component],
    *,
    overwrite: bool = False,
    now: datetime | None = None,
) -> SyncReport:
    """Match each active component to a federal agency and fill in what FOIA.gov knows.

    Matching: FOIA.gov id, then an abbreviation exactly one active component
    uses (and exactly one stored agency has), then the exact name. Unmatched
    components are added. Contact fields fill blanks; a stored value that
    differs is reported as a conflict and kept unless *overwrite*. FOIA.gov's
    own figures (median days, report year, parent agency) are always updated.
    Inactive components are skipped.
    """
    from .models import Agency, AgencyLevel  # lazy: ORM

    now = now or datetime.now(UTC)
    report = SyncReport()
    active = [c for c in components if c.active]
    report.inactive_skipped = len(components) - len(active)

    federal = session.query(Agency).filter(Agency.level == AgencyLevel.FEDERAL).all()
    by_id = {a.foiagov_id: a for a in federal if a.foiagov_id}
    stored_abbr: dict[str, list[Any]] = {}
    for a in federal:
        if a.abbreviation:
            stored_abbr.setdefault(a.abbreviation.casefold(), []).append(a)
    comp_abbr: dict[str, int] = {}
    for c in active:
        if c.abbreviation:
            comp_abbr[c.abbreviation.casefold()] = comp_abbr.get(c.abbreviation.casefold(), 0) + 1
    by_name = {a.name.casefold(): a for a in federal}
    claimed: set[str] = set()

    for c in active:
        agency = by_id.get(c.foiagov_id)
        if agency is None and c.abbreviation:
            key = c.abbreviation.casefold()
            candidates = stored_abbr.get(key, [])
            if comp_abbr.get(key) == 1 and len(candidates) == 1:
                agency = candidates[0]
        if agency is None:
            agency = by_name.get(c.name.casefold()) or by_name.get(c.display_name.casefold())
        if agency is not None and (
            agency.id in claimed or (agency.foiagov_id and agency.foiagov_id != c.foiagov_id)
        ):
            agency = None  # one row per component: never move another component's row
        is_new = agency is None
        if agency is None:
            agency = Agency(
                name=c.display_name[:255],
                abbreviation=c.abbreviation
                if c.abbreviation and len(c.abbreviation) <= 20
                else None,
                level=AgencyLevel.FEDERAL,
                jurisdiction_id="us",
                body_type="federal",
                typical_response_days=20,  # 5 U.S.C. 552(a)(6)(A)(i): 20 working days
                preferred_method=_preferred(c),
                **_contact(c),
            )
            session.add(agency)
            report.added.append(agency.name)
        changed: list[str] = []
        if not is_new:
            for name, value in _contact(c).items():
                stored = getattr(agency, name)
                if not value or stored == value or (stored and same_value(name, stored, value)):
                    continue
                if stored and not overwrite:
                    report.conflicts.append((agency.name, name, stored, value))
                    continue
                setattr(agency, name, value)
                changed.append(name)
            if overwrite and agency.preferred_method != _preferred(c):
                agency.preferred_method = _preferred(c)
                changed.append("preferred_method")
        if agency.id:
            claimed.add(agency.id)
        agency.foiagov_id = c.foiagov_id
        agency.parent_agency = c.parent_name
        agency.median_days_simple = c.median_days_simple
        agency.median_days_complex = c.median_days_complex
        agency.stats_year = c.stats_year
        agency.directory_synced_at = now.replace(tzinfo=None)
        if is_new:
            continue
        if changed:
            report.updated.append((agency.name, changed))
        else:
            report.unchanged += 1
    return report
