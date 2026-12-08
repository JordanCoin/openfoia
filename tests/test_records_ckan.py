"""CKAN portals adapter: portal choice, parsing, errors, hostile data, routing, CLI warnings.

All HTTP goes through a mocked transport behind the real egress_client; nothing
touches the network. Fixtures are live responses captured on 2026-12-08 and
trimmed (tests/fixtures/ckan.json).
"""

from __future__ import annotations

import asyncio
import copy
import csv
import json
import socket
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from openfoia.cli import app
from openfoia.net import EgressMode, EgressPolicy, egress_client
from openfoia.records import base, get_adapter, portal_api
from openfoia.records.base import AdapterRequestError
from openfoia.records.ckan import CKANAdapter, canonical_id, parse_identifier

runner = CliRunner()
FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "ckan.json").read_text())
TOR = EgressPolicy(mode=EgressMode.TOR)
UK = "ckan.publishing.service.gov.uk"
CA = "open.canada.ca/data"
IE_ID = "data.gov.ie:procurement-of-hot-school-meals"


def fx(name):
    return copy.deepcopy(FIXTURES[name])


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFOIA_DATA_DIR", str(tmp_path / "data"))
    for var in ("OPENFOIA_CKAN_PORTALS", "OPENFOIA_TOR"):
        monkeypatch.delenv(var, raising=False)


def serve(monkeypatch, responder):
    """Route portal_api's egress_client to *responder*; returns (requests, policies) sent."""
    sent: list[httpx.Request] = []
    policies: list[EgressPolicy | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return responder(request)

    def fake_egress_client(policy=None, *, timeout=15.0, isolation_token=None, **kw):
        policies.append(policy)
        # Same policy otherwise; DIRECT so the mock transport is used.
        direct = replace(policy, mode=EgressMode.DIRECT) if policy else None
        return egress_client(direct, timeout=timeout, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(portal_api, "egress_client", fake_egress_client)
    return sent, policies


def routes(table):
    """Respond by (host, path); a missing route is a CKAN 404."""

    def responder(request):
        item = table.get((request.url.host, request.url.path))
        if item is None:
            return httpx.Response(
                404, json={"success": False, "error": {"__type": "Not Found Error"}}
            )
        return item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)

    return responder


SEARCH_ROUTES = {
    (UK, "/api/3/action/package_search"): FIXTURES["search_uk"],
    ("open.canada.ca", "/data/api/3/action/package_search"): FIXTURES["search_canada"],
}


# ---------------------------------------------------------------------------
# Portal choice
# ---------------------------------------------------------------------------


def test_default_portals_are_small_and_known_names_map_to_their_api_host():
    adapter = CKANAdapter()
    assert adapter.portals == ["data.humdata.org", "open.africa", UK]
    assert adapter.search_hosts() == ["data.humdata.org", "open.africa", UK]
    assert CKANAdapter(portals=["open.canada.ca", "data.gov.au"]).portals == [
        CA,
        "data.gov.au/data",
    ]
    pasted = "https://data.gov.ie/api/3/action/package_search?"
    assert CKANAdapter(portals=[pasted.rstrip("?")]).portals == ["data.gov.ie"]


def test_portals_come_from_config_and_env(monkeypatch, tmp_path):
    cfg = tmp_path / "data" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"records": {"ckan_portals": ["data.gov.ie"]}}))
    assert get_adapter("ckan").portals == ["data.gov.ie"]
    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "open.africa, data.humdata.org")
    assert get_adapter("ckan").portals == ["open.africa", "data.humdata.org"]
    assert get_adapter("ckan", portals=["data.gov.uk"]).portals == [UK]
    cfg.write_text(json.dumps({"records": {"ckan_portals": []}}))
    monkeypatch.delenv("OPENFOIA_CKAN_PORTALS")
    assert "no CKAN portals chosen" in get_adapter("ckan").unavailable_reason()


def test_portal_choice_is_refused_for_other_sources():
    with pytest.raises(ValueError, match="no portal choice"):
        get_adapter("sec", portals=["data.gov.ie"])
    r = runner.invoke(app, ["records", "search", "x", "-s", "sec", "--portal", "data.gov.ie"])
    assert r.exit_code == 1 and "--portal is only supported" in r.output


def test_too_many_portals_is_refused():
    adapter = CKANAdapter(portals=[f"portal{i}.example.org" for i in range(11)])
    assert "at most 10" in adapter.unavailable_reason()


BAD_PORTALS = [
    "localhost",
    "http://data.gov.ie",
    "ftp://data.gov.ie",
    "10.0.0.1",
    "127.1",
    "[::1]",
    "router.local",
    "metadata.internal",
    "data.gov.ie:8080",
    "user@data.gov.ie",
    "data.gov.ie/../../etc",
    "data.gov.ie?x=1",
    "evil\x1b[2J.example.org",
]


@pytest.mark.parametrize("bad", BAD_PORTALS)
def test_bad_portal_is_refused_before_anything_is_sent(monkeypatch, bad):
    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))
    adapter = CKANAdapter(portals=[bad, "data.gov.ie"])
    assert adapter.unavailable_reason()
    result = asyncio.run(adapter.search("procurement"))
    assert result.error and result.entities == []

    r = runner.invoke(app, ["records", "search", "procurement", "-s", "ckan", "--portal", bad])
    assert r.exit_code == 1, r.output
    assert "Sending" not in r.output and "\x1b" not in r.output
    assert sent == []


def test_empty_portal_option_is_refused(monkeypatch):
    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))
    r = runner.invoke(app, ["records", "search", "x", "-s", "ckan", "--portal", " , "])
    assert r.exit_code == 1 and "needs a portal host name" in r.output and sent == []


def test_bad_configured_portal_is_skipped_by_openfoia_search(monkeypatch):
    from openfoia.search import plan_search

    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "localhost")
    plan = plan_search("Acme", ["ckan"], policy=EgressPolicy())
    assert plan.adapters == {} and "bad CKAN portal" in plan.skipped["ckan"]


def test_portal_resolving_to_a_private_address_is_refused_before_sending(monkeypatch):
    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))

    def private(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 0))]

    monkeypatch.setattr(base, "_getaddrinfo", private)
    result = asyncio.run(CKANAdapter(portals=["data.gov.uk"]).search("procurement"))
    assert "Refusing to contact" in result.error and "Nothing was sent" in result.error
    assert sent == []


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def test_search_queries_each_portal_and_interleaves_results(monkeypatch):
    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))
    adapter = CKANAdapter(portals=["data.gov.uk", "open.canada.ca"])
    result = asyncio.run(adapter.search("procurement", page=2, page_size=2))

    assert result.error is None
    assert sorted(str(r.url).split("?")[0] for r in sent) == [
        f"https://{UK}/api/3/action/package_search",
        "https://open.canada.ca/data/api/3/action/package_search",
    ]
    assert all(dict(r.url.params) == {"q": "procurement", "rows": "2", "start": "2"} for r in sent)
    assert result.total_results == 533 + 424
    ids = [next(iter(e.identifiers.values())) for e in result.entities]
    assert ids[:2] == [f"{UK}:procurement", f"{CA}:b50ee7ee-2bda-4b66-a1ef-7c4d1332da1f"]
    assert len(ids) == 4
    uk = result.entities[0]
    assert uk.source == "ckan" and uk.entity_type == "DATASET"
    assert uk.name == "Procurement"
    assert uk.source_url == f"https://{UK}/dataset/procurement"
    assert uk.extra_data["publisher"] == "Data Mill North"
    assert uk.extra_data["date"] == "2026-09-25"
    assert "<" not in uk.extra_data["snippet"]  # data.gov.uk notes are HTML
    assert "Invitations to tender" in uk.extra_data["snippet"]
    ca = result.entities[1]
    assert ca.extra_data["license"] == "Open Government Licence - Canada"
    assert ca.identifiers["ckan_id"].startswith("open.canada.ca/data:")
    assert result.raw_response["portals"][UK] == {"count": 533, "returned": 2}


def test_openfoia_search_rows_carry_provenance(monkeypatch):
    from openfoia.search import plan_search, run_search

    serve(monkeypatch, routes(SEARCH_ROUTES))
    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "data.gov.uk,open.canada.ca")
    plan = plan_search("procurement", ["ckan"], policy=EgressPolicy())
    assert plan.hosts == {"ckan": [UK, "open.canada.ca"]}
    report = asyncio.run(run_search(plan, limit=3, allow_network=True, log_to_case=False))
    assert report.statuses[0].status == "ok" and report.statuses[0].total == 957
    row = report.rows[0]
    assert set(row) >= {
        "source",
        "title",
        "url",
        "snippet",
        "retrieved_at",
        "egress",
        "id",
        "date",
        "type",
    }
    assert row["source"] == "ckan" and row["egress"] == "direct" and row["type"] == "DATASET"
    assert row["id"] == f"{UK}:procurement" and row["url"].startswith("https://")
    assert len(report.rows) == 3


def test_filters_other_sources_take_are_refused_not_ignored(monkeypatch):
    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))
    result = asyncio.run(CKANAdapter(portals=["data.gov.uk"]).search("x", jurisdiction="gb"))
    assert "does not filter by jurisdiction" in result.error and sent == []


def test_rows_are_capped_per_portal(monkeypatch):
    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))
    asyncio.run(CKANAdapter(portals=["data.gov.uk"]).search("x", page_size=5000))
    assert sent[0].url.params["rows"] == "50"


# ---------------------------------------------------------------------------
# Errors are never "no results"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response, message",
    [
        (lambda: httpx.Response(409, json=fx("validation_409")), "HTTP 409: Validation Error"),
        (lambda: httpx.Response(500, json={"success": False}), "HTTP 500"),
        (lambda: httpx.Response(404, json={"detail": {}, "message": "Not Found"}), "not run CKAN"),
        (lambda: httpx.Response(200, json={"success": False, "error": "x"}), "HTTP 200"),
        (lambda: httpx.Response(200, json={"success": True, "result": {"count": 1}}), "unexpected"),
        (lambda: httpx.Response(200, json=[1, 2]), "not a CKAN response"),
        (lambda: httpx.Response(429, json={}), "rate limiting"),
    ],
)
def test_api_error_is_not_empty_results(monkeypatch, response, message):
    serve(monkeypatch, lambda r: response())
    result = asyncio.run(CKANAdapter(portals=["data.gov.ie"]).search("x"))
    assert result.error and message in result.error, result.error
    assert result.entities == [] and result.total_results == 0


def test_html_page_is_not_empty_results(monkeypatch):
    page = b"<!DOCTYPE html><html><title>Just a moment...</title><body>captcha</body></html>"
    serve(
        monkeypatch,
        lambda r: httpx.Response(200, content=page, headers={"content-type": "text/html"}),
    )
    result = asyncio.run(CKANAdapter(portals=["data.gov.ie"]).search("x"))
    assert "HTML page" in result.error and "not an empty result" in result.error

    serve(monkeypatch, lambda r: httpx.Response(503, content=page))
    assert (
        "HTTP 503 with an HTML page"
        in asyncio.run(CKANAdapter(portals=["data.gov.ie"]).search("x")).error
    )

    serve(monkeypatch, lambda r: httpx.Response(200, content=b""))
    assert "empty body" in asyncio.run(CKANAdapter(portals=["data.gov.ie"]).search("x")).error


def test_cli_distinguishes_api_error_from_no_results(monkeypatch):
    serve(monkeypatch, lambda r: httpx.Response(200, content=b"<html>blocked</html>"))
    r = runner.invoke(app, ["records", "search", "x", "-s", "ckan", "--portal", "data.gov.ie"])
    assert r.exit_code == 1 and "HTML page" in r.output and "No results found" not in r.output

    empty = {"success": True, "result": {"count": 0, "results": []}}
    serve(monkeypatch, lambda r: httpx.Response(200, json=empty))
    r = runner.invoke(app, ["records", "search", "x", "-s", "ckan", "--portal", "data.gov.ie"])
    assert r.exit_code == 0 and "No results found" in r.output


def test_one_failing_portal_does_not_hide_the_others(monkeypatch):
    table = dict(SEARCH_ROUTES)
    table[("open.canada.ca", "/data/api/3/action/package_search")] = httpx.Response(
        502, content=b"<html>Bad gateway</html>"
    )
    serve(monkeypatch, routes(table))
    result = asyncio.run(CKANAdapter(portals=["data.gov.uk", "open.canada.ca"]).search("x"))
    assert "1 of 2 CKAN portals failed" in result.error and CA in result.error
    assert [e.extra_data["portal"] for e in result.entities] == [UK, UK]

    from openfoia.search import plan_search, run_search

    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "data.gov.uk,open.canada.ca")
    plan = plan_search("x", ["ckan"], policy=EgressPolicy())
    report = asyncio.run(run_search(plan, limit=5, allow_network=True, log_to_case=False))
    status = report.statuses[0]
    assert status.status == "error" and "HTTP 502" in status.reason
    assert len(report.rows) == 2  # the portal that answered is still shown


# ---------------------------------------------------------------------------
# Network safety
# ---------------------------------------------------------------------------


def test_redirect_is_refused_and_not_followed(monkeypatch):
    sent, _ = serve(
        monkeypatch,
        lambda r: httpx.Response(301, headers={"Location": "https://evil.example/api/3/action/x"}),
    )
    result = asyncio.run(CKANAdapter(portals=["data.gov.ie"]).search("x"))
    assert "redirect (HTTP 301) to evil.example; not followed" in result.error
    assert [r.url.host for r in sent] == ["data.gov.ie"]


def test_oversized_response_is_refused(monkeypatch):
    monkeypatch.setattr(portal_api, "MAX_RESPONSE_BYTES", 1000)
    body = b'{"success": true, "result": {"count": 0, "results": [' + b" " * 5000 + b"]}}"
    serve(monkeypatch, lambda r: httpx.Response(200, content=body))
    result = asyncio.run(CKANAdapter(portals=["data.gov.ie"]).search("x"))
    assert "over the 1,000-byte cap" in result.error


def test_tor_policy_reaches_egress_client_and_nothing_is_resolved_locally(monkeypatch):
    _, policies = serve(monkeypatch, routes(SEARCH_ROUTES))

    def no_dns(*args, **kwargs):
        raise AssertionError("a local DNS lookup over Tor leaks the portal name")

    monkeypatch.setattr(base, "_getaddrinfo", no_dns)
    result = asyncio.run(CKANAdapter(portals=["data.gov.uk"], egress=TOR).search("procurement"))
    assert result.error is None
    assert policies and all(p is TOR for p in policies)

    policies.clear()
    asyncio.run(CKANAdapter(portals=["data.gov.ie"], egress=TOR).fetch(IE_ID))
    assert policies == [TOR]


def test_unreachable_tor_fails_closed(monkeypatch):
    from openfoia.net import TorUnavailableError

    def broken(*args, **kwargs):
        raise TorUnavailableError("Tor SOCKS proxy at 127.0.0.1:9050 is not reachable")

    monkeypatch.setattr(portal_api, "egress_client", broken)
    result = asyncio.run(CKANAdapter(portals=["data.gov.ie"], egress=TOR).search("x"))
    assert "not reachable" in result.error and "Nothing was sent" in result.error


# ---------------------------------------------------------------------------
# Hostile data
# ---------------------------------------------------------------------------


def test_hostile_strings_are_cleaned_and_bad_names_dropped(monkeypatch):
    data = fx("search_uk")
    pkg = data["result"]["results"][0]
    pkg["title"] = "Evil \x1b]52;c;cm0gLXJm\x07\x1b[2J [bold red]Markup[/bold red]‮gnp.exe"
    pkg["notes"] = "<p>Hi &#27;[31m there⁦</p><script>alert(1)</script>"
    pkg["organization"]["title"] = "Org\x9b31m"
    pkg["resources"][0]["url"] = "javascript:alert(1)"
    pkg["resources"][0]["name"] = "r\x1b[1m"
    data["result"]["results"][1]["name"] = "../../api/3/action/user_list"
    data["result"]["results"][1]["id"] = "x/../y"
    serve(monkeypatch, routes({(UK, "/api/3/action/package_search"): data}))

    result = asyncio.run(CKANAdapter(portals=["data.gov.uk"]).search("x"))
    assert len(result.entities) == 1
    e = result.entities[0]
    blob = json.dumps(e.to_dict(), ensure_ascii=False)
    for bad in ("\x1b", "\x07", "\x9b", "‮", "⁦", "<script"):
        assert bad not in blob
    assert "(bold red)" in e.name  # shown as text, never applied as Rich markup

    r = runner.invoke(app, ["records", "search", "x", "-s", "ckan", "--portal", "data.gov.uk"])
    assert r.exit_code == 0, r.output
    assert "\x1b" not in r.output and "‮" not in r.output


def test_hostile_dataset_is_stored_clean(monkeypatch):
    data = fx("show_ie")
    data["result"]["notes_translated"] = {"en": "Line one\x1b[2J\r\nLine two &#x1b;]0;pwned\x07"}
    data["result"]["resources"][0]["url"] = "file:///etc/passwd"
    serve(monkeypatch, routes({("data.gov.ie", "/api/3/action/package_show"): data}))
    entity = asyncio.run(CKANAdapter(portals=["data.gov.ie"]).fetch(IE_ID))
    text = entity.extra_data["full_text"]
    assert "\x1b" not in text and "\x07" not in text and "\r" not in text
    assert "Line one" in text and "Line two" in text
    assert "file:///" not in text and "(none, or not an http(s) link)" in text


# ---------------------------------------------------------------------------
# Fetch and store
# ---------------------------------------------------------------------------


def test_fetch_returns_the_dataset_record(monkeypatch):
    sent, _ = serve(
        monkeypatch, routes({("data.gov.ie", "/api/3/action/package_show"): fx("show_ie")})
    )
    entity = asyncio.run(CKANAdapter(portals=["data.gov.ie"]).fetch(IE_ID))
    assert dict(sent[0].url.params) == {"id": "procurement-of-hot-school-meals"}
    x = entity.extra_data
    assert entity.name == "Procurement of hot school meals"
    assert x["publisher"] == "Office of the Comptroller & Auditor General"
    assert x["license"] == "Creative Commons Attribution 4.0"
    assert x["resources"][0]["format"] == "PDF"
    assert x["resources"][0]["url"].startswith("https://www.audit.gov.ie/")
    text = x["full_text"]
    for expected in (
        "CKAN dataset: Procurement of hot school meals",
        "Portal: data.gov.ie",
        f"Identifier: {IE_ID}",
        "License: Creative Commons Attribution 4.0 (https://creativecommons.org/licenses/by/4.0/)",
        "Created: 2026-12-04T10:50:44",
        "Last modified: 2026-12-04T10:50:57",
        "The chapter examines the allocation of funding",  # from notes_translated
        "Resources (1)",
        "[PDF, size not listed]",
        "Resource files were not downloaded",
    ):
        assert expected in text, expected


def test_unknown_dataset_is_none_not_an_error(monkeypatch):
    serve(monkeypatch, lambda r: httpx.Response(404, json=fx("not_found_404")))
    adapter = CKANAdapter(portals=["data.gov.ie"])
    assert asyncio.run(adapter.fetch("data.gov.ie:no-such-dataset-xyz-123")) is None

    serve(monkeypatch, lambda r: httpx.Response(403, json={"success": False, "error": {}}))
    with pytest.raises(AdapterRequestError, match="HTTP 403"):
        asyncio.run(adapter.fetch(IE_ID))


def test_fetch_from_a_portal_not_chosen_is_refused_before_sending(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    sent, _ = serve(monkeypatch, routes({}))
    with pytest.raises(AdapterRequestError, match="not one of the CKAN portals"):
        asyncio.run(CKANAdapter(portals=["data.gov.uk"]).fetch("evil.example.org:dataset"))
    r = runner.invoke(app, ["records", "fetch", "evil.example.org:dataset", "-s", "ckan"])
    assert r.exit_code == 2 and "--portal evil.example.org" in r.output
    assert "Nothing was sent" in r.output and "Fetching" not in r.output
    assert sent == []


@pytest.mark.parametrize(
    "ident, expected",
    [
        (IE_ID, ("data.gov.ie", "procurement-of-hot-school-meals")),
        ("ckan:data.gov.ie:abc", ("data.gov.ie", "abc")),
        ("https://data.gov.ie/dataset/abc", ("data.gov.ie", "abc")),
        ("https://open.canada.ca/data/dataset/b50ee7ee-2bda", (CA, "b50ee7ee-2bda")),
        ("https://www.data.gov.uk/dataset/55854c7a/procurement", (UK, "55854c7a")),
        ("data.gov.uk:procurement", (UK, "procurement")),
    ],
)
def test_identifier_forms(ident, expected):
    assert parse_identifier(ident) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "procurement",
        "data.gov.ie:../../x",
        "data.gov.ie:a b",
        "localhost:abc",
        "http://data.gov.ie/dataset/abc",
        "https://data.gov.ie/not-a-dataset",
        "data.gov.ie:",
        "data.gov.ie:a%2F..",
    ],
)
def test_malformed_identifiers_are_refused(bad):
    with pytest.raises(ValueError):
        canonical_id(bad)


def test_cli_fetch_stores_the_record_in_the_active_case(monkeypatch):
    sent, _ = serve(
        monkeypatch, routes({("data.gov.ie", "/api/3/action/package_show"): fx("show_ie")})
    )
    assert runner.invoke(app, ["case", "new", "School meals"]).exit_code == 0
    url = "https://data.gov.ie/dataset/procurement-of-hot-school-meals"
    r = runner.invoke(app, ["records", "fetch", url, "-s", "ckan", "--portal", "data.gov.ie"])
    assert r.exit_code == 0, r.output
    assert "Fetching 1 dataset record(s) from data.gov.ie (direct, real IP)" in r.output
    assert "saved" in r.output and "Attached to the active case" in r.output

    n = len(sent)
    r = runner.invoke(app, ["records", "fetch", IE_ID, "-s", "ckan", "--portal", "data.gov.ie"])
    assert "already stored (--refresh" in r.output and len(sent) == n

    r = runner.invoke(app, ["docs", "grep", "Comptroller"])
    assert "Comptroller" in r.output


# ---------------------------------------------------------------------------
# The warning names every host
# ---------------------------------------------------------------------------


def test_records_search_names_every_host_before_sending(monkeypatch):
    serve(monkeypatch, routes(SEARCH_ROUTES))
    r = runner.invoke(
        app,
        [
            "records",
            "search",
            "procurement",
            "-s",
            "ckan",
            "--portal",
            "data.gov.uk,open.canada.ca",
        ],
    )
    assert r.exit_code == 0, r.output
    assert f"Sending 'procurement' to {UK}, open.canada.ca (direct, real IP)" in r.output
    r = runner.invoke(
        app, ["records", "search", "procurement", "-s", "ckan", "--portal", "data.gov.uk", "--json"]
    )
    rows = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    assert rows[0]["id"] == f"{UK}:procurement"  # what `records fetch` takes
    assert f"Sending 'procurement' to {UK} (" in r.stderr

    r = runner.invoke(app, ["records", "search", "procurement", "-s", "ckan"])
    assert f"to data.humdata.org, open.africa, {UK} (" in r.output


def test_openfoia_search_warning_names_every_host(monkeypatch):
    serve(monkeypatch, routes(SEARCH_ROUTES))
    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "data.gov.uk,open.canada.ca")
    r = runner.invoke(app, ["search", "procurement", "-s", "ckan", "--yes"])
    assert r.exit_code == 0, r.output
    assert f"ckan sends it to: {UK}, open.canada.ca" in r.output

    r = runner.invoke(app, ["search", "procurement", "-s", "ckan"], input="n\n")
    assert f"ckan sends it to: {UK}, open.canada.ca" in r.output
    assert "Nothing left your machine" in r.output


def test_all_sources_names_the_ckan_hosts(monkeypatch):
    serve(monkeypatch, routes(SEARCH_ROUTES))
    monkeypatch.setattr("openfoia.records.list_sources", lambda: ["ckan"])
    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "data.gov.uk")
    r = runner.invoke(app, ["records", "search", "procurement", "--all-sources"])
    assert f"Note: ckan sends it to: {UK}." in r.output


def test_agent_preview_lists_hosts_and_sends_nothing(monkeypatch):
    from openfoia.agent import search_records

    sent, _ = serve(monkeypatch, routes(SEARCH_ROUTES))
    monkeypatch.setenv("OPENFOIA_CKAN_PORTALS", "data.gov.uk")
    reply = asyncio.run(
        search_records({"query": "procurement", "sources": ["ckan"]}, allow_network=True)
    )
    assert reply["status"] == "confirmation_required"
    assert reply["hosts"] == {"ckan": [UK]}
    assert any(f"ckan sends it to: {UK}" in line for line in reply["warning"])
    assert sent == []


@pytest.mark.parametrize("source", ["ckan", "socrata"])
def test_records_search_csv_starts_with_the_result_contract(monkeypatch, tmp_path, source):
    """Portal sources write the shared search-result fields first, then their own columns."""
    from openfoia.results import FIELDS

    if source == "ckan":
        serve(monkeypatch, routes(SEARCH_ROUTES))
        args = ["--portal", "data.gov.uk"]
    else:
        sock = json.loads((Path(__file__).parent / "fixtures" / "socrata.json").read_text())
        serve(monkeypatch, lambda r: httpx.Response(200, json=sock["search"]))
        args = []
    out = tmp_path / "rows.csv"
    r = runner.invoke(
        app, ["records", "search", "procurement", "-s", source, *args, "--csv", str(out)]
    )
    assert r.exit_code == 0, r.output
    header, first, *_ = list(csv.reader(out.open(encoding="utf-8")))
    assert tuple(header[: len(FIELDS)]) == FIELDS
    row = dict(zip(header, first, strict=False))
    assert row["source"] == source and row["egress"] == "direct" and row["query"] == "procurement"
