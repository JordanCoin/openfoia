"""Shared pieces for the open-data portal sources (:mod:`.ckan` and :mod:`.socrata`).

Both sources talk to hosts the user picked (or the small default set), never
to a host named in a response:

- :func:`parse_host` / :func:`parse_portal` check a portal name before it is
  used: HTTPS only, no port, no user name, no IP address, not a local-network
  name, and (for CKAN) at most a short path such as ``open.canada.ca/data``.
- :func:`get_json` sends one GET through ``egress_client`` (so Tor mode is
  used and fails closed), checks the target first with
  :func:`.base.check_download_target` (in direct mode every address the name
  resolves to must be public; over Tor nothing is resolved locally) and pins
  the connection with :func:`.base.public_only_connections`, never follows a
  redirect, stops reading over a size cap, and refuses a body that is not
  JSON (an HTML block page or CAPTCHA), so none of these read as "no results".
- :func:`line` / :func:`text` clean upstream strings before they are printed
  or stored (see :mod:`openfoia.termsafe`): portals are third-party servers and
  a hostile one can send terminal escapes or bidi overrides.

No network code runs at import time.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..net import EgressPolicy, TorUnavailableError, egress_client
from ..termsafe import safe_text
from .base import (
    AdapterRequestError,
    check_download_target,
    normalize_host,
    public_only_connections,
    validate_download_url,
)

#: The most portals one search may go to: a query goes to a small, known set.
MAX_PORTALS = 10
#: Bytes read from a successful response before giving up on it.
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
#: Bytes kept from an error response (enough for a message, never a whole page).
ERROR_BODY_BYTES = 64 * 1024

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,59}$")
_TAG = re.compile(r"<[^<>]{0,2000}>")
_API_SUFFIX = re.compile(r"(?:/api(?:/3(?:/action(?:/[a-z_]*)?)?)?)?/*$")


def line(value: Any, limit: int = 300) -> str:
    """One printable line from an upstream value: tags and control characters removed."""
    if value is None or isinstance(value, dict | list | bool):
        return ""
    raw = str(value)
    if "<" in raw or "&" in raw:
        # Unescape after stripping tags and before cleaning, so an ``&#27;``
        # entity cannot turn into a live escape character.
        raw = html.unescape(_TAG.sub(" ", raw))
    out = " ".join(safe_text(raw).split())
    out = out.replace("[", "(").replace("]", ")")  # never Rich markup
    return out if len(out) <= limit else out[: limit - 1] + "…"


def text(value: Any, limit: int = 20_000) -> str:
    """Multi-line upstream text (a description) with tags and control characters removed."""
    if value is None or isinstance(value, dict | list | bool):
        return ""
    raw = str(value)
    if "<" in raw or "&" in raw:
        raw = re.sub(r"(?i)<\s*(?:br|/p|/div|/li)\b[^<>]{0,200}>", "\n", raw)
        raw = html.unescape(_TAG.sub("", raw))
    out = safe_text(raw, multiline=True)
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", out).strip()
    return out if len(out) <= limit else out[:limit] + "\n[truncated by openfoia]"


def web_link(value: Any, limit: int = 2000) -> str:
    """*value* if it is an http(s) URL (shown or stored, never fetched here), else ''."""
    if not isinstance(value, str):
        return ""
    url = line(value.strip(), limit)
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or " " in url:
        return ""
    return url


def parse_host(value: Any) -> str:
    """A public host name from *value* (``data.ny.gov``, ``https://data.ny.gov``); ValueError.

    HTTPS only; no port, user name, path, query or IP address; never a
    local-network name (``localhost``, ``*.local``, ``*.internal``...). The
    DNS check (every address public) happens when a request is made, in
    :func:`get_json`.
    """
    host, path = _split(value)
    if path:
        raise ValueError(f"{line(value)!r}: give a host name only, without a path.")
    return host


def parse_portal(value: Any, aliases: dict[str, str] | None = None) -> str:
    """A CKAN portal as ``host`` or ``host/path`` (``open.canada.ca/data``); ValueError.

    Same checks as :func:`parse_host`, plus an optional path of up to three
    plain segments (no ``..``). A pasted API URL (``.../api/3/action/...``) is
    reduced to the portal. *aliases* maps a well-known name to the address its
    API really answers on (``data.gov.uk`` -> ``ckan.publishing.service.gov.uk``),
    so that no redirect has to be followed.
    """
    host, path = _split(value)
    key = f"{host}{path}"
    if aliases:
        key = aliases.get(key, key)
        if key != f"{host}{path}":
            _split(key)  # an alias is checked like anything else
    return key


def _split(value: Any) -> tuple[str, str]:
    raw = str(value or "").strip()
    shown = line(raw, 120)
    if not raw:
        raise ValueError("empty portal name")
    if any(ch.isspace() for ch in raw) or "\\" in raw:
        raise ValueError(f"{shown!r} is not a portal address.")
    if "://" in raw:
        scheme = raw.split("://", 1)[0].lower()
        if scheme != "https":
            raise ValueError(f"{shown!r}: only HTTPS portals are used (not {line(scheme)}).")
    else:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise ValueError(f"{shown!r} is not a portal address.") from None
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError(f"{shown!r}: a portal address cannot carry a user name.")
    if port not in (None, 443):
        raise ValueError(f"{shown!r}: portals are reached on the standard HTTPS port only.")
    if parts.query or parts.fragment:
        raise ValueError(f"{shown!r}: give the portal address without ?query or #fragment.")
    try:
        host = normalize_host(parts.hostname or "")
    except ValueError:
        raise ValueError(f"{shown!r} has no valid host name.") from None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"{shown!r}: use the portal's host name, not an IP address.")
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.match(label) for label in labels) or len(host) > 253:
        raise ValueError(f"{shown!r} is not a public host name.")
    if labels[-1].isdigit():
        raise ValueError(f"{shown!r} is not a public host name.")
    try:
        validate_download_url(f"https://{host}/")
    except ValueError:
        raise ValueError(f"{shown!r} is a local-network name, not a public portal.") from None
    path = _API_SUFFIX.sub("", parts.path or "")
    segments = [s for s in path.split("/") if s]
    if len(segments) > 3 or not all(_PATH_SEGMENT.match(s) and ".." not in s for s in segments):
        raise ValueError(f"{shown!r}: the portal path may only be a few plain words.")
    return host, "".join(f"/{s}" for s in segments)


def portal_host(portal: str) -> str:
    """The host part of a parsed portal (``open.canada.ca/data`` -> ``open.canada.ca``)."""
    return portal.split("/", 1)[0]


async def get_json(
    egress: EgressPolicy,
    url: str,
    params: dict[str, Any] | None,
    *,
    label: str,
    max_bytes: int | None = None,
    timeout: float = 30.0,
) -> tuple[int, Any]:
    """GET *url* and return ``(status, decoded JSON)``; raise AdapterRequestError otherwise.

    Raised, never returned as data: a target that fails the public-host check
    (nothing is sent), Tor not available (nothing is sent), a transport
    failure, any redirect (not followed), a body over *max_bytes*, and a body
    that is not JSON, such as an HTML error page, login page or CAPTCHA.
    The caller reads the status and the JSON (an API's own error message).
    """
    cap = MAX_RESPONSE_BYTES if max_bytes is None else max_bytes
    host = urlsplit(url).hostname or "?"
    try:
        await check_download_target(url, egress)
    except ValueError as exc:
        raise AdapterRequestError(
            f"Refusing to contact {label}: {line(exc)}. Nothing was sent."
        ) from None
    try:
        with public_only_connections(egress):
            async with (
                egress_client(egress, timeout=timeout, follow_redirects=False) as client,
                client.stream("GET", url, params=params) as resp,
            ):
                status = resp.status_code
                location = resp.headers.get("location") or ""
                content_type = resp.headers.get("content-type") or ""
                limit = cap if status < 400 else ERROR_BODY_BYTES
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        if status >= 400:
                            del body[limit:]
                            break
                        raise AdapterRequestError(
                            f"{label} response over the {cap:,}-byte cap; refusing to read it."
                        )
    except AdapterRequestError:
        raise
    except TorUnavailableError as exc:
        raise AdapterRequestError(f"{line(exc)} Nothing was sent.") from None
    except httpx.TimeoutException:
        raise AdapterRequestError(f"{label} did not answer in time ({host}).") from None
    except Exception as exc:
        raise AdapterRequestError(
            f"{label} request failed: {type(exc).__name__}: {line(exc, 200)}"
        ) from None
    if 300 <= status < 400:
        target = urlsplit(location).hostname if location else None
        where = f" to {line(target)}" if target else ""
        raise AdapterRequestError(
            f"{label} answered with a redirect (HTTP {status}){where}; not followed, so the "
            f"query only ever goes to {host}."
            + (
                f" If {line(target)} is the portal's new address, choose it instead."
                if target
                else ""
            )
        )
    try:
        data = json.loads(bytes(body))
    except ValueError:
        head = bytes(body[:512]).lstrip().lower()
        if head.startswith((b"<!doctype", b"<html", b"<")) or "html" in content_type.lower():
            what = "an HTML page (an error, login or bot-check page) instead of data"
        elif not body:
            what = "an empty body instead of data"
        else:
            what = "something that is not JSON"
        raise AdapterRequestError(
            f"{label} answered HTTP {status} with {what}. This is a failure, not an empty result."
        ) from None
    return status, data
