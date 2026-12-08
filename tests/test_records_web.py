"""The `web` source: SearXNG search, its routes, its failure modes, and fetching one result.

All HTTP goes through a mocked transport behind the real egress_client; nothing
touches the network. The 429 and security-check answers are real ones from
public instances (tests/fixtures/searxng.json); the JSON answer follows
SearXNG's source because no public instance returned JSON when this was built.
There is no Tor and no local SearXNG here: Tor and loopback routing are
checked by recording the policy and connection pin each request was built with.
"""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from typer.testing import CliRunner

from openfoia import net
from openfoia import search as search_mod
from openfoia.agent import OpenFOIAAgent
from openfoia.cli import app
from openfoia.net import EgressMode, EgressPolicy, egress_client
from openfoia.pipeline import web as web_pipeline
from openfoia.records import base, get_adapter, list_sources
from openfoia.records import searxng as sx
from openfoia.records.searxng import WebSearchAdapter

runner = CliRunner()
FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "searxng.json").read_text())
TOR = EgressPolicy(mode=EgressMode.TOR)
DIRECT = EgressPolicy()
PUBLIC = "https://searx.example.org"
ONION_HOST = "searxngexample" + "a" * 42 + ".onion"  # 56 base32 characters, like v3
ONION = f"http://{ONION_HOST}"
LOCAL = "http://127.0.0.1:8888"
HOSTILE = "Evil \x1b[2J\x1b]8;;http://x\x07\x9b31m\u202eTXT\x00 [red]x[/red] end"


def fx(name):
    return copy.deepcopy(FIXTURES[name])


def answer(name, **headers):
    item = fx(name)
    return httpx.Response(
        item["status"],
        headers={"content-type": item["content_type"], **headers},
        content=item["body"].encode(),
    )


def ok(data=None):
    return httpx.Response(200, json=data if data is not None else fx("search_ok"))


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFOIA_DATA_DIR", str(tmp_path / "data"))
    for var in (sx.URL_ENV, sx.USES_TOR_ENV, "OPENFOIA_TOR", "OPENFOIA_TOR_HOST"):
        monkeypatch.delenv(var, raising=False)
    sleeps: list[float] = []

    async def record_sleep(delay):
        if delay > net.MIN_HOST_INTERVAL:  # not the per-host spacing between requests
            sleeps.append(delay)

    monkeypatch.setattr(net, "_sleep", record_sleep)
    return sleeps


def flat(text):
    """Terminal output with Rich's line wrapping undone."""
    return " ".join((text or "").split())


@pytest.fixture
def sleeps(env):
    return env


class Wire:
    """What was sent: each request, and the policy, options and pin it was built with."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.clients: list[tuple[EgressPolicy, dict]] = []
        self.pins: list = []


def serve(monkeypatch, responder, module=sx):
    """Route *module*'s egress_client to *responder*; returns the Wire."""
    wire = Wire()

    def handler(request: httpx.Request) -> httpx.Response:
        wire.requests.append(request)
        wire.pins.append(net._public_only.get())
        return responder(request) if callable(responder) else responder

    def fake_egress_client(policy=None, *, timeout=15.0, isolation_token=None, **kw):
        wire.clients.append((policy, dict(kw)))
        # Same policy otherwise, DIRECT so the mock transport answers.
        direct = replace(policy, mode=EgressMode.DIRECT) if policy else None
        return egress_client(direct, timeout=timeout, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(module, "egress_client", fake_egress_client)
    return wire


def search(adapter, query="acme holdings"):
    return asyncio.run(adapter.search(query))


def form(request):
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def tor_up(monkeypatch):
    """ensure_route passes: socksio 'installed', SOCKS port 'answering'."""

    class Client:
        async def aclose(self):
            return None

    async def check_tor(policy, timeout=5.0):
        return True

    monkeypatch.setattr(net, "egress_client", lambda *a, **k: Client())
    monkeypatch.setattr(net, "check_tor", check_tor)


# ---------------------------------------------------------------------------
# No instance: skipped, nothing sent
# ---------------------------------------------------------------------------


def test_registered_and_no_default_instance(monkeypatch):
    wire = serve(monkeypatch, ok())
    assert "web" in list_sources()
    adapter = get_adapter("web")
    assert adapter.instance is None
    assert adapter.unavailable_reason() == sx.NO_INSTANCE_REASON
    assert "GUIDE.md" in sx.NO_INSTANCE_REASON
    result = search(adapter)
    assert result.error and "not sent" in result.error
    assert wire.requests == [] and wire.clients == []


def test_plan_skips_web_without_an_instance_and_sends_nothing(monkeypatch):
    wire = serve(monkeypatch, ok())
    plan = search_mod.plan_search("acme", ["web"], policy=DIRECT)
    assert plan.contacted == [] and plan.skipped == {"web": sx.NO_INSTANCE_REASON}
    report = asyncio.run(search_mod.run_search(plan, allow_network=False))
    assert [(s.status, s.reason) for s in report.statuses] == [("skipped", sx.NO_INSTANCE_REASON)]
    assert "Nothing will be sent" in plan.warning_lines()[0]
    assert wire.requests == []


def test_cli_records_search_without_an_instance_stops_before_sending(monkeypatch):
    wire = serve(monkeypatch, ok())
    r = runner.invoke(app, ["records", "search", "acme", "-s", "web"])
    assert r.exit_code == 1
    assert "does not pick one for you" in flat(r.output) and "OPENFOIA_SEARXNG_URL" in r.output
    assert wire.requests == []


def test_instance_from_config_file_and_env_override(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.json").write_text(
        json.dumps({"records": {"searxng_url": "https://from-config.example"}})
    )
    assert get_adapter("web").instance.host == "from-config.example"
    monkeypatch.setenv(sx.URL_ENV, "https://from-env.example/")
    assert get_adapter("web").instance.host == "from-env.example"


# ---------------------------------------------------------------------------
# The instance address
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, kind, url",
    [
        ("https://searx.example.org/", "public", "https://searx.example.org"),
        ("https://searx.example.org/searxng/search", "public", "https://searx.example.org/searxng"),
        ("http://127.0.0.1:8888", "loopback", "http://127.0.0.1:8888"),
        ("http://localhost:8888/", "loopback", "http://localhost:8888"),
        ("http://[::1]:8888", "loopback", "http://[::1]:8888"),
        ("http://192.168.1.20:8080", "lan", "http://192.168.1.20:8080"),
        ("http://searxng:8080", "lan", "http://searxng:8080"),
        ("http://searx.home.arpa", "lan", "http://searx.home.arpa"),
        (ONION + "/", "onion", ONION),
    ],
)
def test_instance_addresses_are_classified(raw, kind, url):
    inst = sx.parse_instance(raw)
    assert (inst.kind, inst.url) == (kind, url)
    assert inst.search_url == url + "/search"


@pytest.mark.parametrize(
    "raw, why",
    [
        ("http://searx.example.org", "plain http://"),
        ("http://93.184.215.14", "plain http://"),
        ("https://user:pw@searx.example.org", "user name or password"),
        ("searx.example.org", "full address"),
        ("ftp://searx.example.org", "full address"),
        ("https://searx.example.org/?q=x", "without ?query"),
        ("https://searx.example.org/\x1b[2J", "control characters"),
        ("http://notanonion.onion", "v3 onion"),
    ],
)
def test_bad_instance_addresses_are_refused_with_a_reason(raw, why, monkeypatch):
    with pytest.raises(ValueError, match=why.replace("?", r"\?")):
        sx.parse_instance(raw)
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter(raw, uses_tor=False, egress=DIRECT)
    assert why.split()[0] in adapter.unavailable_reason()
    assert search(adapter).error and wire.requests == []


# ---------------------------------------------------------------------------
# Happy path and provenance
# ---------------------------------------------------------------------------


def test_search_posts_the_query_and_maps_results(monkeypatch):
    wire = serve(monkeypatch, ok())
    result = search(WebSearchAdapter(PUBLIC, uses_tor=False, egress=DIRECT))

    assert result.error is None and result.total_results == 2
    (req,) = wire.requests
    assert req.method == "POST" and str(req.url) == "https://searx.example.org/search"
    assert "acme" not in str(req.url)  # in the form body, not the URL (access logs)
    assert form(req) == {"q": "acme holdings", "format": "json", "pageno": "1"}
    assert req.headers["accept"] == "application/json"
    assert req.headers["user-agent"] == net.DEFAULT_USER_AGENT
    policy, kw = wire.clients[0]
    assert policy.mode is EgressMode.DIRECT and kw["follow_redirects"] is False
    first, second = result.entities
    assert first.source == "web" and first.entity_type == "WEB_PAGE"
    assert first.name == "Acme Holdings wins port contract"
    assert first.source_url == "https://www.example.org/news/acme-holdings-contract"
    assert first.extra_data["engines"] == ["brave", "duckduckgo"]
    assert first.extra_data["date"] == "2025-03-14"
    assert first.extra_data["snippet"].startswith("Acme Holdings Ltd was awarded")
    assert second.extra_data["date"] is None and first.identifiers == {}


def test_openfoia_search_rows_carry_provenance(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    serve(monkeypatch, ok())
    r = runner.invoke(app, ["search", "acme holdings", "-s", "web", "--json", "--yes"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)
    assert data["sources"][0]["status"] == "ok" and data["sources"][0]["reason"] is None
    row = data["results"][0]
    assert {k: row[k] for k in ("source", "title", "url", "egress", "date", "type", "id")} == {
        "source": "web",
        "title": "Acme Holdings wins port contract",
        "url": "https://www.example.org/news/acme-holdings-contract",
        "egress": "direct",
        "date": "2025-03-14",
        "type": "WEB_PAGE",
        "id": None,
    }
    assert row["snippet"] and row["retrieved_at"].endswith("Z")
    assert "searx.example.org" in r.stderr  # the warning named the instance


def test_records_search_lists_results_and_notice(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    serve(monkeypatch, ok())
    r = runner.invoke(app, ["records", "search", "acme holdings", "-s", "web"])
    assert r.exit_code == 0, r.output
    assert "Sending 'acme holdings' to searx.example.org (direct, real IP)" in r.output
    assert "operator sees the query and your IP address" in flat(r.output)
    assert "Acme Holdings wins port contract" in r.output
    assert "\n  https://www.example.org/news/acme-holdings-contract\n" in r.output
    assert "never opened for you" in flat(r.output)


def test_records_search_json_lines_feed_records_fetch(monkeypatch, tmp_path):
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    serve(monkeypatch, ok())
    r = runner.invoke(app, ["records", "search", "acme", "-s", "web", "--json"])
    hits = tmp_path / "hits.json"
    hits.write_text(r.stdout)
    from openfoia.cli import _ids_from_results

    assert _ids_from_results(hits, "web") == [
        "https://www.example.org/news/acme-holdings-contract",
        "https://registry.example.gov/company/0123",
    ]


# ---------------------------------------------------------------------------
# Failure modes: an error with a hint, never "no results"
# ---------------------------------------------------------------------------


def run_web(monkeypatch, responder):
    """Search only web through run_search; return (status, reason, rows, wire)."""
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    wire = serve(monkeypatch, responder)
    plan = search_mod.plan_search("acme", ["web"], policy=DIRECT)
    report = asyncio.run(search_mod.run_search(plan, allow_network=True))
    (status,) = report.statuses
    return status.status, status.reason or "", report.rows, wire


@pytest.mark.parametrize(
    "responder, needles",
    [
        (answer("limiter_429"), ("HTTP 429", "Too Many Requests", "bot limiters", "Tor exits")),
        (
            answer("security_check_html"),
            ("sent a web page titled 'Security check", "not 'no results'"),
        ),
        (answer("forbidden_403"), ("HTTP 403", "403 Forbidden", "format=json")),
        (
            httpx.Response(302, headers={"location": "https://searx.example.org/"}),
            ("redirected (HTTP 302", "not followed", "bang"),
        ),
        (
            httpx.Response(302, headers={"location": "https://www.google.com/search?q=acme"}),
            ("to www.google.com", "not followed"),
        ),
        (httpx.Response(200, text="OK"), ("did not answer with JSON",)),
        (
            httpx.Response(200, text="<html><title>Index</title></html>"),
            ("sent a web page titled 'Index'",),
        ),
        (httpx.Response(200, json={"answer": 42}), ("without a result list",)),
        (httpx.Response(200, json=["not", "a", "dict"]), ("without a result list",)),
        (httpx.Response(400, json={"error": "No query"}), ("HTTP 400", "No query")),
        (httpx.Response(504), ("HTTP 504", "not answering")),
        (httpx.Response(404, text="nope"), ("HTTP 404", "OPENFOIA_SEARXNG_URL")),
    ],
)
def test_failures_are_errors_never_empty_results(monkeypatch, responder, needles):
    status, reason, rows, _ = run_web(monkeypatch, responder)
    assert status == "error" and rows == []
    for needle in needles:
        assert needle in reason, (needle, reason)


def test_redirects_are_never_followed(monkeypatch):
    redirect = httpx.Response(302, headers={"location": "https://www.google.com/search?q=acme"})
    _, _, _, wire = run_web(monkeypatch, redirect)
    assert [r.url.host for r in wire.requests] == ["searx.example.org"]


def test_empty_results_with_failed_engines_is_an_error(monkeypatch):
    data = fx("search_ok")
    data["results"] = []
    data["unresponsive_engines"] = [["google", "CAPTCHA"], ["bing", "timeout"]]
    status, reason, _, _ = run_web(monkeypatch, ok(data))
    assert status == "error"
    assert "google (CAPTCHA)" in reason and "bing (timeout)" in reason
    assert "not a clean 'nothing found'" in reason


def test_results_with_some_failed_engines_are_ok_with_the_failure_noted(monkeypatch):
    data = fx("search_ok")
    data["unresponsive_engines"] = [["google", "CAPTCHA"]]
    status, reason, rows, _ = run_web(monkeypatch, ok(data))
    assert status == "ok" and len(rows) == 2
    assert reason == "engines that did not answer: google (CAPTCHA)"


def test_genuinely_empty_answer_is_no_results(monkeypatch):
    data = fx("search_ok")
    data["results"] = []
    status, _, rows, _ = run_web(monkeypatch, ok(data))
    assert status == "no_results" and rows == []


def test_oversized_answer_is_refused(monkeypatch):
    monkeypatch.setattr(sx, "MAX_RESPONSE_BYTES", 1000)
    big = fx("search_ok")
    big["results"][0]["content"] = "x" * 5000
    status, reason, _, _ = run_web(monkeypatch, ok(big))
    assert status == "error" and "refusing to read it" in reason


def test_429_without_retry_after_is_not_retried(monkeypatch, sleeps):
    _, _, _, wire = run_web(monkeypatch, answer("limiter_429"))
    assert len(wire.requests) == 1 and sleeps == []


def test_429_with_short_retry_after_waits_once(monkeypatch, sleeps):
    answers = iter([answer("limiter_429", **{"Retry-After": "7"}), ok()])
    status, _, _, wire = run_web(monkeypatch, lambda r: next(answers))
    assert status == "ok" and len(wire.requests) == 2 and sleeps == [7.0]


def test_429_with_long_retry_after_reports_when(monkeypatch, sleeps):
    status, reason, _, wire = run_web(monkeypatch, answer("limiter_429", **{"Retry-After": "3600"}))
    assert status == "error" and "asked to wait until" in reason
    assert len(wire.requests) == 1 and sleeps == []


def test_503_and_connection_failures_are_retried_then_reported(monkeypatch, sleeps):
    answers = iter([httpx.Response(503), ok()])
    status, _, _, wire = run_web(monkeypatch, lambda r: next(answers))
    assert status == "ok" and len(wire.requests) == 2

    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    status, reason, _, wire = run_web(monkeypatch, refuse)
    assert status == "error" and "could not reach SearXNG at searx.example.org" in reason
    assert len(wire.requests) == 3  # network.max_attempts


# ---------------------------------------------------------------------------
# Hostile upstream strings
# ---------------------------------------------------------------------------


def hostile_answer():
    data = fx("search_ok")
    first = data["results"][0]
    first["title"] = HOSTILE
    first["content"] = HOSTILE
    first["engines"] = [HOSTILE]
    data["results"] += [
        {"url": "javascript:alert(1)", "title": "js"},
        {"url": "data:text/html,<script>x</script>", "title": "data"},
        {"url": "file:///etc/passwd", "title": "file"},
        {"url": "https://bank.example@evil.example/", "title": "userinfo"},
        {"url": "https://evil.example/\u202egpj.exe", "title": "bidi in url"},
        {"url": "https://xn--pple-43d.example/login", "title": "punycode stays"},
        {"url": "https://\u0430pple.example/login", "title": "homograph"},
        "not a dict",
    ]
    data["unresponsive_engines"] = [[HOSTILE, HOSTILE]]
    return data


def test_hostile_strings_are_cleaned_and_bad_urls_dropped(monkeypatch):
    serve(monkeypatch, ok(hostile_answer()))
    result = search(WebSearchAdapter(PUBLIC, uses_tor=False, egress=DIRECT))
    texts = [
        s
        for e in result.entities
        for s in (e.name, e.extra_data["snippet"], *e.extra_data["engines"], e.source_url)
    ]
    texts.append(result.raw_response["partial_failure"])
    for text in texts:
        assert not any(c in text for c in "\x1b\x07\x00\x9b\u202e"), repr(text)
    urls = [e.source_url for e in result.entities]
    assert urls == [
        "https://www.example.org/news/acme-holdings-contract",
        "https://registry.example.gov/company/0123",
        "https://xn--pple-43d.example/login",
        "https://xn--pple-43d.example/login",  # the Cyrillic look-alike, shown as punycode
    ]
    assert result.raw_response["dropped_results"] == 6


def test_hostile_strings_never_reach_the_terminal(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    serve(monkeypatch, ok(hostile_answer()))
    for args in (
        ["search", "acme", "-s", "web", "--yes"],
        ["records", "search", "acme", "-s", "web"],
    ):
        r = runner.invoke(app, args)
        out = r.output + (r.stderr or "")
        assert not any(c in out for c in "\x1b\x07\x00\x9b\u202e"), args


def test_hostile_error_page_title_is_cleaned(monkeypatch):
    page = f"<html><title>{HOSTILE}</title></html>"
    status, reason, _, _ = run_web(monkeypatch, httpx.Response(429, text=page))
    assert status == "error" and not any(c in reason for c in "\x1b\x07\x00\x9b\u202e")
    assert "[red]" not in reason  # no Rich markup survives either


# ---------------------------------------------------------------------------
# Routes: onion, Tor, this machine, local network
# ---------------------------------------------------------------------------


def test_onion_is_refused_in_direct_mode_and_nothing_sent(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter(ONION, uses_tor=False, egress=DIRECT)
    assert adapter.unavailable_reason() == sx.ONION_DIRECT_REASON
    assert "DNS resolver" in sx.ONION_DIRECT_REASON
    assert search(adapter).error
    plan_skip = search_mod.plan_search("acme", ["web"], policy=DIRECT).skipped
    assert plan_skip == {"web": sx.NO_INSTANCE_REASON}  # env unset here
    assert wire.requests == []


def test_onion_goes_through_the_tor_policy(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter(ONION, uses_tor=False, egress=TOR)
    assert adapter.unavailable_reason() is None
    result = search(adapter)
    assert result.error is None
    policy, kw = wire.clients[0]
    assert policy.is_tor and kw.get("trust_env", True) is True  # egress_client's Tor route
    assert wire.requests[0].url.host == ONION_HOST
    assert wire.pins == [None]  # nothing resolved or pinned locally
    assert adapter.egress_label is None
    notice = adapter.search_notice
    assert ONION_HOST in notice and "stays inside Tor" in notice


def test_public_instance_in_tor_mode_goes_through_tor(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter(PUBLIC, uses_tor=False, egress=TOR)
    assert search(adapter).error is None
    assert wire.clients[0][0].is_tor
    assert "a Tor exit address, not yours" in adapter.search_notice


def test_local_instance_in_tor_mode_is_refused_until_the_user_says_searxng_uses_tor(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter(LOCAL, uses_tor=False, egress=TOR)
    assert adapter.unavailable_reason() == sx.LOCAL_TOR_REASON
    assert "real IP" in sx.LOCAL_TOR_REASON and sx.USES_TOR_ENV in sx.LOCAL_TOR_REASON
    message = adapter.unavailable_message()
    assert "protects nothing" in message and "cannot check" in message
    assert search(adapter).error and wire.requests == []


def test_cli_local_instance_in_tor_mode_stops_with_the_explanation(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, LOCAL)
    monkeypatch.setenv("OPENFOIA_TOR", "1")
    monkeypatch.setattr("openfoia.cli._check_tor_or_exit", lambda policy: None)
    wire = serve(monkeypatch, ok())
    r = runner.invoke(app, ["records", "search", "acme", "-s", "web"])
    assert r.exit_code == 1 and "protects nothing" in flat(r.output)
    assert wire.requests == []


def test_local_instance_in_tor_mode_with_the_statement_uses_pinned_loopback(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter(LOCAL, uses_tor=True, egress=TOR)
    assert adapter.unavailable_reason() is None
    assert search(adapter).error is None
    policy, kw = wire.clients[0]
    # Tor cannot reach loopback, and no environment proxy may carry it off the machine.
    assert policy.mode is EgressMode.DIRECT and kw["trust_env"] is False
    assert wire.pins == [sx.loopback_addresses]  # connections only to loopback addresses
    notice = adapter.search_notice
    assert "OpenFOIA cannot check this" in notice and "real IP address" in notice
    assert adapter.egress_label == "loopback"


def test_local_instance_warning_and_rows_say_loopback(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, LOCAL)
    monkeypatch.setenv(sx.USES_TOR_ENV, "1")
    tor_up(monkeypatch)
    serve(monkeypatch, ok())
    plan = search_mod.plan_search("acme", ["web"], policy=TOR)
    warning = "\n".join(plan.warning_lines())
    assert "127.0.0.1" in warning and "OpenFOIA cannot check this" in warning
    report = asyncio.run(search_mod.run_search(plan, allow_network=True))
    assert {row["egress"] for row in report.rows} == {"loopback"}


def test_local_instance_in_direct_mode_says_searxng_sends_from_this_machine(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter("http://localhost:8888", uses_tor=False, egress=DIRECT)
    assert adapter.unavailable_reason() is None
    assert search(adapter).error is None
    assert wire.clients[0][1]["trust_env"] is False
    assert wire.pins == [sx.loopback_addresses]
    assert "from this machine's IP address" in adapter.search_notice


def test_local_network_instance_is_refused_in_tor_mode(monkeypatch):
    wire = serve(monkeypatch, ok())
    adapter = WebSearchAdapter("http://192.168.1.20:8080", uses_tor=True, egress=TOR)
    assert "local network" in adapter.unavailable_reason()
    assert search(adapter).error and wire.requests == []
    direct = WebSearchAdapter("http://192.168.1.20:8080", uses_tor=False, egress=DIRECT)
    assert direct.unavailable_reason() is None and "unencrypted" in direct.search_notice


def test_loopback_resolver_only_accepts_this_machine(monkeypatch):
    import socket

    assert sx.loopback_addresses("127.0.0.1") == ["127.0.0.1"]
    assert sx.loopback_addresses("::1") == ["::1"]
    with pytest.raises(ValueError):
        sx.loopback_addresses("10.0.0.5")

    def answers(*addresses):
        return lambda host, *a, **k: [(socket.AF_INET, 1, 6, "", (a, 0)) for a in addresses]

    monkeypatch.setattr(base, "_getaddrinfo", answers("127.0.0.1", "::1"))
    assert sx.loopback_addresses("localhost") == ["127.0.0.1", "::1"]
    monkeypatch.setattr(base, "_getaddrinfo", answers("127.0.0.1", "93.184.215.14"))
    with pytest.raises(ValueError, match="not on this machine"):
        sx.loopback_addresses("localhost")


# ---------------------------------------------------------------------------
# The warning names the host
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, policy, host",
    [(PUBLIC, DIRECT, "searx.example.org"), (ONION, TOR, ONION_HOST), (LOCAL, DIRECT, "127.0.0.1")],
)
def test_warning_lines_name_the_instance_host(monkeypatch, url, policy, host):
    monkeypatch.setenv(sx.URL_ENV, url)
    plan = search_mod.plan_search("acme", ["web"], policy=policy)
    assert plan.contacted == ["web"]
    warning = "\n".join(plan.warning_lines())
    assert "web: " in warning and host in warning


def test_cli_warning_names_the_host_before_asking(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    wire = serve(monkeypatch, ok())
    r = runner.invoke(app, ["search", "acme", "-s", "web"], input="n\n")
    assert r.exit_code == 0 and "Nothing left your machine" in r.stderr
    assert "searx.example.org" in r.stderr
    assert wire.requests == []


# ---------------------------------------------------------------------------
# Agent and MCP: web is listed, and every gate still holds
# ---------------------------------------------------------------------------


def test_agent_and_mcp_list_web_among_their_sources():
    from openfoia import mcp_server as M

    tools = OpenFOIAAgent(db_session=None, config={}).get_tools()
    agent_tool = next(t for t in tools if t["name"] == "search_records")
    assert "web" in agent_tool["parameters"]["properties"]["sources"]["items"]["enum"]
    mcp_tool = next(t for t in M.tool_list(M.ServerOptions()) if t["name"] == "openfoia_search")
    assert "web" in mcp_tool["inputSchema"]["properties"]["sources"]["items"]["enum"]


def test_mcp_web_search_keeps_its_gates(monkeypatch):
    from openfoia import mcp_server as M

    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    wire = serve(monkeypatch, ok())

    def call(args, opts):
        return asyncio.run(M.call_tool("openfoia_search", args, opts))

    # Network off unless the operator started the server with --allow-network.
    out, is_error = call(
        {"query": "acme", "sources": ["web"], "confirmed": True}, M.ServerOptions()
    )
    assert is_error and "turned off" in out["error"]
    # First call: the warning, naming the instance; nothing sent.
    on = M.ServerOptions(allow_network=True)
    out, is_error = call({"query": "acme", "sources": ["web"]}, on)
    assert out["status"] == "confirmation_required"
    assert any("searx.example.org" in line for line in out["warning"])
    assert wire.requests == []
    # A configured Tor route cannot be switched to direct by the model.
    monkeypatch.setenv("OPENFOIA_TOR", "1")
    out, is_error = call(
        {"query": "acme", "sources": ["web"], "egress": "direct", "confirmed": True}, on
    )
    assert is_error and "cannot switch a search to direct" in out["error"]
    assert wire.requests == []
    # Confirmed, Tor configured and up: the query goes over Tor.
    tor_up(monkeypatch)
    out, is_error = call({"query": "acme", "sources": ["web"], "confirmed": True}, on)
    assert not is_error and out["results"][0]["egress"] == "tor"
    assert wire.clients[-1][0].is_tor


def test_agent_tool_cannot_reach_a_local_instance_over_tor_without_the_statement(monkeypatch):
    from openfoia.agent import search_records

    monkeypatch.setenv(sx.URL_ENV, LOCAL)
    monkeypatch.setenv("OPENFOIA_TOR", "1")
    wire = serve(monkeypatch, ok())
    out = asyncio.run(
        search_records({"query": "acme", "sources": ["web"], "confirmed": True}, allow_network=True)
    )
    assert out["sources"][0]["status"] == "skipped"
    assert out["sources"][0]["reason"] == sx.LOCAL_TOR_REASON
    assert wire.requests == []


# ---------------------------------------------------------------------------
# records fetch <url> -s web: only when asked, every hop checked
# ---------------------------------------------------------------------------

PAGE = (
    "<html><head><title>Port contract \x1b[31mnews</title>"
    '<script src="https://www.google-analytics.com/a.js"></script></head>'
    "<body><nav>menu</nav><article><p>Acme Holdings won the dredging contract.</p>"
    '<img src="https://tracker.example/pixel.gif"></article></body></html>'
)


def page(text=PAGE, ctype="text/html; charset=utf-8", **headers):
    return httpx.Response(200, headers={"content-type": ctype, **headers}, content=text.encode())


@pytest.mark.parametrize(
    "url, why",
    [
        ("http://127.0.0.1/admin", "this machine or your local network"),
        ("http://localhost:631/", "this machine or your local network"),
        ("http://192.168.1.1/", "this machine or your local network"),
        ("http://[fe80::1]/", "this machine or your local network"),
        ("http://169.254.169.254/latest/meta-data/", "this machine or your local network"),
        ("http://router.local/", "this machine or your local network"),
        ("http://2130706433/", "this machine or your local network"),
        ("http://1.2.3.999/", "ambiguous numeric host"),
        ("file:///etc/passwd", "http or https only"),
        ("javascript:alert(1)", "http or https only"),
        ("https://bank.example@evil.example/", "no user name"),
        (ONION + "/page", "needs Tor"),
    ],
)
def test_result_urls_that_reach_inward_or_leak_are_refused(url, why, monkeypatch):
    wire = serve(monkeypatch, page(), module=web_pipeline)
    with pytest.raises(ValueError, match=why):
        asyncio.run(sx.fetch_page(url, DIRECT))
    assert wire.requests == []


def test_onion_result_is_fetched_only_over_tor(monkeypatch):
    wire = serve(monkeypatch, page(), module=web_pipeline)
    entity = asyncio.run(sx.fetch_page(ONION + "/page", TOR))
    assert entity.extra_data["egress"] == "tor" and wire.clients[0][0].is_tor
    assert wire.pins == [None]


def test_fetch_page_keeps_only_cleaned_text_and_pins_direct_connections(monkeypatch):
    wire = serve(monkeypatch, page(), module=web_pipeline)
    entity = asyncio.run(sx.fetch_page("https://news.example.org/port", DIRECT))
    text = entity.extra_data["full_text"]
    assert "Acme Holdings won the dredging contract." in text
    assert "\x1b" not in text and "\x1b" not in entity.name
    assert "URL: https://news.example.org/port" in text and "route: direct" in text
    assert "google-analytics" not in text and "pixel.gif" not in text
    assert wire.pins == [base.public_addresses]  # DNS-rebinding pin, as for downloads
    assert wire.clients[0][1]["follow_redirects"] is True  # but each hop is checked:


def test_a_redirect_into_the_local_network_is_refused_before_it_is_requested(monkeypatch):
    hops = iter([httpx.Response(302, headers={"location": "http://192.168.1.1/admin"}), page()])
    wire = serve(monkeypatch, lambda r: next(hops), module=web_pipeline)
    with pytest.raises(ValueError, match="local network"):
        asyncio.run(sx.fetch_page("https://news.example.org/port", DIRECT))
    assert [r.url.host for r in wire.requests] == ["news.example.org"]


def test_a_redirect_to_an_onion_is_refused_in_direct_mode(monkeypatch):
    hops = iter([httpx.Response(301, headers={"location": ONION + "/x"}), page()])
    wire = serve(monkeypatch, lambda r: next(hops), module=web_pipeline)
    with pytest.raises(ValueError, match="needs Tor"):
        asyncio.run(sx.fetch_page("https://news.example.org/port", DIRECT))
    assert len(wire.requests) == 1


def test_fetch_page_refuses_non_pages_and_oversized_bodies(monkeypatch):
    serve(monkeypatch, page("%PDF-1.7", ctype="application/pdf"), module=web_pipeline)
    with pytest.raises(ValueError, match="Not a web page"):
        asyncio.run(sx.fetch_page("https://news.example.org/x.pdf", DIRECT))
    monkeypatch.setattr(sx, "MAX_PAGE_BYTES", 100)
    serve(monkeypatch, page("<p>" + "x" * 1000 + "</p>"), module=web_pipeline)
    with pytest.raises(ValueError, match="over"):
        asyncio.run(sx.fetch_page("https://news.example.org/big", DIRECT))


def test_cli_records_fetch_web_stores_the_text_in_the_active_case(monkeypatch):
    wire = serve(monkeypatch, page(), module=web_pipeline)
    assert runner.invoke(app, ["case", "new", "Port"]).exit_code == 0
    url = "https://news.example.org/port"
    r = runner.invoke(app, ["records", "fetch", url, "-s", "web"])
    assert r.exit_code == 0, r.output
    assert "Fetching 1 page(s) from news.example.org (direct, real IP)" in r.output
    assert "your real IP address" in flat(r.output)
    assert "saved" in r.output and "Attached to the active case" in flat(r.output)

    n = len(wire.requests)
    r = runner.invoke(app, ["records", "fetch", url, "-s", "web"])
    assert "already stored" in r.output and len(wire.requests) == n

    r = runner.invoke(app, ["docs", "grep", "dredging"])
    assert "dredging" in r.output
    # Text only, in the database: no HTML copy of the page in the data directory.
    data_dir = Path(str(base.Path(__import__("os").environ["OPENFOIA_DATA_DIR"])))
    leftover = [p for p in data_dir.rglob("*") if p.is_file() and b"dredging" in p.read_bytes()]
    assert [p.name for p in leftover if not p.name.startswith("data.db")] == []


def test_cli_records_fetch_web_refuses_a_local_url_before_sending(monkeypatch):
    wire = serve(monkeypatch, page(), module=web_pipeline)
    r = runner.invoke(app, ["records", "fetch", "http://127.0.0.1:8888/", "-s", "web"])
    assert r.exit_code == 2 and "local network" in flat(r.output)
    assert wire.requests == []


def test_search_never_fetches_result_urls(monkeypatch):
    monkeypatch.setenv(sx.URL_ENV, PUBLIC)
    wire = serve(monkeypatch, ok())
    page_wire = serve(monkeypatch, page(), module=web_pipeline)
    runner.invoke(app, ["search", "acme", "-s", "web", "--yes"])
    assert [r.url.host for r in wire.requests] == ["searx.example.org"]
    assert page_wire.requests == []


def test_records_search_json_rows_say_loopback_for_a_local_instance(monkeypatch):
    """The CLI's own rows (not just openfoia search) carry the honest egress."""
    monkeypatch.setenv(sx.URL_ENV, LOCAL)
    serve(monkeypatch, ok())
    r = runner.invoke(app, ["records", "search", "acme", "-s", "web", "--json"])
    assert r.exit_code == 0, r.output
    rows = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    assert rows and {row["egress"] for row in rows} == {"loopback"}
