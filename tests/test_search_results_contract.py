"""One provenance/citation contract for every search output (openfoia.results).

Every output path must emit exactly the documented fields, in order:
`openfoia search` (--json, --csv), `records search` (--json, --csv, and
--all-sources --json), `crossref --csv`, the agent's `search_records` tool and
the MCP `openfoia_search` tool. Every CSV path neutralises spreadsheet formulas
and control characters, and `--csv -` keeps stdout pure CSV.

All offline: adapters are fakes swapped into the records registry; the real
adapters below are only constructed (conftest blocks sockets either way).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from openfoia import mcp_server as M
from openfoia import results
from openfoia.agent import OpenFOIAAgent, search_records
from openfoia.cli import app
from openfoia.crossref import CrossRefHit, CrossRefReport, CrossRefResult
from openfoia.exports import recorded_exports
from openfoia.models import EntityType
from openfoia.net import EgressMode, EgressPolicy
from openfoia.records import get_adapter, list_sources
from openfoia.records.base import RecordEntity, SearchResult
from openfoia.results import FIELDS, SCHEMA_VERSION

runner = CliRunner()
DOC = Path(__file__).resolve().parent.parent / "docs" / "SEARCH_RESULTS.md"
OS_FIXTURE = Path(__file__).parent / "fixtures" / "opensanctions"
ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# Upstream text that would run as a formula, or drive a terminal, if unescaped.
FORMULA_TITLE = '=HYPERLINK("http://evil.example","x")'
FORMULA_SNIPPET = "@SUM(1+1)*cmd|' /C calc'!A0"
FORMULA_URL = "+http://evil.example/\x1b]0;owned\x07"
FORMULA_ID = "-2+3"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFOIA_DATA_DIR", str(tmp_path / "data"))
    for var in (
        "OPENFOIA_TOR",
        "OPENFOIA_TOR_HOST",
        "OPENFOIA_TOR_PORT",
        "OPENFOIA_NARA_API_KEY",
        "CATALOG_API_KEY",
        "OPENFOIA_MUCKROCK_TOKEN",
        "OPENFOIA_API_DATA_GOV_KEY",
        "OPENFOIA_GOVINFO_API_KEY",
        "OPENFOIA_OPENSANCTIONS_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def _entity(source, i=0, *, hostile=False):
    if hostile:
        return RecordEntity(
            entity_type="DOCUMENT",
            name=FORMULA_TITLE,
            source=source,
            source_url=FORMULA_URL,
            identifiers={"id": FORMULA_ID},
            extra_data={"description": FORMULA_SNIPPET, "date": "2020-01-02"},
        )
    return RecordEntity(
        entity_type="DOCUMENT",
        name=f"{source} doc {i}",
        source=source,
        source_url=f"https://{source}.example/doc/{i}",
        identifiers={"id": f"{source}-{i}"},
        extra_data={"description": "a snippet", "date": "2020-01-02"},
    )


class Fake:
    """A records adapter stand-in."""

    def __init__(self, name, *, hostile=False, error=False):
        self.name = name
        self.hostile = hostile
        self.error = error
        self.credentials_withheld = False

    async def search(self, query, **kwargs):
        if self.error:
            return SearchResult(self.name, query, 0, [], error="HTTP 503 from upstream")
        entities = [_entity(self.name, i, hostile=self.hostile) for i in range(2)]
        return SearchResult(self.name, query, len(entities), entities)


@pytest.fixture
def registry(monkeypatch):
    """registry(name=dict(Fake kwargs)): install fakes as the whole records registry."""

    def install(**spec):
        monkeypatch.setattr("openfoia.records.list_sources", lambda: sorted(spec))
        monkeypatch.setattr(
            "openfoia.records.get_adapter",
            lambda name, *, egress=None, api_data_gov_key=None: Fake(name, **spec[name]),
        )

    return install


def _assert_contract_rows(rows, *, extra=()):
    assert rows, "no rows to check"
    for row in rows:
        assert list(row) == [*FIELDS, *extra]
        assert row["schema_version"] == SCHEMA_VERSION
        assert ISO_UTC.match(row["retrieved_at"]), row["retrieved_at"]
        assert row["egress"] in results.EGRESS_VALUES


def _csv(text):
    return list(csv.reader(io.StringIO(text)))


def _assert_neutralised(cells):
    """No cell starts a formula or carries a control character."""
    for cell in cells:
        assert cell.lstrip(" \t")[:1] not in ("=", "+", "-", "@") or cell == "-", cell
        assert all(ch.isprintable() or ch in " \t" for ch in cell), repr(cell)
    joined = "\n".join(cells)
    assert "'" + FORMULA_TITLE in joined
    assert "'" + FORMULA_SNIPPET in joined
    assert "\x1b" not in joined and "\x07" not in joined


# --- the contract itself ----------------------------------------------------------


def test_documented_fields_match_the_code_in_order():
    """docs/SEARCH_RESULTS.md lists exactly FIELDS, numbered in the same order."""
    rows = re.findall(r"^\| (\d+) \| `(\w+)` \|", DOC.read_text(encoding="utf-8"), re.M)
    assert [int(n) for n, _ in rows] == list(range(1, len(FIELDS) + 1))
    assert tuple(name for _, name in rows) == FIELDS
    assert f"Currently `{SCHEMA_VERSION}`" in DOC.read_text(encoding="utf-8")


def test_build_row_has_every_field_in_order_and_refuses_rows_without_provenance():
    row = results.build_row(
        source="sec", query="Acme", retrieved_at="2026-01-02T03:04:05Z", egress="tor"
    )
    assert list(row) == list(FIELDS)
    assert row["schema_version"] == SCHEMA_VERSION
    assert row["title"] == row["snippet"] == "" and row["id"] is None
    for bad in (
        {"egress": "vpn"},
        {"egress": None},
        {"retrieved_at": "2026-01-02 03:04:05"},
        {"retrieved_at": None},
        {"credentials": "maybe"},
    ):
        kwargs = {
            "source": "sec",
            "query": "q",
            "retrieved_at": "2026-01-02T03:04:05Z",
            "egress": "direct",
            **bad,
        }
        with pytest.raises(ValueError):
            results.build_row(**kwargs)


@pytest.mark.parametrize(
    "value,expected", [(0.5, 0.5), (1, 1.0), (0, 0.0), (True, None), (1.5, None), ("0.9", None)]
)
def test_confidence_is_only_a_real_score(value, expected):
    row = results.build_row(
        source="s", query="q", retrieved_at="2026-01-02T03:04:05Z", egress="local", confidence=value
    )
    assert row["confidence"] == expected


def test_every_registered_adapter_entity_builds_a_contract_row():
    """Generic: any adapter's RecordEntity works, including sources added later."""
    for source in list_sources():
        adapter = get_adapter(source)
        entity = RecordEntity(entity_type="ORGANIZATION", name="Acme", source=source)
        row = results.entity_row(
            entity,
            source=source,
            query="Acme",
            egress="direct",
            retrieved_at="2026-01-02T03:04:05Z",
            adapter=adapter,
        )
        assert list(row) == list(FIELDS), source
        assert row["credentials"] in results.CREDENTIAL_VALUES, source


def test_credentials_say_personal_withheld_or_none():
    from openfoia.records.fec import FECAdapter
    from openfoia.records.muckrock import MuckRockAdapter

    tor = EgressPolicy(mode=EgressMode.TOR)
    state = results.credential_state
    assert state(MuckRockAdapter(api_key="tok"), "direct") == "personal"
    assert state(MuckRockAdapter(api_key="tok", egress=tor), "tor") == "withheld"
    assert state(MuckRockAdapter(), "direct") == "none"
    assert state(FECAdapter(), "direct") == "none"  # the shared DEMO_KEY is not personal
    assert state(FECAdapter(api_key="mine"), "direct") == "personal"
    assert state(MuckRockAdapter(api_key="tok"), "local") == "none"  # nothing sent
    assert state(object(), "direct") is None  # not a records adapter: not recorded
    assert state(None, "direct") is None


def test_csv_cell_neutralises_formulas_and_control_characters():
    assert results.csv_cell("=1+1") == "'=1+1"
    assert results.csv_cell("  @x") == "'  @x"
    assert results.csv_cell("+x") == "'+x"
    assert results.csv_cell("-x") == "'-x"
    assert results.csv_cell("-") == "-"
    assert results.csv_cell("a\x1b[31mb\x00") == "a[31mb"
    assert results.csv_cell(None) == ""
    assert results.csv_cell(0.8) == "0.8"


# --- openfoia search ------------------------------------------------------------------


def test_search_json_rows_are_exactly_the_contract(registry):
    registry(documentcloud={}, sec={})
    result = runner.invoke(app, ["search", "Acme Corp", "--json", "--yes"])
    assert result.exit_code == 0, result.stderr
    rows = json.loads(result.stdout)["results"]
    _assert_contract_rows(rows)
    assert {r["query"] for r in rows} == {"Acme Corp"}
    assert {r["egress"] for r in rows} == {"direct"}
    assert {r["confidence"] for r in rows} == {None}
    assert rows[0]["id"] == "documentcloud-0" and rows[0]["date"] == "2020-01-02"


def test_search_csv_stdout_is_only_csv_with_the_contract_columns(registry):
    registry(documentcloud={"hostile": True}, sec={})
    result = runner.invoke(app, ["search", "Acme", "--csv", "-", "--yes"])
    assert result.exit_code == 0, result.stderr

    lines = _csv(result.stdout)
    assert lines[0] == list(FIELDS)
    assert len(lines) == 5 and all(len(line) == len(FIELDS) for line in lines)
    # Everything else went to stderr.
    assert "WARNING" in result.stderr and "Sources (" in result.stderr
    assert "WARNING" not in result.stdout and "Sources (" not in result.stdout
    _assert_neutralised([c for line in lines for c in line])
    first = dict(zip(FIELDS, lines[1], strict=True))
    assert first["schema_version"] == str(SCHEMA_VERSION)
    assert first["id"] == "'" + FORMULA_ID
    assert first["url"] == "'+http://evil.example/]0;owned"
    assert first["query"] == "Acme" and first["egress"] == "direct"


def test_search_csv_and_json_carry_the_same_rows(registry, tmp_path):
    registry(documentcloud={}, sec={})
    out = tmp_path / "hits.csv"
    result = runner.invoke(app, ["search", "Acme", "--csv", str(out), "--json", "--yes"])
    assert result.exit_code == 0, result.stderr
    rows = json.loads(result.stdout)["results"]
    lines = _csv(out.read_text(encoding="utf-8"))
    assert lines[0] == list(FIELDS)
    assert lines[1:] == [[results.csv_cell(v) for v in results.csv_values(r)] for r in rows]
    assert out.resolve() in recorded_exports()  # outside the data dir: purge must find it


def test_search_csv_with_an_errored_source_still_writes_and_says_incomplete(registry):
    registry(documentcloud={}, sec={"error": True})
    result = runner.invoke(app, ["search", "Acme", "--csv", "-", "--yes"])
    assert result.exit_code == 2
    assert _csv(result.stdout)[0] == list(FIELDS)
    assert "CSV is incomplete" in result.stderr


def test_search_json_with_csv_to_stdout_is_refused_before_anything_is_sent(registry):
    registry(documentcloud={})
    result = runner.invoke(app, ["search", "Acme", "--csv", "-", "--json", "--yes"])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "both write to stdout" in result.stderr


# --- records search ---------------------------------------------------------------------


def _one_adapter(monkeypatch, *, hostile=False):
    monkeypatch.setattr(
        "openfoia.records.get_adapter", lambda source, **_: Fake(source, hostile=hostile)
    )


def test_records_search_json_rows_are_exactly_the_contract(monkeypatch):
    _one_adapter(monkeypatch)
    result = runner.invoke(app, ["records", "search", "Acme", "-s", "sec", "--json"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    _assert_contract_rows(rows)
    assert {r["source"] for r in rows} == {"sec"} and {r["query"] for r in rows} == {"Acme"}


def test_records_search_rank_adds_score_after_the_contract(monkeypatch):
    _one_adapter(monkeypatch)
    result = runner.invoke(
        app, ["records", "search", "Acme", "-s", "sec", "--json", "--rank", "doc"]
    )
    assert result.exit_code == 0, result.output
    _assert_contract_rows([json.loads(x) for x in result.stdout.splitlines()], extra=("score",))


def test_records_search_all_sources_json_rows_are_exactly_the_contract(registry):
    registry(documentcloud={}, sec={})
    result = runner.invoke(app, ["records", "search", "Acme", "--all-sources", "--json"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    _assert_contract_rows(rows)
    assert [r["source"] for r in rows] == ["documentcloud"] * 2 + ["sec"] * 2


@pytest.mark.parametrize("source", ["sec", "documentcloud", "muckrock", "futuresource"])
def test_records_search_csv_leads_with_the_contract_and_neutralises(monkeypatch, source):
    _one_adapter(monkeypatch, hostile=True)
    monkeypatch.setattr("openfoia.records.list_sources", lambda: [source])
    result = runner.invoke(app, ["records", "search", "Acme", "-s", source, "--csv", "-"])
    assert result.exit_code == 0, result.output

    lines = _csv(result.stdout)  # stdout holds the CSV and nothing else
    assert lines[0][: len(FIELDS)] == list(FIELDS)
    assert len(lines[0]) > len(FIELDS)  # then the source table's own columns
    assert len(lines) == 3 and all(len(line) == len(lines[0]) for line in lines)
    _assert_neutralised([c for line in lines for c in line])
    row = dict(zip(FIELDS, lines[1], strict=False))
    assert row["source"] == source and row["egress"] == "direct" and row["query"] == "Acme"
    assert ISO_UTC.match(row["retrieved_at"])


def test_records_search_csv_file_is_recorded_for_purge(monkeypatch, tmp_path):
    _one_adapter(monkeypatch)
    out = tmp_path / "r.csv"
    result = runner.invoke(app, ["records", "search", "Acme", "-s", "sec", "--csv", str(out)])
    assert result.exit_code == 0, result.output
    assert _csv(out.read_text(encoding="utf-8"))[0][: len(FIELDS)] == list(FIELDS)
    assert out.resolve() in recorded_exports()


# --- agent and MCP ------------------------------------------------------------------------


def test_agent_tool_rows_are_exactly_the_contract(registry):
    registry(documentcloud={}, sec={})
    agent = OpenFOIAAgent(db_session=None, config={"allow_network": True})
    out = asyncio.run(agent._search_records({"query": "Acme", "confirmed": True}))
    _assert_contract_rows(out["results"])
    direct = asyncio.run(search_records({"query": "Acme", "confirmed": True}, allow_network=True))
    assert [list(r) for r in direct["results"]] == [list(FIELDS)] * 4


def test_mcp_tool_rows_are_exactly_the_contract(registry):
    registry(documentcloud={}, sec={})
    opts = M.ServerOptions(allow_network=True)
    out, is_error = asyncio.run(
        M.call_tool("openfoia_search", {"query": "Acme", "confirmed": True}, opts)
    )
    assert not is_error, out
    sent = json.loads(M.dumps(out))  # exactly what the client receives
    _assert_contract_rows(sent["results"])


# --- crossref ---------------------------------------------------------------------------


@pytest.fixture
def one_subject(monkeypatch, tmp_path):
    from contextlib import contextmanager

    db_file = tmp_path / "data.db"
    db_file.write_text("")
    entity = SimpleNamespace(
        entity_type=EntityType.PERSON,
        raw_text="Olu Sample",
        normalized_text="Olu Sample",
        confidence=0.95,
        context="",
    )

    class Query:
        def filter(self, *a, **k):
            return self

        def join(self, *a, **k):
            return self

        def all(self):
            return [entity]

    @contextmanager
    def session(*a, **k):
        yield SimpleNamespace(query=lambda _model: Query())

    monkeypatch.setattr("openfoia.db.get_db_path", lambda *a, **k: db_file)
    monkeypatch.setattr("openfoia.db.get_session", session)


def test_crossref_csv_leads_with_the_contract(one_subject):
    result = runner.invoke(
        app,
        [
            "crossref",
            "--sources",
            "opensanctions-local",
            "--opensanctions-data",
            str(OS_FIXTURE),
            "--csv",
            "-",
        ],
    )
    assert result.exit_code == 0, result.stderr
    lines = _csv(result.stdout)  # only CSV on stdout
    assert lines[0] == [*FIELDS, "Entity", "Type", "Source", "Match", "Details", "URL"]
    assert len(lines) >= 2
    row = dict(zip(FIELDS, lines[1], strict=False))
    assert row["schema_version"] == str(SCHEMA_VERSION)
    assert row["source"] == "opensanctions-local"
    assert row["query"] == "Olu Sample"
    assert row["egress"] == "local"  # screened on this machine, nothing sent
    assert ISO_UTC.match(row["retrieved_at"])
    assert float(row["confidence"]) == 1.0  # a real score from the source
    assert "Cross-Reference Report" in result.stderr


def test_crossref_csv_neutralises_formulas(one_subject, monkeypatch, tmp_path):
    hit = CrossRefHit(
        source="icij",
        entity_name="Olu Sample",
        match_type="partial",
        details=FORMULA_TITLE,
        url=FORMULA_URL,
        extra={"node_id": FORMULA_SNIPPET},
        retrieved_at="2026-01-02T03:04:05Z",
    )

    async def fake_crossref(entities, **kwargs):
        res = CrossRefResult("Olu Sample", "person", [hit], ["icij"], {"icij": "matched"})
        return CrossRefReport([res], 1, 1, 1, ["icij"])

    monkeypatch.setattr("openfoia.crossref.crossref_entities", fake_crossref)
    out = tmp_path / "hits.csv"
    result = runner.invoke(
        app, ["crossref", "--sources", "icij", "--icij-data", str(tmp_path), "--csv", str(out)]
    )
    assert result.exit_code == 0, result.output
    lines = _csv(out.read_text(encoding="utf-8"))
    cells = [c for line in lines for c in line]
    for cell in cells:
        assert cell.lstrip(" \t")[:1] not in ("=", "+", "-", "@") or cell == "-", cell
        assert all(ch.isprintable() or ch in " \t" for ch in cell), repr(cell)
    row = dict(zip(FIELDS, lines[1], strict=False))
    assert row["title"] == "'" + FORMULA_TITLE
    assert row["egress"] == "local" and row["retrieved_at"] == "2026-01-02T03:04:05Z"
    assert out.resolve() in recorded_exports()


def test_crossref_stamps_retrieved_at_on_every_hit():
    from openfoia.crossref import crossref_entities

    subject = SimpleNamespace(
        entity_type=EntityType.ORGANIZATION,
        normalized_text="Fictional Shipping Limited",
        confidence=0.9,
    )
    report = asyncio.run(
        crossref_entities(
            [subject], sources=["opensanctions-local"], opensanctions_data_dir=str(OS_FIXTURE)
        )
    )
    hits = [h for r in report.results for h in r.hits]
    assert hits and all(ISO_UTC.match(h.retrieved_at) for h in hits)
