"""MailmanAPI mail gateway: a draft the requester pays for, never a mailed letter."""

from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pytest
from typer.testing import CliRunner

from openfoia.gateways import http as http_mod
from openfoia.gateways.base import DeliveryPayload, DeliveryStatus
from openfoia.gateways.mailmanapi import MailmanAPIGateway
from openfoia.net import EgressMode, EgressPolicy

runner = CliRunner()
RETURN_ADDRESS = {
    "name": "Jane Doe",
    "address_line1": "1 Main St",
    "address_city": "Springfield",
    "address_state": "IL",
    "address_zip": "62701",
}
LINK = "https://mailmanapi.com/l/mp_abc123?t=tok_0123456789"
DRAFT = {
    "id": "mp_abc123",
    "state": "draft",
    "total_cents": 1316,
    "mail_url": LINK,
    "approval_url": "https://mailmanapi.com/l/mp_abc123/approve?t=tok_0123456789",
}
PAYLOAD = DeliveryPayload(
    "FOIA Officer", "FOIA Office\n1 Agency Way\nWashington, DC 20001", "Records", "Body."
)


@pytest.fixture
def api(monkeypatch):
    """Record each request and answer with the queued replies; no network."""
    seen: list[httpx.Request] = []
    replies: list[httpx.Response] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return replies.pop(0)

    monkeypatch.setattr(
        http_mod,
        "egress_client",
        lambda egress, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return seen, replies


def test_send_makes_a_draft_and_does_not_call_it_sent(api):
    seen, replies = api
    replies.append(httpx.Response(201, json=DRAFT))
    result = asyncio.run(MailmanAPIGateway(RETURN_ADDRESS).send(PAYLOAD))
    assert result.status is DeliveryStatus.PENDING and not result.success
    assert result.reference_id == LINK and result.cost_cents == 1316
    assert result.metadata["approval_url"] == DRAFT["approval_url"]
    (req,) = seen
    assert (req.method, str(req.url)) == ("POST", "https://mailmanapi.com/v1/mail")
    assert "authorization" not in req.headers and req.headers["idempotency-key"]
    body = json.loads(req.content)
    assert body["service"] == "certified_err" and "send" not in body
    assert body["to"] == {
        "name": "FOIA Office",
        "line1": "1 Agency Way",
        "city": "Washington",
        "state": "DC",
        "zip": "20001",
    }


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("draft", DeliveryStatus.PENDING),
        ("submitted", DeliveryStatus.PENDING),
        ("in_transit", DeliveryStatus.SENT),
        ("receipt_ready", DeliveryStatus.DELIVERED),
        ("canceled", DeliveryStatus.CANCELLED),
        ("returned", DeliveryStatus.FAILED),
    ],
)
def test_status_says_sent_only_once_usps_has_it(api, state, status):
    seen, replies = api
    replies.append(httpx.Response(200, json={**DRAFT, "state": state}))
    result = asyncio.run(MailmanAPIGateway(RETURN_ADDRESS).check_status(LINK))
    assert result.status is status
    assert str(seen[0].url) == "https://mailmanapi.com/v1/mail/mp_abc123?t=tok_0123456789"


def test_a_link_to_another_host_is_never_called(api):
    seen, _ = api
    gateway = MailmanAPIGateway(RETURN_ADDRESS)
    result = asyncio.run(gateway.check_status(LINK.replace("mailmanapi.com", "evil.example")))
    assert result.status is DeliveryStatus.FAILED and seen == []


def test_tor_mode_without_the_socks_stack_sends_nothing(monkeypatch):
    monkeypatch.setitem(sys.modules, "socksio", None)
    egress = EgressPolicy(EgressMode.TOR, "127.0.0.1", 9050)
    result = asyncio.run(MailmanAPIGateway(RETURN_ADDRESS, egress=egress).send(PAYLOAD))
    assert result.status is DeliveryStatus.FAILED
    assert "never falls back" in result.error_message


def test_request_stays_a_draft_until_it_is_marked_sent(api, tmp_path, monkeypatch):
    from openfoia.cli import app

    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"mail": {"return_address": RETURN_ADDRESS}}))
    monkeypatch.setenv("OPENFOIA_DATA_DIR", str(data))
    monkeypatch.setenv("OPENFOIA_MAIL_PROVIDER", "mailmanapi")
    monkeypatch.delenv("OPENFOIA_LOB_API_KEY", raising=False)
    who = ["-a", "FBI", "-s", "Records", "-n", "Jane", "-e", "jane@example.org"]
    assert runner.invoke(app, ["init"]).exit_code == 0
    made = runner.invoke(app, ["request", "new", *who, "-b", "Please send records."])
    assert made.exit_code == 0, made.output

    api[1].append(httpx.Response(201, json=DRAFT))
    to = ["-m", "mail", "--to", "FBI\\n935 Pennsylvania Ave NW\\nWashington, DC 20535"]
    sent = runner.invoke(app, ["request", "send", *who, "-b", "Please send records.", *to])
    assert sent.exit_code == 0, sent.output
    assert DRAFT["approval_url"] in sent.output and "Nothing has been mailed" in sent.output
    assert "Request sent!" not in sent.output

    from openfoia.db import get_session
    from openfoia.models import Request, RequestStatus

    with get_session() as session:
        request = session.query(Request).one()
        number = request.request_number
        assert request.status == RequestStatus.DRAFT and request.sent_at is None
    marked = runner.invoke(app, ["request", "mark", number, "sent", "--on", "2026-10-14"])
    assert marked.exit_code == 0, marked.output
    with get_session() as session:
        request = session.query(Request).one()
        assert request.status == RequestStatus.SENT and request.due_date is not None


def test_a_template_letter_is_not_wrapped_in_a_second_letter():
    """`-t standard` returns a whole letter: one greeting and one signature on paper."""
    from openfoia.templates import RequestDetails, RequesterInfo, standard_request

    body = standard_request(
        RequesterInfo(name="Jane Doe", email="jane@example.org"), "FBI", RequestDetails("R", "R")
    )
    payload = DeliveryPayload(PAYLOAD.recipient_name, PAYLOAD.recipient_address, "R", body)
    gateway = MailmanAPIGateway(RETURN_ADDRESS)
    letter = gateway._generate_letter_html(payload)
    assert letter.count("Dear FOIA Officer") == 1 and "Respectfully submitted" not in letter
    assert "**" not in letter
    bare = gateway._generate_letter_html(PAYLOAD)
    assert bare.count("Dear FOIA Officer") == 1 and "Respectfully submitted" in bare
