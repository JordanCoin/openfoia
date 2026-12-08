"""The ``web`` source: general web search through a SearXNG instance the user chooses.

SearXNG (https://docs.searxng.org) is an open-source meta-search engine: it
takes a query, asks search engines (Google, Bing, DuckDuckGo, Wikipedia and
others, as its operator set it up) and merges their answers. OpenFOIA talks
to one instance through its JSON API, so the engines never see the user's
address: they see the instance's. **The instance operator sees every query.**
That is why there is no default instance: OpenFOIA will not pick a third party
to receive every investigation's queries. The user sets one with
``OPENFOIA_SEARXNG_URL`` or ``"records": {"searxng_url": ...}`` in
config.json; without it the source is skipped and says how to set one up.

Where the instance is, and the egress route, decide what happens:

=============  ====================================  =================================
instance       direct mode                           Tor mode
=============  ====================================  =================================
public https   connect directly; the operator sees   through Tor; the operator sees a
               your IP                               Tor exit address
``.onion``     refused: only Tor can reach it, and   through Tor, inside the Tor
               a local lookup would leak the name    network (no exit)
this machine   connect over loopback; SearXNG        refused unless the user states
(localhost)    sends the query on from this          SearXNG itself uses Tor
               machine's address                     (``OPENFOIA_SEARXNG_USES_TOR``);
                                                     then loopback, directly
local network  connect directly                      refused: Tor cannot reach it
=============  ====================================  =================================

A SearXNG on this machine makes the outbound requests to the engines itself,
so OpenFOIA's Tor routing protects nothing unless SearXNG is configured to use
Tor (its ``outgoing: proxies`` setting). OpenFOIA cannot check that. In Tor
mode it therefore refuses a local instance until the user says so, connects to
it over loopback only (pinned: every address the name resolves to must be a
loopback address; Tor cannot reach this machine's own addresses), and the
warning says the engines see the query from the real IP if the statement is
wrong. Plain ``http://`` is refused for an instance on the internet: every
network hop, or the Tor exit, could read the queries.

The query is sent as a POST form, as SearXNG's own web interface does by
default, so it is not in the request URL and not in web-server access logs
that record URLs. The operator can still log it.

Honest failure. Public instances often turn the JSON format off (HTTP 403),
and their bot "limiter" refuses scripts (HTTP 429 "Too Many Requests", or a
302 redirect to the front page) and often Tor exits; some sit behind a
"security check" page served with HTTP 200. None of these is ever reported as
"no results": a non-JSON answer, an HTML page, a 3xx, 403 or 429 is an error
with a hint, and an empty result list while engines failed (CAPTCHA, timeout)
is an error too. OpenFOIA does not imitate a browser to get past a limiter.

Results are untrusted. Every string goes through ``clean_line`` (terminal
escapes and bidi overrides removed); only ``http``/``https`` result URLs are
kept, with no user name or password in them and the host in ASCII (punycode),
so a look-alike Unicode domain shows as ``xn--...``. Result URLs are never
fetched automatically. ``openfoia records fetch <url> -s web`` fetches one
when the user asks: through the same egress route, a size cap, HTML or text
only, and every hop checked (no local or private addresses; in direct mode the
connection is pinned to the public addresses that were checked; no ``.onion``
outside Tor). The page's text is stored in the database; the page is never
rendered.

Checked live on 2026-12-08, from a datacenter address through an HTTPS proxy,
direct (no Tor), with the headers this module sends (OpenFOIA's egress client,
``Accept: */*``; six public instances from https://searx.space, one GET each
with ``q`` and ``format=json``; this module sends the same fields as a POST
form, which SearXNG reads the same way, and adds ``Accept: application/json``):

- Five answered HTTP 429 with the body ``Too Many Requests`` (text/html): the
  SearXNG limiter's answer to a client without browser headers
  (``searx/botdetection``: no ``text/html`` in Accept, no Accept-Language).
- One answered HTTP 200 text/html, a "Security check" page from an anti-bot
  proxy in front of SearXNG, and one HTTP 504 with an empty body.
- No public instance returned JSON, so the JSON shape here is from SearXNG's
  source (``searx/webutils.py get_json_response``: ``query``, ``results``,
  ``answers``, ``corrections``, ``infoboxes``, ``suggestions``,
  ``unresponsive_engines`` as ``[engine, message]`` pairs; result fields from
  ``searx/result_types``: ``url``, ``title``, ``content``, ``engine``,
  ``engines``, ``category``, ``publishedDate`` as ISO 8601 or null) and its
  Search API documentation, which says an unset format "will return a 403
  Forbidden error". ``number_of_results`` is no longer sent by current
  SearXNG and is read only when present. The 403 page itself was not seen
  live (the limiter answered first).
- From the source: a ``!bang`` query makes SearXNG answer with a redirect to
  an outside site, and the limiter redirects browsers-by-User-Agent that lack
  ``Sec-Fetch-*`` headers to the front page. Redirects are never followed.

Not checked live: a successful JSON answer, Tor mode, ``.onion`` instances
and a SearXNG on this machine (no Tor and no local SearXNG here). Those paths
are tested with mocked transports only.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import ipaddress
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .. import net
from ..net import EgressMode, EgressPolicy, egress_client, public_addresses_only
from ..termsafe import safe_text
from . import base
from .base import (
    _LOCAL_NAMES,
    _LOCAL_SUFFIXES,
    _NUMERIC_LABEL,
    AdapterRequestError,
    RecordAdapter,
    RecordEntity,
    SearchResult,
    _inet_aton,
    _is_public_ip,
    normalize_host,
)
from .keyed_api import ERROR_BODY_BYTES, MAX_WAIT, clean_line, clean_text, no_markup, when

logger = logging.getLogger(__name__)

SOURCE = "web"
URL_ENV = "OPENFOIA_SEARXNG_URL"
USES_TOR_ENV = "OPENFOIA_SEARXNG_USES_TOR"
GUIDE = "docs/GUIDE.md, 'Web search'"

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_RESULTS = 100
MAX_URL = 2048
MAX_PAGE_BYTES = 10 * 1024 * 1024
MAX_PAGE_TEXT = 2_000_000
TIMEOUT = 30.0

HINT = f"A SearXNG you run yourself avoids this ({GUIDE})."

NO_INSTANCE_REASON = (
    f"no SearXNG instance set ({URL_ENV} or records.searxng_url in config.json; see {GUIDE})"
)
NO_INSTANCE_MESSAGE = (
    "Web search needs a SearXNG instance, and OpenFOIA does not pick one for you: whoever runs "
    "it sees every query. Run your own (docker run -p 127.0.0.1:8888:8080 searxng/searxng, "
    "then turn on the json format) and set OPENFOIA_SEARXNG_URL=http://127.0.0.1:8888, or set "
    f"it to an instance you trust that allows format=json. See {GUIDE}."
)
ONION_DIRECT_REASON = (
    "a .onion instance needs Tor, and looking it up directly would leak the name to your DNS "
    "resolver (use --egress tor or network.tor)"
)
LAN_TOR_REASON = (
    "{host} is on your local network, which Tor cannot reach; connecting directly would "
    "bypass Tor (use --egress direct)"
)
LOCAL_TOR_REASON = (
    "SearXNG on this machine sends the query to the engines from your real IP; OpenFOIA's Tor "
    f"route cannot cover that. Set {USES_TOR_ENV}=1 only once SearXNG itself uses Tor"
)
LOCAL_TOR_MESSAGE = (
    "Tor mode is on and the SearXNG instance is on this machine. SearXNG sends your query to "
    "Google, Bing and the rest itself, so OpenFOIA's Tor route protects nothing there: the "
    "engines would see the query from your real IP address. If SearXNG's outgoing proxy is set "
    "to Tor (outgoing: proxies: all://: socks5h://127.0.0.1:9050 in its settings.yml), set "
    f"{USES_TOR_ENV}=1 (or records.searxng_uses_tor: true) to say so; OpenFOIA cannot check it. "
    f"Or search with --egress direct, knowing the engines see this machine's address. See {GUIDE}."
)

_ONION = re.compile(r"^(?:[a-z0-9-]{1,63}\.)*[a-z2-7]{56}\.onion$")
_TITLE = re.compile(rb"<title[^>]*>(.{0,500}?)</title>", re.I | re.S)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


# ---------------------------------------------------------------------------
# The instance address (pure)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Instance:
    """A checked SearXNG base address."""

    url: str  # scheme://host[:port][/path], no trailing slash
    host: str  # lowercase ASCII (IDNA); an IPv6 literal without brackets
    kind: str  # "public", "onion", "loopback" (this machine) or "lan" (local network)
    scheme: str

    @property
    def search_url(self) -> str:
        return self.url + "/search"


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip: Any = ipaddress.ip_address(host)
    except ValueError:
        ip = _inet_aton(host)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def classify_host(host: str) -> str:
    """'onion', 'loopback', 'lan' or 'public' for a normalized host. ValueError for a bad onion."""
    if host.endswith(".onion"):
        if not _ONION.match(host):
            raise ValueError(
                f"{host} is not a v3 onion address (56 letters and digits before .onion)"
            )
        return "onion"
    if host in _LOCAL_NAMES or host.endswith(".localhost"):
        return "loopback"
    ip = _ip(host)
    if ip is not None:
        if ip.is_loopback:
            return "loopback"
        return "public" if _is_public_ip(ip) else "lan"
    if _NUMERIC_LABEL.match(host.rsplit(".", 1)[-1]):
        # Not an address, not a name: resolvers disagree on what it means, so do not guess.
        raise ValueError(f"{host} is an ambiguous numeric host")
    if host.endswith(_LOCAL_SUFFIXES) or "." not in host:
        return "lan"
    return "public"


def parse_instance(raw: Any) -> Instance:
    """Check a SearXNG address from the user's config. Raises ValueError saying what is wrong."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("it is empty")
    if safe_text(text) != text or any(c.isspace() for c in text):
        raise ValueError("it contains spaces or control characters")
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(
            "give the full address, starting https:// (http:// only for an instance on this "
            "machine, your local network or a .onion)"
        )
    if "@" in parts.netloc:
        raise ValueError("a user name or password in the address is not supported")
    if parts.query or parts.fragment:
        raise ValueError("give the instance's address without ?query or #fragment")
    try:
        host = normalize_host(parts.hostname or "")
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"the host or port is not valid ({exc})") from None
    kind = classify_host(host)
    if scheme == "http" and kind == "public":
        raise ValueError(
            f"plain http:// to {host} would let every network hop (and a Tor exit) read your "
            "queries; use https://, a .onion address, or an instance on this machine"
        )
    path = parts.path.rstrip("/")
    if path.endswith("/search"):
        path = path[: -len("/search")]
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    return Instance(url=f"{scheme}://{netloc}{path}", host=host, kind=kind, scheme=scheme)


def loopback_addresses(host: str) -> list[str]:
    """*host*'s addresses if every one is a loopback address; ValueError otherwise.

    The resolver for :func:`openfoia.net.public_addresses_only` when the
    instance is on this machine: the connection goes only to an address from
    this answer, so a name that resolves elsewhere is never connected to.
    """
    name = host.strip("[]")
    literal = _ip(name)
    if literal is not None:
        if not literal.is_loopback:
            raise ValueError(f"{host} is not a loopback address")
        return [name]
    try:
        infos = base._getaddrinfo(name, None)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{host} does not resolve ({exc})") from None
    addresses: list[str] = []
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        ip = _ip(raw)
        if ip is None or not ip.is_loopback:
            raise ValueError(f"{host} resolves to {raw}, which is not on this machine")
        if raw not in addresses:
            addresses.append(raw)
    if not addresses:
        raise ValueError(f"{host} does not resolve")
    return addresses


def _instance_settings() -> tuple[str | None, bool]:
    from .. import config as config_mod  # lazy: config imports db

    records = getattr(config_mod.load_config(), "records", None)
    url = getattr(records, "searxng_url", None)
    return (url if isinstance(url, str) else None), getattr(records, "searxng_uses_tor", False)


# ---------------------------------------------------------------------------
# Result URLs (untrusted, from the instance and the pages it found)
# ---------------------------------------------------------------------------


def clean_result_url(value: Any) -> str | None:
    """An http(s) URL safe to print, with an ASCII host; None for anything else.

    Refused, not repaired: other schemes (``javascript:``, ``data:``,
    ``file:``), control or bidi characters, spaces, a user name or password
    (``https://bank.example@evil.example/``), and URLs over MAX_URL.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > MAX_URL or safe_text(text) != text:
        return None
    if any(c.isspace() for c in text):
        return None
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or "@" in parts.netloc:
            return None
        host = normalize_host(parts.hostname or "")
        port = parts.port
    except ValueError:
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    return urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def check_result_url(url: Any, egress: EgressPolicy | None) -> str:
    """The cleaned *url* if it may be fetched on *egress*; ValueError saying why not.

    A result URL comes from a stranger's page. It must not reach into this
    machine or your network (a local name, a private or loopback address), and
    a ``.onion`` URL is fetched only over Tor: looked up directly, the name
    would go to your DNS resolver. In direct mode the fetch is also pinned to
    the public addresses a hostname resolves to (see :func:`fetch_page`).
    """
    cleaned = clean_result_url(url)
    if cleaned is None:
        raise ValueError(
            f"Not a web address OpenFOIA will fetch: {clean_line(url, 120)!r} (http or https "
            "only, no user name or password, no spaces or control characters)."
        )
    host = urlsplit(cleaned).hostname or ""
    kind = classify_host(host)
    if kind in ("loopback", "lan"):
        raise ValueError(
            f"Refusing {clean_line(cleaned, 120)!r}: {host} is this machine or your local "
            "network, and a web search result must not reach into either."
        )
    if kind == "onion" and not (egress and egress.is_tor):
        raise ValueError(f"Refusing {clean_line(cleaned, 120)!r}: {ONION_DIRECT_REASON}.")
    return cleaned


def request_number(url: str) -> str:
    """The stored request number for a fetched page: ``WEB-`` and 32 hex digits of its URL."""
    return "WEB-" + hashlib.sha256(url.encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Response reading and mapping
# ---------------------------------------------------------------------------


@dataclass
class _Answer:
    status: int
    body: bytes
    retry_after: float | None
    content_type: str
    location: str | None


async def _read(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> _Answer:
    """One request; a success body over MAX_RESPONSE_BYTES is refused, an error body cut short."""
    async with client.stream(method, url, **kwargs) as resp:
        cap = MAX_RESPONSE_BYTES if resp.status_code < 400 else ERROR_BODY_BYTES
        body = bytearray()
        async for chunk in resp.aiter_bytes():
            body += chunk
            if len(body) > cap:
                if resp.status_code >= 400:
                    del body[cap:]
                    break
                raise AdapterRequestError(
                    f"the SearXNG answer is over {MAX_RESPONSE_BYTES // (1024 * 1024)} MB; "
                    "refusing to read it."
                )
        return _Answer(
            resp.status_code,
            bytes(body),
            net._retry_after(resp),
            resp.headers.get("content-type", ""),
            resp.headers.get("location"),
        )


def _looks_like_html(answer: _Answer) -> bool:
    head = answer.body.lstrip()[:15].lower()
    return "html" in answer.content_type.lower() or head.startswith((b"<!doctype", b"<html", b"<"))


def _page_title(body: bytes) -> str:
    m = _TITLE.search(body[:65536])
    if not m:
        return ""
    return no_markup(clean_line(html.unescape(m.group(1).decode("utf-8", "replace")), 100))


def _body_text(body: bytes) -> str:
    """A short, printable description of an error body: a JSON error, a page title or text."""
    with contextlib.suppress(ValueError):
        data = json.loads(body)
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            return no_markup(clean_line(data["error"], 160))
    title = _page_title(body)
    if title:
        return f"page titled {title!r}"
    text = re.sub(rb"<[^<>]{0,200}>", b" ", body[:2000]).decode("utf-8", "replace")
    return no_markup(clean_line(text, 120))


def _describe(body: bytes) -> str:
    text = _body_text(body)
    return f" ({text})" if text else ""


def status_error(answer: _Answer, instance: Instance) -> str | None:
    """Why a non-200 answer is a failure, with a hint; None for 200."""
    status, host = answer.status, instance.host
    if status == 200:
        return None
    # The facts first: `openfoia search` keeps the first 200 characters of a reason.
    if 300 <= status < 400:
        where = clean_line(urlsplit(answer.location or "").hostname or "the same site", 60)
        return (
            f"{host} redirected (HTTP {status} to {where}); not followed, so the query went "
            "nowhere else. Bot limiters redirect scripts; a '!bang' query redirects to an "
            f"outside site. {HINT}"
        )
    if status == 403:
        return (
            f"{host} refused (HTTP 403{_describe(answer.body)}): format=json is off there, or "
            f"this client is blocked. {HINT}"
        )
    if status == 429:
        later = ""
        if answer.retry_after is not None:
            now = datetime.now(UTC).timestamp()
            later = f" It asked to wait until {when(now + answer.retry_after, now)}."
        return (
            f"{host} rate-limited or blocked this client (HTTP 429{_describe(answer.body)}): "
            f"bot limiters refuse scripts, and often Tor exits.{later} {HINT}"
        )
    if status == 404:
        return (
            f"{host} has no SearXNG search page at {clean_line(instance.search_url, 120)} (HTTP "
            f"404). Check {URL_ENV} or records.searxng_url."
        )
    if status in (400, 500):
        detail = _describe(answer.body)
        return f"SearXNG at {host} reported an error (HTTP {status}{detail})."
    if status >= 500:
        return (
            f"{host} is not answering searches (HTTP {status}{_describe(answer.body)}). It may "
            "be down or overloaded; try again later."
        )
    return f"{host} answered HTTP {status}{_describe(answer.body)}. {HINT}"


def _date(value: Any) -> str | None:
    return value[:10] if isinstance(value, str) and _DATE.match(value) else None


def _engines(result: dict[str, Any]) -> list[str]:
    raw = result.get("engines")
    names = raw if isinstance(raw, list) else [result.get("engine")]
    cleaned = [clean_line(n, 40) for n in names if isinstance(n, str)]
    return sorted({n for n in cleaned if n})[:10]


def _unresponsive(data: dict[str, Any]) -> list[str]:
    out = []
    for item in data.get("unresponsive_engines") or []:
        if isinstance(item, list | tuple) and item:
            name = clean_line(item[0], 40)
            why = clean_line(item[1], 80) if len(item) > 1 else ""
            if name:
                out.append(f"{name} ({why})" if why else name)
    return out[:20]


def map_results(data: dict[str, Any], instance: Instance) -> tuple[list[RecordEntity], int]:
    """RecordEntities for SearXNG's ``results``; also how many were dropped (unusable URL)."""
    entities: list[RecordEntity] = []
    dropped = 0
    for hit in (data.get("results") or [])[:MAX_RESULTS]:
        if not isinstance(hit, dict):
            dropped += 1
            continue
        url = clean_result_url(hit.get("url"))
        if url is None:
            dropped += 1
            continue
        host = urlsplit(url).hostname or ""
        engines = _engines(hit)
        entities.append(
            RecordEntity(
                entity_type="WEB_PAGE",
                name=clean_line(hit.get("title"), 300) or host,
                source=SOURCE,
                source_url=url,
                identifiers={},
                extra_data={
                    "snippet": clean_line(hit.get("content"), 500),
                    "engines": engines,
                    "date": _date(hit.get("publishedDate")),
                    "host": host,
                    "category": clean_line(hit.get("category"), 40) or None,
                    "instance": instance.host,
                },
            )
        )
    return entities, dropped


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class WebSearchAdapter(RecordAdapter):
    """Search the web through the user's SearXNG instance."""

    source_name = SOURCE

    def __init__(
        self,
        instance_url: str | None = None,
        *,
        uses_tor: bool | None = None,
        egress: EgressPolicy | None = None,
    ) -> None:
        super().__init__(egress=egress)
        if instance_url is None or uses_tor is None:
            configured_url, configured_tor = _instance_settings()
            instance_url = configured_url if instance_url is None else instance_url
            uses_tor = configured_tor if uses_tor is None else uses_tor
        self._raw = (instance_url or "").strip() or None
        self._uses_tor = uses_tor is True
        self.instance: Instance | None = None
        self._invalid: str | None = None
        if self._raw:
            try:
                self.instance = parse_instance(self._raw)
            except ValueError as exc:
                self._invalid = str(exc)

    # -- what will happen, said before anything is sent ---------------------

    @property
    def _tor(self) -> bool:
        return self._egress.is_tor

    def unavailable_reason(self) -> str | None:
        if not self._raw:
            return NO_INSTANCE_REASON
        if self._invalid or self.instance is None:
            return f"the SearXNG address in {URL_ENV}/records.searxng_url: {self._invalid}"
        kind = self.instance.kind
        if kind == "onion" and not self._tor:
            return ONION_DIRECT_REASON
        if kind == "lan" and self._tor:
            return LAN_TOR_REASON.format(host=self.instance.host)
        if kind == "loopback" and self._tor and not self._uses_tor:
            return LOCAL_TOR_REASON
        return None

    def unavailable_message(self) -> str:
        """The longer explanation the CLI prints when it stops before sending."""
        reason = self.unavailable_reason() or ""
        if not self._raw:
            return NO_INSTANCE_MESSAGE
        if reason == LOCAL_TOR_REASON:
            return LOCAL_TOR_MESSAGE
        return f"Web search is not available: {reason}."

    @property
    def search_notice(self) -> str | None:
        """What sending the query reveals, and to whom: printed before anything is sent."""
        inst = self.instance
        if inst is None:
            return None
        host = inst.host
        onward = (
            "It passes the query on to search engines (Google, Bing and others, as the "
            "instance is set up), which see the query and the instance's address"
        )
        if inst.kind == "onion":
            return (
                f"sends the query to the SearXNG onion service {host}. The connection stays "
                f"inside Tor, so its operator sees the query but not your IP address. {onward}."
            )
        if inst.kind == "loopback":
            if self._tor:
                return (
                    f"connects to SearXNG on this machine ({host}) directly: Tor cannot reach "
                    "this machine's own addresses. SearXNG sends the query on to search engines "
                    f"itself. That goes through Tor only if SearXNG's outgoing proxy is Tor, as "
                    f"{USES_TOR_ENV} says; OpenFOIA cannot check this, and if it is not, the "
                    "engines see the query from your real IP address."
                )
            return (
                f"sends the query to SearXNG on this machine ({host}). SearXNG then sends it to "
                "search engines (Google, Bing and others) itself, from this machine's IP address "
                "unless SearXNG is set to use a proxy or Tor (its settings, not OpenFOIA's)."
            )
        if inst.kind == "lan":
            plain = ", unencrypted (http)" if inst.scheme == "http" else ""
            return (
                f"sends the query to the SearXNG instance at {host} on your local network{plain}. "
                "SearXNG sends it to search engines from its own network's IP address unless it "
                "is set to use a proxy or Tor."
            )
        who = "a Tor exit address, not yours" if self._tor else "your IP address"
        return (
            f"sends the query to the SearXNG instance at {host}, which you configured. Its "
            f"operator sees the query and {who}, and can keep them. {onward}, not yours."
        )

    @property
    def egress_label(self) -> str | None:
        """Row provenance for a local instance: OpenFOIA's hop is loopback, not Tor or direct."""
        return "loopback" if self.instance and self.instance.kind == "loopback" else None

    @property
    def route_caveat(self) -> str | None:
        if self.instance and self.instance.kind == "loopback":
            return "web: SearXNG on this machine chooses its own route to the engines"
        return None

    # -- sending ------------------------------------------------------------

    def _client(self) -> tuple[httpx.AsyncClient, contextlib.AbstractContextManager]:
        """The client for the instance, and the connection pin to hold while using it."""
        assert self.instance is not None
        # Each attempt is counted and retried here, not by the transport: the search is
        # a POST, and a 429 without Retry-After must not be retried at all.
        policy = replace(self._egress, max_attempts=1)
        if self.instance.kind == "loopback":
            # Loopback only, both modes: no proxy from the environment, no Tor (which
            # cannot reach this machine), and every address the name resolves to must be
            # on this machine (public_addresses_only with a loopback resolver).
            direct = replace(policy, mode=EgressMode.DIRECT)
            client = egress_client(direct, timeout=TIMEOUT, follow_redirects=False, trust_env=False)
            return client, public_addresses_only(loopback_addresses)
        client = egress_client(policy, timeout=TIMEOUT, follow_redirects=False)
        return client, contextlib.nullcontext()

    async def _post(self, form: dict[str, Any]) -> _Answer:
        """POST the search form; retry connection failures and 503 (idempotent), honour 429."""
        assert self.instance is not None
        attempts = max(1, self._egress.max_attempts)
        headers = {"Accept": "application/json"}
        waited_429 = False
        client, pin = self._client()
        with pin:
            async with client:
                attempt = 0
                while True:
                    attempt += 1
                    try:
                        answer = await _read(
                            client, "POST", self.instance.search_url, data=form, headers=headers
                        )
                    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
                        if attempt >= attempts:
                            raise
                        await net._sleep(net._backoff(attempt))
                        continue
                    delay: float | None = None
                    if answer.status == 503 and attempt < attempts:
                        delay = answer.retry_after
                        delay = net._backoff(attempt) if delay is None else delay
                    elif answer.status == 429 and not waited_429 and attempt < attempts:
                        # As keyed_api does: wait once for a short Retry-After. Without one,
                        # a 429 is SearXNG's bot limiter, and asking again only feeds it.
                        delay = answer.retry_after
                        waited_429 = delay is not None
                    if delay is None or delay > MAX_WAIT:
                        return answer
                    logger.info("SearXNG HTTP %d; waiting %.0fs", answer.status, delay)
                    await net._sleep(delay)

    async def search(
        self, query: str, page: int = 1, page_size: int | None = None, **kwargs: Any
    ) -> SearchResult:
        """One page of results from the instance (one request; SearXNG sets the page size)."""
        reason = self.unavailable_reason()
        if reason:
            return self._failed(query, f"not sent: {reason}", page=page)
        if not (query or "").strip():
            return self._failed(query, "Give a search term.", page=page)
        assert self.instance is not None
        host = self.instance.host
        form = {"q": query, "format": "json", "pageno": max(1, int(page or 1))}
        try:
            answer = await self._post(form)
        except AdapterRequestError as exc:
            return self._failed(query, f"{host}: {exc}", page=page)
        except Exception as exc:  # transport, SOCKS or TLS failure: an error, never "no results"
            detail = no_markup(clean_line(str(exc) or type(exc).__name__, 200))
            hint = (
                " Onion services can take a while to reach; try again."
                if self.instance.kind == "onion"
                else ""
            )
            return self._failed(
                query,
                f"could not reach SearXNG at {host}: {type(exc).__name__}: {detail}.{hint}",
                page=page,
            )

        problem = status_error(answer, self.instance)
        if problem:
            return self._failed(query, problem, page=page)
        try:
            data = json.loads(answer.body)
        except ValueError:
            data = None
        if data is None:
            if _looks_like_html(answer):
                title = _page_title(answer.body)
                named = f" titled {title!r}" if title else ""
                return self._failed(
                    query,
                    f"{host} sent a web page{named}, not JSON (a CAPTCHA or bot check, or "
                    f"format=json is off); this is not 'no results'. {HINT}",
                    page=page,
                )
            return self._failed(
                query, f"{host} did not answer with JSON; is it a SearXNG instance? {HINT}"
            )
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            if isinstance(data, dict) and isinstance(data.get("error"), str):
                return self._failed(
                    query, f"SearXNG at {host}: {no_markup(clean_line(data['error'], 200))}"
                )
            return self._failed(
                query, f"{host} answered JSON without a result list; is it a SearXNG instance?"
            )

        entities, dropped = map_results(data, self.instance)
        failed = _unresponsive(data)
        raw: dict[str, Any] = {
            "instance": host,
            "unresponsive_engines": failed,
            "dropped_results": dropped,
        }
        if not entities and failed:
            return self._failed(
                query,
                f"{host} found nothing, but these engines did not answer: {', '.join(failed)}. "
                "An empty answer with failed engines is not a clean 'nothing found'.",
                page=page,
                raw_response=raw,
            )
        if failed:
            raw["partial_failure"] = "engines that did not answer: " + ", ".join(failed)
        reported = data.get("number_of_results")
        total = len(entities)
        if isinstance(reported, int) and not isinstance(reported, bool) and reported > total:
            total = reported
        return SearchResult(
            source=SOURCE,
            query=query,
            total_results=total,
            entities=entities,
            page=page,
            per_page=len(entities),
            raw_response=raw,
        )

    # -- fetching one result, when the user asks ----------------------------

    async def fetch(self, identifier: str, **kwargs: Any) -> RecordEntity | None:
        return await fetch_page(identifier, self._egress)

    async def pull_text(
        self, identifier: str, case_id: str | None = None
    ) -> tuple[str | None, str | None]:
        return await pull_page(identifier, self._egress, case_id=case_id)


async def fetch_page(url: str, egress: EgressPolicy | None) -> RecordEntity:
    """Fetch one web page the user chose, as a RecordEntity with its text. Raises on failure.

    The URL is checked with :func:`check_result_url`, and so is every redirect
    hop before it is requested. In direct mode the connections are pinned to
    public addresses (records.base.public_only_connections). The body is
    capped at MAX_PAGE_BYTES and must be HTML or text. Nothing on the page is
    loaded or run: only its text is kept.
    """
    from ..pipeline.web import fetch_url_checked  # lazy: pipeline imports

    policy = egress or EgressPolicy()
    target = check_result_url(url, policy)
    with base.public_only_connections(policy):
        page = await fetch_url_checked(
            target,
            egress=policy,
            check_url=lambda u: check_result_url(u, policy),
            max_bytes=MAX_PAGE_BYTES,
            allowed_types=_PAGE_TYPES,
        )
    final = clean_result_url(page.final_url) or target
    title = clean_line(page.title, 300) or (urlsplit(target).hostname or target)
    route = "Tor" if policy.is_tor else "direct"
    lines = [
        "Web page fetched by OpenFOIA",
        f"Title: {title}",
        f"URL: {target}",
    ]
    if final != target:
        lines.append(f"Final URL after redirects: {final}")
    lines += [
        f"Fetched: {page.fetched_at} (route: {route})",
        "",
        clean_text(page.text, MAX_PAGE_TEXT),
    ]
    full_text = "\n".join(lines) + "\n"
    return RecordEntity(
        entity_type="WEB_PAGE",
        name=title,
        source=SOURCE,
        source_url=target,
        identifiers={"url": target},
        extra_data={
            "full_text": full_text,
            "text_length": len(full_text),
            "final_url": final,
            "fetched_at": page.fetched_at,
            "egress": route.lower(),
        },
    )


async def pull_page(
    url: str, egress: EgressPolicy | None, *, case_id: str | None = None
) -> tuple[str | None, str | None]:
    """Fetch *url* and store its text as a local Document (``WEB-<hash>``) in the active case."""
    from .store import store_text_document  # lazy: imports the ORM

    entity = await fetch_page(url, egress)
    number = request_number(entity.source_url or url)
    return store_text_document(
        entity,
        request_number=number,
        filename=f"{number.lower()}.txt",
        body=f"Web page fetched from {entity.source_url} ({entity.extra_data['egress']}).",
        case_id=case_id,
    )
