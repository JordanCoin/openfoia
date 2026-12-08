"""FOIA.gov agency directory: parsing, matching, the sync command, and what is sent.

The fixture is trimmed from real api.foia.gov responses (2026-12-08): FBI and
CIA (agencies OpenFOIA seeds), two components both abbreviated "OIG" under
different agencies, an EPA component that takes requests through a portal,
and an inactive component.
"""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from openfoia import foiagov
from openfoia.cli import app
from openfoia.net import EgressMode, EgressPolicy, egress_client
from openfoia.records import keyed_api

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "foiagov_components.json").read_text())
DIRECT = EgressPolicy()
TOR = EgressPolicy(mode=EgressMode.TOR)
runner = CliRunner()


def page(data=None, included=None):
    return {
        "data": copy.deepcopy(FIXTURE["data"] if data is None else data),
        "included": copy.deepcopy(FIXTURE["included"] if included is None else included),
    }


def components():
    return foiagov.parse_page(page())


def serve(monkeypatch, responder):
    sent: list[httpx.Request] = []

    def handler(request):
        sent.append(request)
        return responder(request)

    def fake(policy=None, *, timeout=15.0, isolation_token=None, **kw):
        direct = replace(policy, mode=EgressMode.DIRECT) if policy else None
        return egress_client(direct, timeout=timeout, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(keyed_api, "egress_client", fake)
    return sent


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFOIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("OPENFOIA_API_DATA_GOV_KEY", raising=False)
    from openfoia import db as dbmod

    dbmod.init_db()
    return dbmod


def _agencies(dbmod, **filters):
    from openfoia.models import Agency

    with dbmod.get_session() as s:
        q = s.query(Agency)
        for k, v in filters.items():
            q = q.filter(getattr(Agency, k) == v)
        return [
            {
                c: getattr(a, c)
                for c in (
                    "name",
                    "abbreviation",
                    "foia_email",
                    "foia_fax",
                    "foia_address",
                    "foia_portal_url",
                    "preferred_method",
                    "foiagov_id",
                    "parent_agency",
                    "median_days_simple",
                    "median_days_complex",
                    "stats_year",
                )
            }
            for a in q.all()
        ]


# --- parsing ------------------------------------------------------------------


def test_parse_reads_contacts_parents_and_published_medians():
    by_abbr = {c.abbreviation: c for c in components() if c.abbreviation != "OIG"}
    fbi = by_abbr["FBI"]
    assert fbi.parent_name == "Department of Justice" and fbi.active
    assert fbi.fax == "540-868-4997" and fbi.portal_url == "https://efoia.fbi.gov"
    assert fbi.submits_via_portal  # portal_submission_format "api" with a submission_web link
    assert (fbi.median_days_simple, fbi.median_days_complex, fbi.stats_year) == (2.0, 101.0, 2025)
    assert by_abbr["FOIA/PA Appeals"].active is False


def test_parse_marks_not_applicable_medians_as_unknown():
    lsc = next(c for c in components() if c.parent_abbreviation == "LSC")
    assert lsc.median_days_simple == 4.5 and lsc.median_days_complex is None  # "N/A"


def test_ambiguous_component_names_carry_their_agency():
    oigs = sorted(c.display_name for c in components() if c.abbreviation == "OIG")
    assert oigs == ["Office of Inspector General (LSC)", "Office of Inspector General (NSF)"]
    cia = next(c for c in components() if c.abbreviation == "CIA")
    assert cia.display_name == "Central Intelligence Agency"


def test_hostile_and_malformed_values_are_cleaned_or_dropped():
    data = copy.deepcopy(FIXTURE["data"][:1])
    attrs = data[0]["attributes"]
    attrs["title"] = "Bureau\x1b]8;;http://evil\x07 of ‮Stuff"
    attrs["email"] = ["not an email", "foia@agency.gov"]
    attrs["submission_fax"] = "call <script>"
    attrs["submission_web"] = {"uri": "javascript:alert(1)"}
    attrs["website"] = {"uri": "ftp://example.gov/x"}
    attrs["request_data_year"] = "20x5"
    (c,) = foiagov.parse_page(page(data))
    assert "\x1b" not in c.name and "‮" not in c.name and "\x07" not in c.name
    assert c.email == "foia@agency.gov"
    assert c.fax is None and c.portal_url is None and not c.submits_via_portal
    assert c.stats_year is None


def test_entries_without_a_valid_id_or_name_are_skipped():
    data = copy.deepcopy(FIXTURE["data"][:2])
    data[0]["id"] = "../../etc"
    data[1]["attributes"]["title"] = "   "
    assert foiagov.parse_page(page(data)) == []


# --- applying to the agency table ---------------------------------------------


def test_sync_fills_blanks_keeps_differences_and_adds_components(db):
    with db.get_session() as s:
        report = foiagov.apply_directory(s, components())
    assert report.inactive_skipped == 1

    (fbi,) = _agencies(db, abbreviation="FBI")
    assert fbi["foia_email"] == "foiparequest@fbi.gov"  # seeded value kept
    assert fbi["foiagov_id"] and fbi["parent_agency"] == "Department of Justice"
    assert (fbi["median_days_simple"], fbi["median_days_complex"]) == (2.0, 101.0)
    conflicts = {(name, f) for name, f, _, _ in report.conflicts}
    # The seeded FBI fax and portal differ from FOIA.gov: listed, not replaced.
    assert ("Federal Bureau of Investigation", "foia_fax") in conflicts
    assert fbi["foia_fax"] == "+1-540-868-4391"

    # CIA's fax differs only in formatting (+1-): not a conflict.
    assert ("Central Intelligence Agency", "foia_fax") not in conflicts

    # Two OIGs under different agencies: two rows, never merged into one.
    oigs = sorted(a["name"] for a in _agencies(db) if a["name"].startswith("Office of Inspector"))
    assert oigs == ["Office of Inspector General (LSC)", "Office of Inspector General (NSF)"]
    assert "FOIA/Privacy Act Appeals Office" not in {a["name"] for a in _agencies(db)}


def test_new_portal_component_prefers_the_portal(db):
    from openfoia.models import DeliveryMethod

    with db.get_session() as s:
        foiagov.apply_directory(s, components())
    (epa,) = [a for a in _agencies(db) if a["parent_agency"] == "Environmental Protection Agency"]
    assert epa["preferred_method"] is DeliveryMethod.WEB_PORTAL
    assert epa["foia_portal_url"] == "https://foiapublicaccessportal.epa.gov/"


def test_overwrite_replaces_differing_contacts(db):
    with db.get_session() as s:
        report = foiagov.apply_directory(s, components(), overwrite=True)
    assert report.conflicts == []
    (fbi,) = _agencies(db, abbreviation="FBI")
    assert fbi["foia_fax"] == "540-868-4997" and fbi["foia_portal_url"] == "https://efoia.fbi.gov"


def test_second_sync_is_a_no_op(db):
    with db.get_session() as s:
        first = foiagov.apply_directory(s, components())
    before = len(_agencies(db))
    with db.get_session() as s:
        second = foiagov.apply_directory(s, components())
    assert second.added == [] and second.updated == []
    assert second.unchanged == len(components()) - first.inactive_skipped
    assert len(_agencies(db)) == before


def test_a_renamed_agency_is_still_matched_by_its_foiagov_id(db):
    from openfoia.models import Agency

    with db.get_session() as s:
        foiagov.apply_directory(s, components())
    with db.get_session() as s:
        row = s.query(Agency).filter(Agency.name == "Office of Inspector General (NSF)").one()
        row.name = "NSF watchdog"
    with db.get_session() as s:
        report = foiagov.apply_directory(s, components())
    assert report.added == []
    assert "Office of Inspector General (NSF)" not in {a["name"] for a in _agencies(db)}


# --- the network side ----------------------------------------------------------


def _page_responder(pages):
    def respond(request):
        offset = int(request.url.params["page[offset]"])
        return httpx.Response(200, json=pages[offset // foiagov.PAGE_SIZE])

    return respond


def test_fetch_pages_by_offset_with_the_key_in_a_header(monkeypatch):
    full = page()
    full["data"] = full["data"] * 9  # 54 rows: a full page of 50, then a short one
    first = {
        "data": full["data"][:50],
        "included": full["included"],
        "links": {"next": {"href": "https://evil.example/steal"}},
    }
    second = {"data": full["data"][50:], "included": full["included"]}
    sent = serve(monkeypatch, _page_responder([first, second]))
    result = asyncio.run(foiagov.fetch_components(DIRECT, "k-secret"))
    assert len(result) == 54
    assert [r.url.host for r in sent] == ["api.foia.gov", "api.foia.gov"]  # links.next ignored
    assert [r.url.params["page[offset]"] for r in sent] == ["0", "50"]
    assert all(r.headers["x-api-key"] == "k-secret" for r in sent)
    assert all("k-secret" not in str(r.url) for r in sent)


@pytest.mark.parametrize("status", [403, 429])
def test_rate_limited_demo_key_is_an_error_with_a_hint(monkeypatch, status):
    serve(
        monkeypatch, lambda r: httpx.Response(status, json={"error": {"code": "OVER_RATE_LIMIT"}})
    )
    with pytest.raises(foiagov.FoiaGovError, match="OPENFOIA_API_DATA_GOV_KEY"):
        asyncio.run(foiagov.fetch_components(DIRECT, foiagov.DEMO_KEY))


def test_html_or_failed_later_page_raises_never_partial(monkeypatch):
    full = page()
    full["data"] = full["data"] * 9
    first = {"data": full["data"][:50], "included": full["included"]}

    def respond(request):
        if request.url.params["page[offset]"] == "0":
            return httpx.Response(200, json=first)
        return httpx.Response(200, text="<html>maintenance</html>")

    serve(monkeypatch, respond)
    with pytest.raises(foiagov.FoiaGovError, match="JSON"):
        asyncio.run(foiagov.fetch_components(DIRECT, "k"))


def test_personal_key_is_withheld_over_tor():
    assert foiagov.api_key_for(TOR, "mine") == (foiagov.DEMO_KEY, True)
    assert foiagov.api_key_for(DIRECT, "mine") == ("mine", False)
    assert foiagov.api_key_for(DIRECT, None) == (foiagov.DEMO_KEY, False)


# --- the command ---------------------------------------------------------------


def test_cli_warns_and_aborts_without_sending(db, monkeypatch):
    sent = serve(monkeypatch, _page_responder([page()]))
    r = runner.invoke(app, ["agency", "sync"], input="n\n")
    assert r.exit_code == 0
    out = " ".join(r.output.split())
    assert "api.foia.gov" in out and "No search terms are sent" in out
    assert "Nothing left your machine" in out
    assert sent == []


def test_cli_sync_reports_and_agency_info_shows_medians(db, monkeypatch):
    serve(monkeypatch, _page_responder([page()]))
    r = runner.invoke(app, ["agency", "sync", "--yes"])
    assert r.exit_code == 0, r.output
    out = " ".join(r.output.split())
    assert "1 inactive skipped" in out and "kept (run with --overwrite" in out

    info = runner.invoke(app, ["agency", "info", "FBI"])
    text = " ".join(info.output.split())
    assert "simple 2 days, complex 101 days (FY2025 FOIA.gov annual report)" in text
    assert "Department of Justice" in text


def test_cli_failure_changes_nothing(db, monkeypatch):
    serve(monkeypatch, lambda r: httpx.Response(500, text="oops"))
    before = len(_agencies(db))
    r = runner.invoke(app, ["agency", "sync", "--yes"])
    assert r.exit_code == 1 and "Nothing was changed" in r.output
    assert len(_agencies(db)) == before


def test_a_shared_abbreviation_never_matches_a_stored_agency(db):
    """22 FOIA.gov components are "OIG": none may land on the user's own OIG row."""
    from openfoia.models import Agency, AgencyLevel

    with db.get_session() as s:
        s.add(
            Agency(
                name="My county watchdog",
                abbreviation="OIG",
                level=AgencyLevel.FEDERAL,
                foia_email="tips@watchdog.example",
            )
        )
    with db.get_session() as s:
        foiagov.apply_directory(s, components(), overwrite=True)
    (mine,) = _agencies(db, name="My county watchdog")
    assert mine["foiagov_id"] is None and mine["foia_email"] == "tips@watchdog.example"
    assert len([a for a in _agencies(db) if a["name"].startswith("Office of Inspector")]) == 2
