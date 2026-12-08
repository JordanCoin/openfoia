# Search results: the fields every result carries

Every search output in OpenFOIA builds its rows with one function
(`openfoia/results.py`), so a spreadsheet and an agent's JSON carry the same
fields in the same order. Any result can be cited, and traced back to the
source that returned it, the moment this machine received it and the network
route the request took.

These outputs follow it:

| Output | Format |
|---|---|
| `openfoia search --json` | `results` in the JSON object |
| `openfoia search --csv FILE` (or `-` for stdout) | one CSV row per result |
| `openfoia records search --json` | one JSON object per line |
| `openfoia records search --csv FILE` | one CSV row per result, then that source's own columns |
| `openfoia crossref --csv FILE` | one CSV row per hit, then crossref's own columns |
| Agent tool `search_records` | `results` in the reply, the same object as `openfoia search --json` |
| MCP tool `openfoia_search` | the same as `search_records` |

`records search --raw` is the exception: it prints each adapter's full record
as it came, not this contract.

## Fields

In this order. In JSON an empty value is `null`; in CSV it is an empty cell.
`title`, `snippet` and `query` are always strings (`""` when empty).

| # | Field | Meaning | Empty when |
|---|---|---|---|
| 1 | `schema_version` | The version of this contract the row follows. Currently `1`. | Never. |
| 2 | `source` | The source that returned the result: the records source name (`sec`, `documentcloud`, `nonprofits`...), or the crossref source (`icij`, `opensanctions-local`...). | Never. |
| 3 | `id` | The source's own identifier for the record: what `openfoia records fetch` takes. | The source gives none. Always empty for crossref, which does not keep one. |
| 4 | `title` | The record's name or title as the source gave it. For crossref, the match details line (crossref keeps no separate title). | The source gave none. |
| 5 | `url` | Where the record can be seen at the source. | The source gives none. |
| 6 | `snippet` | Up to 200 characters the source returned about the record: a highlighted passage, a description or a summary. | The source gave none. Always empty for crossref. |
| 7 | `date` | The record's own date as the source gave it (filed, published, created), in the source's format. Not when it was retrieved. | The record has none. Always empty for crossref. |
| 8 | `type` | The record's type as OpenFOIA normalised it (`DOCUMENT`, `ORGANIZATION`, `PERSON`...). | Not known. Always empty for crossref. |
| 9 | `query` | The search term this machine sent to the source (or looked up locally). For crossref, the subject name that was checked. | The search used only filters (`--docket`, `--ancestor`). Filters are not recorded here. |
| 10 | `retrieved_at` | When this machine finished receiving the source's answer, in UTC: `YYYY-MM-DDTHH:MM:SSZ`. See below. | Never. |
| 11 | `egress` | How the request travelled: `tor`, `direct`, `local` or `loopback`. See below. | Never. |
| 12 | `credentials` | `personal`: your own API key or token went with the request, and it identifies you to that provider whatever the route. `withheld`: you have one, but it was not sent because the route is Tor. `none`: no personal key was sent (a shared demo key may have been). | Not recorded. Always empty for crossref. |
| 13 | `confidence` | A match score from 0 to 1, only when the source gives a real one (today: OpenSanctions; offline screening gives 1.0 for a whole-name match and 0.8 for an alias). | Every other source. OpenFOIA never invents a score. |

Some outputs add fields after these thirteen, never before or between them:

- `records search --rank` adds `score`, the number of times your `--rank`
  keywords appear in the title and snippet. It is a keyword count, not a
  confidence.
- `records search --csv` adds the columns of that source's terminal table
  (for SEC: `Company`, `Filing`, `Date`, `CIK`, `URL`), under the names it
  always had, so a spreadsheet that looks columns up by name keeps working.
- `crossref --csv` adds its previous columns: `Entity`, `Type` (the subject
  checked and its type), `Source`, `Match`, `Details`, `URL`.

## `egress`

- `tor`: the request went through the Tor proxy. The source saw a Tor exit
  address, not your IP. It still saw the query: Tor hides who is asking, not
  what is asked.
- `direct`: the request went from this machine's own IP address, which the
  source (and every network in between) could see.
- `local`: the answer came from data on this machine (for example the
  OpenSanctions bulk file, or ICIJ files in crossref). Nothing was sent.
- `loopback`: the request went to a service on this machine, the `web`
  source's own SearXNG, which then sent the query to the search engines by
  whatever route it is configured with. OpenFOIA cannot see or check that
  route: it is `tor` only if you set SearXNG up to use Tor (see
  [GUIDE.md](GUIDE.md), "Web search").

It records the route OpenFOIA used for the request. It does not prove what a
network in between did; see [THREAT_MODEL.md](THREAT_MODEL.md).

## `retrieved_at`

It asserts one thing: by this machine's clock, this is when the source's
answer finished arriving (for a source read in pages, when the last page
arrived; for crossref, when the source answered about that subject).

It does not assert:

- that the clock was right: it is the local clock, converted to UTC;
- when the source created or last changed the record (that is `date`, when
  the source gives one);
- that the record still says this, or still exists, at the source;
- that the record is true. Results are third-party data.

When you cite a result, cite `url` and `retrieved_at` together, and keep the
`query` and `egress` with your notes if how you found it matters.

## Safety of the values

Values are kept as the source sent them, and made safe for where they go:

- Terminal output removes control characters and escape sequences.
- JSON is printed ASCII-only, so no raw control bytes reach a pipe.
- Every CSV cell has control characters removed, and a cell that starts with
  `=`, `+`, `-` or `@` gets a leading `'`, so a spreadsheet shows it as text
  instead of running it as a formula. A bare `-` placeholder is left alone.
- `--csv -` writes only CSV to stdout; warnings, prompts and status go to
  stderr.
- A CSV written outside the data directory is recorded so `openfoia purge`
  finds and removes it (see THREAT_MODEL.md, "Secure delete").

## Versioning

`schema_version` is on every row rather than once in a JSON envelope, because
rows travel alone: JSON lines are read one at a time, CSV rows are pasted
into other sheets, and an agent copies single results into its notes. A row
that is cited should say which contract it follows.

The version changes when a field is renamed, removed, reordered or changes
meaning, and when one is added to the thirteen (readers may count columns).
Fields that particular outputs add after the thirteen, listed above, do not
change it.
