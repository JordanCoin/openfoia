"""Socrata adapter: catalog host only, portal limits, errors, hostile data, routing, CLI warnings.

All HTTP goes through a mocked transport behind the real egress_client; nothing
touches the network. Fixtures are live Discovery API responses captured on
2026-12-08 and trimmed (tests/fixtures/socrata.json).
"""

from __future__ import annotations

import asyncio
import copy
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
from openfoia.records.socrata import SocrataAdapter, canonical_id, parse_identifier

runner = CliRunner()
FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "socrata.json").read_text())
TOR = EgressPolicy(mode=EgressMode.TOR)
CATALOG = "api.us.socrata.com"
NYC_ID = "data.cityofnewyork.us:k397-673e"


def fx(name):
    return copy.deepcopy(FIXTURES[name])


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFOIA_DATA_DIR", str(tmp_path / "data"))
    for var in ("OPENFOIA_SOCRATA_DOMAINS", "OPENFOIA_SOCRATA_REGION", "OPENFOIA_TOR"):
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
        direct = replace(policy, mode=EgressMode.DIRECT) if policy else None
        return egress_client(direct, timeout=timeout, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(portal_api, "egress_client", fake_egress_client)
    return sent, policies


def ok(body):
    return lambda request: httpx.Response(200, json=body)


# ---------------------------------------------------------------------------
# Configuration and hosts
# ---------------------------------------------------------------------------


def test_only_the_catalog_host_is_contacted_by_default(monkeypatch):
    adapter = SocrataAdapter()
    assert adapter.catalog == CATALOG and adapter.domains == []
    assert adapter.search_hosts() == [CATALOG]
    assert "portals themselves are not contacted" in adapter.search_notice
    eu = get_adapter("socrata")
    assert eu.catalog == CATALOG
    monkeypatch.setenv("OPENFOIA_SOCRATA_REGION", "eu")
    monkeypatch.setenv("OPENFOIA_SOCRATA_DOMAINS", "cohesiondata.ec.europa.eu")
    eu = get_adapter("socrata")
    assert eu.search_hosts() == ["api.eu.socrata.com"]
    assert eu.domains == ["cohesiondata.ec.europa.eu"]
    assert "limited to cohesiondata.ec.europa.eu" in eu.search_notice


def test_unknown_region_is_refused_before_sending(monkeypatch):
    sent, _ = serve(monkeypatch, ok(fx("search")))
    adapter = SocrataAdapter(region="asia")
    assert "unknown Socrata region" in adapter.unavailable_reason()
    assert "unknown Socrata region" in asyncio.run(adapter.search("x")).error
    assert sent == []


@pytest.mark.parametrize(
    "bad",
    [
        "localhost",
        "http://data.ny.gov",
        "10.0.0.1",
        "data.ny.gov/some/path",
        "data.ny.gov:8443",
        "nas.local",
        "me@data.ny.gov",
    ],
)
def test_bad_portal_domain_is_refused_before_sending(monkeypatch, bad):
    sent, _ = serve(monkeypatch, ok(fx("search")))
    adapter = SocrataAdapter(portals=[bad])
    assert adapter.unavailable_reason()
    assert asyncio.run(adapter.search("x")).error
    r = runner.invoke(app, ["records", "search", "x", "-s", "socrata", "--portal", bad])
    assert r.exit_code == 1 and "Sending" not in r.output
    assert sent == []


def test_catalog_resolving_to_a_private_address_is_refused(monkeypatch):
    sent, _ = serve(monkeypatch, ok(fx("search")))

    def private(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 0))]

    monkeypatch.setattr(base, "_getaddrinfo", private)
    result = asyncio.run(SocrataAdapter(portals=[]).search("x"))
    assert "Refusing to contact" in result.error and sent == []


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def test_search_sends_one_request_to_the_catalog(monkeypatch):
    sent, _ = serve(monkeypatch, ok(fx("search")))
    adapter = SocrataAdapter(portals=["data.cityofnewyork.us", "data.brla.gov"], region="us")
    result = asyncio.run(adapter.search("police overtime", page=2, page_size=5))
    assert result.error is None
    assert len(sent) == 1 and sent[0].url.host == CATALOG
    assert sent[0].url.path == "/api/catalog/v1"
    assert dict(sent[0].url.params) == {
        "q": "police overtime",
        "limit": "5",
        "offset": "5",
        "only": "dataset",
        "domains": "data.cityofnewyork.us,data.brla.gov",
    }
    assert result.total_results == 7
    nyc, baton_rouge = result.entities
    assert next(iter(nyc.identifiers.values())) == NYC_ID
    assert nyc.name == "Citywide Payroll Data (Fiscal Year)"
    assert nyc.source == "socrata" and nyc.entity_type == "DATASET"
    assert nyc.source_url == "https://data.cityofnewyork.us/d/k397-673e"
    assert nyc.extra_data["publisher"] == "Office of Payroll Administration (OPA)"
    assert nyc.extra_data["category"] == "City Government"
    assert nyc.extra_data["date"] == "2026-10-29"
    assert "<br>" not in nyc.extra_data["snippet"]
    assert baton_rouge.extra_data["domain"] == "data.brla.gov"


def test_server_filter_is_not_trusted(monkeypatch):
    serve(monkeypatch, ok(fx("search")))
    result = asyncio.run(SocrataAdapter(portals=["data.cityofnewyork.us"]).search("x"))
    assert [e.extra_data["domain"] for e in result.entities] == ["data.cityofnewyork.us"]
    assert result.raw_response["dropped"] == 1


def test_window_limit_is_checked_before_sending(monkeypatch):
    sent, _ = serve(monkeypatch, ok(fx("search")))
    result = asyncio.run(SocrataAdapter().search("x", page=101, page_size=100))
    assert "first 10,000 results" in result.error and sent == []
    asyncio.run(SocrataAdapter().search("x", page_size=100_000))
    assert sent[0].url.params["limit"] == "100"  # the server itself has no cap


def test_openfoia_search_rows_carry_provenance(monkeypatch):
    from openfoia.search import plan_search, run_search

    serve(monkeypatch, ok(fx("search")))
    plan = plan_search("payroll", ["socrata"], policy=EgressPolicy())
    assert plan.hosts == {"socrata": [CATALOG]}
    report = asyncio.run(run_search(plan, limit=5, allow_network=True, log_to_case=False))
    row = report.rows[0]
    assert row["source"] == "socrata" and row["id"] == NYC_ID
    assert row["url"] == "https://data.cityofnewyork.us/d/k397-673e"
    assert row["egress"] == "direct" and row["retrieved_at"] and row["date"] == "2026-10-29"
    assert row["snippet"].startswith("Portal: data.cityofnewyork.us")


# ---------------------------------------------------------------------------
# Errors are never "no results"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, fixture, message",
    [
        (404, "unknown_domain_404", "Domain not found: no-such-portal.example.org"),
        (400, "offset_400", "cannot exceed 10000"),
        (500, "server_error_500", "HTTP 500: We're sorry"),
    ],
)
def test_live_error_bodies_are_errors(monkeypatch, status, fixture, message):
    serve(monkeypatch, lambda r: httpx.Response(status, json=fx(fixture)))
    result = asyncio.run(SocrataAdapter().search("x"))
    assert result.error and message in result.error and result.entities == []


@pytest.mark.parametrize(
    "body",
    [{"results": "nope", "resultSetSize": 1}, {"results": []}, [1, 2], {"error": "x"}],
)
def test_unexpected_json_is_an_error(monkeypatch, body):
    serve(monkeypatch, ok(body))
    assert "unexpected response" in asyncio.run(SocrataAdapter().search("x")).error


def test_html_page_is_not_empty_results(monkeypatch):
    page = b"<html><head><title>Access denied</title></head><body>bot check</body></html>"
    serve(monkeypatch, lambda r: httpx.Response(200, content=page))
    result = asyncio.run(SocrataAdapter().search("x"))
    assert "HTML page" in result.error and "not an empty result" in result.error

    r = runner.invoke(app, ["records", "search", "x", "-s", "socrata"])
    assert r.exit_code == 1 and "No results found" not in r.output


def test_genuine_empty_result_is_no_results(monkeypatch):
    serve(monkeypatch, ok(fx("ids_unknown")))
    result = asyncio.run(SocrataAdapter().search("x"))
    assert result.error is None and result.total_results == 0
    r = runner.invoke(app, ["records", "search", "x", "-s", "socrata"])
    assert r.exit_code == 0 and "No results found" in r.output


# ---------------------------------------------------------------------------
# Network safety
# ---------------------------------------------------------------------------


def test_redirect_is_refused_and_not_followed(monkeypatch):
    sent, _ = serve(
        monkeypatch,
        lambda r: httpx.Response(302, headers={"Location": "https://evil.example/catalog"}),
    )
    result = asyncio.run(SocrataAdapter().search("x"))
    assert "redirect (HTTP 302) to evil.example; not followed" in result.error
    assert [r.url.host for r in sent] == [CATALOG]


def test_oversized_response_is_refused(monkeypatch):
    monkeypatch.setattr(portal_api, "MAX_RESPONSE_BYTES", 2000)
    serve(monkeypatch, ok(fx("search")))
    assert "over the 2,000-byte cap" in asyncio.run(SocrataAdapter().search("x")).error


def test_tor_policy_reaches_egress_client(monkeypatch):
    _, policies = serve(monkeypatch, ok(fx("ids")))

    def no_dns(*args, **kwargs):
        raise AssertionError("a local DNS lookup over Tor leaks the host name")

    monkeypatch.setattr(base, "_getaddrinfo", no_dns)
    adapter = SocrataAdapter(egress=TOR)
    assert asyncio.run(adapter.search("x")).error is None
    assert asyncio.run(adapter.fetch("k397-673e")) is not None
    assert policies == [TOR, TOR]


# ---------------------------------------------------------------------------
# Hostile data
# ---------------------------------------------------------------------------


def test_hostile_strings_are_cleaned_and_bad_domains_dropped(monkeypatch):
    data = fx("search")
    first, second = data["results"]
    first["resource"]["name"] = "Pay\x1b]8;;https://evil.example\x07roll‮ [link=x]y[/link]"
    first["resource"]["description"] = "a &#x1b;[2J b\x9b31m <script>x</script>"
    first["resource"]["attribution"] = "OPA⁧"
    second["metadata"]["domain"] = "127.0.0.1"
    serve(monkeypatch, ok(data))
    result = asyncio.run(SocrataAdapter().search("x"))
    assert len(result.entities) == 1 and result.raw_response["dropped"] == 1
    blob = json.dumps(result.entities[0].to_dict(), ensure_ascii=False)
    for bad in ("\x1b", "\x07", "\x9b", "‮", "⁧", "<script"):
        assert bad not in blob

    for domain in ("evil.local", "localhost", "a/b.example", "x.example\x1b"):
        second["metadata"]["domain"] = domain
        serve(monkeypatch, ok(data))
        assert len(asyncio.run(SocrataAdapter().search("x")).entities) == 1

    data["results"][1]["resource"]["id"] = "../../x"
    data["results"][1]["metadata"]["domain"] = "data.brla.gov"
    serve(monkeypatch, ok(data))
    assert len(asyncio.run(SocrataAdapter().search("x")).entities) == 1

    r = runner.invoke(app, ["records", "search", "x", "-s", "socrata"])
    assert r.exit_code == 0, r.output
    assert "\x1b" not in r.output and "‮" not in r.output


# ---------------------------------------------------------------------------
# Fetch and store
# ---------------------------------------------------------------------------


def test_fetch_asks_the_catalog_for_one_id(monkeypatch):
    sent, _ = serve(monkeypatch, ok(fx("ids")))
    entity = asyncio.run(SocrataAdapter().fetch(NYC_ID))
    assert sent[0].url.host == CATALOG
    assert dict(sent[0].url.params) == {"ids": "k397-673e", "domains": "data.cityofnewyork.us"}
    x = entity.extra_data
    text = x["full_text"]
    for expected in (
        "Socrata dataset: Citywide Payroll Data (Fiscal Year)",
        "Portal: data.cityofnewyork.us",
        f"Identifier: {NYC_ID}",
        "Publisher: Office of Payroll Administration (OPA)",
        "Created: 2015-10-31T16:15:21",
        "Data last updated: 2026-10-29",
        "Columns (4)",
        "- Regular Gross Paid (regular_gross_paid, Number)",
        "CSV: https://data.cityofnewyork.us/api/views/k397-673e/rows.csv?accessType=DOWNLOAD",
        "JSON (SODA API): https://data.cityofnewyork.us/resource/k397-673e.json",
        f"Retrieved from https://{CATALOG}/api/catalog/v1",
        "No data rows were downloaded",
    ):
        assert expected in text, expected


def test_unknown_id_is_none_and_errors_raise(monkeypatch):
    serve(monkeypatch, ok(fx("ids_unknown")))
    assert asyncio.run(SocrataAdapter().fetch("zzzz-9999")) is None
    serve(monkeypatch, lambda r: httpx.Response(500, json=fx("server_error_500")))
    with pytest.raises(AdapterRequestError, match="HTTP 500"):
        asyncio.run(SocrataAdapter().fetch("k397-673e"))


def test_fetch_ignores_a_result_for_another_id_or_domain(monkeypatch):
    serve(monkeypatch, ok(fx("ids")))
    assert asyncio.run(SocrataAdapter().fetch("data.ny.gov:k397-673e")) is None
    assert asyncio.run(SocrataAdapter().fetch("abcd-1234")) is None


@pytest.mark.parametrize(
    "ident, expected",
    [
        ("k397-673e", (None, "k397-673e")),
        ("K397-673E", (None, "k397-673e")),
        (NYC_ID, ("data.cityofnewyork.us", "k397-673e")),
        ("socrata:data.ny.gov:2vvn-pdyi", ("data.ny.gov", "2vvn-pdyi")),
        ("https://data.cityofnewyork.us/d/k397-673e", ("data.cityofnewyork.us", "k397-673e")),
        (
            "https://data.cityofnewyork.us/City-Government/Citywide-Payroll/k397-673e",
            ("data.cityofnewyork.us", "k397-673e"),
        ),
        ("https://data.ny.gov/resource/2vvn-pdyi.json", ("data.ny.gov", "2vvn-pdyi")),
    ],
)
def test_identifier_forms(ident, expected):
    assert parse_identifier(ident) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "k397",
        "../k397-673e",
        "localhost:k397-673e",
        "http://data.ny.gov/d/2vvn-pdyi",
        "https://data.ny.gov/about",
        "data.ny.gov:k397_673e",
    ],
)
def test_malformed_identifiers_are_refused(bad):
    with pytest.raises(ValueError):
        canonical_id(bad)


def test_cli_fetch_stores_the_record_in_the_active_case(monkeypatch):
    sent, _ = serve(monkeypatch, ok(fx("ids")))
    assert runner.invoke(app, ["case", "new", "Payroll"]).exit_code == 0
    url = "https://data.cityofnewyork.us/d/k397-673e"
    r = runner.invoke(app, ["records", "fetch", url, "-s", "socrata"])
    assert r.exit_code == 0, r.output
    assert f"from {CATALOG} (direct, real IP)" in r.output
    assert "saved" in r.output and "Attached to the active case" in r.output
    n = len(sent)
    r = runner.invoke(app, ["records", "fetch", NYC_ID, "-s", "socrata"])
    assert "already stored (--refresh" in r.output and len(sent) == n
    r = runner.invoke(app, ["docs", "grep", "Payroll Administration"])
    assert "Payroll" in r.output


# ---------------------------------------------------------------------------
# The warning names the host
# ---------------------------------------------------------------------------


def test_records_search_names_the_catalog_host(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    serve(monkeypatch, ok(fx("search")))
    r = runner.invoke(
        app, ["records", "search", "payroll", "-s", "socrata", "--portal", "data.ny.gov"]
    )
    assert r.exit_code == 0, r.output
    assert f"Sending 'payroll' to {CATALOG} (direct, real IP)" in r.output
    assert "limited to data.ny.gov; the portals themselves are not contacted" in r.output


def test_openfoia_search_warning_names_the_catalog_host(monkeypatch):
    serve(monkeypatch, ok(fx("search")))
    r = runner.invoke(app, ["search", "payroll", "-s", "socrata", "--yes"])
    assert r.exit_code == 0, r.output
    assert f"socrata sends it to: {CATALOG}" in r.output
    assert "run by Tyler Technologies" in r.output
