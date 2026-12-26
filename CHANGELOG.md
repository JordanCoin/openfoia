# Changelog

All notable changes to OpenFOIA are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries before 4.0.0 are backfilled from git history and are summaries, not
exhaustive lists.

## [Unreleased]

### Added

- Physical mail without an account: with `OPENFOIA_MAIL_PROVIDER=mailmanapi`,
  `openfoia request send -m mail` drafts the letter at MailmanAPI and prints a
  private link, where you check it and pay by card (Certified Mail with an
  electronic return receipt). Nothing is mailed or charged before that. Lob
  stays the default. In Tor mode the call goes through Tor or is not made.
- Mailed letters made from a template (`-t standard`) are no longer wrapped in a
  second letter with its own greeting, fee waiver and signature, and no longer
  print `**` marks. This applies to Lob too.
- `openfoia request mark <request> sent` records a request you sent outside
  `request send`, and starts its clock.
- A `web` source: general web search through a SearXNG instance you choose
  (`OPENFOIA_SEARXNG_URL`, or `"records": {"searxng_url": ...}` in
  config.json). It works in `openfoia search`, `records search -s web`, the
  agent's `search_records` tool and the MCP server's `openfoia_search`, with
  the same warning, consent and Tor gates. There is no default instance,
  because whoever runs it sees every query; without one, `web` is skipped and
  nothing is sent. The warning names the instance and says who sees what. In
  Tor mode an instance on the internet is reached through Tor and a `.onion`
  inside Tor; a `.onion` is refused in direct mode. A SearXNG on your own
  machine contacts the engines itself, so OpenFOIA's Tor route does not
  cover it: in Tor mode it is refused until you set
  `OPENFOIA_SEARXNG_USES_TOR=1` to say SearXNG uses Tor (OpenFOIA cannot
  check this), and its rows say `"egress": "loopback"`. Rate limits, bot
  checks, JSON turned off, redirects and failed engines are reported as
  errors, never as "no results". Public instances mostly refuse scripts: on
  2026-12-08 six of six tried refused OpenFOIA, so docs/GUIDE.md ("Web
  search") shows how to run your own. Only the error answers were seen live;
  the JSON answer, Tor and `.onion` paths are tested against mocks.
- `openfoia records fetch <URL> -s web` stores the text of one web page you
  choose (a search result) in the database and the active case. It never
  fetches anything on this machine or your local network, checks every
  redirect the same way, refuses `.onion` outside Tor, accepts only HTML or
  text up to 10 MB, and keeps only the text: the page is never displayed.
  Search results are never fetched automatically.
- One set of fields for every search result, so any result can be cited and
  traced to its source, when it was received and the network route it took.
  `openfoia search` (`--json`, `--csv`), `records search` (`--json`,
  `--csv`), `crossref --csv` and the agent and MCP search tools all build
  their rows with the same code: `schema_version`, `source`, `id`, `title`,
  `url`, `snippet`, `date`, `type`, `query`, `retrieved_at` (UTC), `egress`
  (`tor`, `direct` or `local`), `credentials` (`personal`, `withheld` or
  `none`: whether your own API key went with the request) and `confidence`.
  docs/SEARCH_RESULTS.md says what each field means, when it is empty, and
  what `retrieved_at` does and does not assert.
- `openfoia search --csv FILE` (or `--csv -` for stdout, which then carries
  only CSV) writes the same rows as `--json`. Cells that would run as a
  spreadsheet formula are prefixed with `'` and control characters are
  removed, as in every other CSV export, and a file written outside the data
  directory is recorded so `openfoia purge` removes it.
- `openfoia agency sync` fills the agency list from the FOIA.gov directory
  (Department of Justice): every active federal FOIA office, about 400
  components, with its FOIA email, fax, mailing address and portal, and the
  median days it took to answer simple and complex requests in its latest
  annual report, which `agency info` now shows. It asks first, downloads the
  whole directory (about 13 requests; no search terms are sent) and works
  offline afterwards. Contact details already stored are kept; where FOIA.gov
  differs the sync lists the difference, and `--overwrite` replaces them.
  Components sharing an abbreviation (22 are "OIG") are kept apart and named
  with their agency. A personal api.data.gov key is used directly and never
  over Tor, where the shared `DEMO_KEY` is sent instead.
- Open-data portals as records sources (issue #55). `ckan` searches datasets
  on CKAN portals worldwide (data.gov.uk, open.canada.ca, data.gov.au,
  data.gov.ie, opendata.swiss, data.humdata.org, open.africa and others);
  `socrata` searches the Socrata portals that host most US state and city
  data. No key needed. `records fetch` stores a dataset's record (publisher,
  license, dates, description, and its files or export links) in the active
  case; the data files themselves are not downloaded.
  - You choose the CKAN portals (`records.ckan_portals` in config.json,
    `OPENFOIA_CKAN_PORTALS`, or `--portal` for one command; default
    data.humdata.org, open.africa and data.gov.uk, at most 10). Each one
    receives the query. Socrata queries go only to Socrata's catalog,
    api.us.socrata.com (or api.eu.socrata.com), never to the portals.
  - `records search`, `--all-sources` and `openfoia search` name every host
    that will receive the query before sending it; the agent and MCP previews
    list them under `hosts`. Agents cannot choose or add portals.
  - `openfoia search` without `--source` now includes both, so by default a
    query also reaches the three CKAN portals and api.us.socrata.com. Set
    `"ckan_portals": []` to leave CKAN out.
  - Portals must be HTTPS host names (no IP address, port, user name or
    local-network name). In direct mode every address must be public and the
    connection is pinned to it. Redirects are not followed, responses over
    20 MB are refused, and an error or HTML page is reported as an error,
    never as "no results". One failing CKAN portal does not hide the others'
    results, but the search exits non-zero.

### Changed

- `records search --csv` now starts with the search-result fields and puts
  that source's table columns after them, under the same names as before. A
  spreadsheet that reads columns by name still finds them; one that reads
  them by position must skip the first 13.
- `crossref --csv` now starts with the search-result fields (`query` is the
  subject name checked, `title` the match details, `egress` `local` for ICIJ
  and offline OpenSanctions) and keeps its previous columns (`Entity`,
  `Type`, `Source`, `Match`, `Details`, `URL`) after them.
- `records search --json` lines now have the search-result fields. `created`
  is now `date`, `pages` is no longer included (it stays in `--csv` and
  `--raw` for DocumentCloud), and `source` is the name you search with
  (`nonprofits`, not `propublica_nonprofit`), so `records fetch --from` now
  picks up nonprofit results. `--rank` still adds `score`, after the other
  fields.
- `openfoia search --json` and the agent and MCP search tools: every result
  now has `confidence`, `null` unless the source gives a real score (only
  OpenSanctions does). Before, the key was left out. Results also gain
  `schema_version`, `query` and `credentials`.
- Tests compare the database revision with the newest migration instead of a
  hard-coded number (`openfoia.db.schema_head()`).

## [5.1.0] - 2026-11-19

This release makes OpenFOIA more useful outside the United States and closes
three gaps in Tor mode and deleted-data handling. New: an opt-in multilingual
entity model (`--ner-model multilingual`) for documents not in English; OCCRP
Aleph, UK Companies House and OpenSanctions as records sources (OpenSanctions
also fully offline from its bulk file). In Tor mode, `request send` now sends
email, fax and mail through Tor or not at all, where it used to warn and send
directly. Deleted text is now overwritten in the database file, its journal
and the full-text index, and direct-mode downloads are pinned against DNS
rebinding. Read the Security section for what each of these does not cover.
Aleph and Companies House need personal API keys, which identify you to the
provider and are never sent over Tor; their logged-in responses have not yet
been checked against the live services. The first run after upgrading merges
the full-text index once (migration 009), which can take a few seconds on a
large database.

### Added

- A multilingual model for entity extraction. The GLiNER tier can now use
  `fastino/gliner2-multi-v1` instead of the English-only default: `openfoia
  install-extras ner-multilingual`, then `analyze extract --ner-model
  multilingual`, `OPENFOIA_NER_MODEL=multilingual`, or `"entities":
  {"ner_model": "multilingual"}` in config.json. On 26 machine-written news
  sentences in 13 languages (not yet reviewed by native speakers) it found 54
  of 68 names exactly where the English model found 35. It needs about 1 GB more RAM (about 3.0 GB peak) and a one-time
  1.25 GB download. The default does not change. See docs/GUIDE.md,
  "Documents not in English".
- When the English model is selected and a document is mostly in a non-Latin
  script or clearly not in English, `analyze extract` prints one notice
  suggesting the multilingual model, and the agent's `extract_entities`
  result carries it. It never switches or downloads by itself.
- `analyze runs` names the model that produced each run (English or
  multilingual).
- OpenSanctions is a records source (`--source opensanctions`), so
  `openfoia search`, `records search`, `records fetch` and the agent and MCP
  search tools reach sanctions lists and politically exposed persons. Each
  result names its lists, topics (sanction, PEP, crime...), countries and
  match score; `openfoia search --json` rows from OpenSanctions carry that
  score as `confidence` (no other source has a real score, so no other row
  has the field). `records fetch <id> --source opensanctions` stores the
  entity in the active case as text plus a FollowTheMoney-shaped entity.
- Offline OpenSanctions screening by default once the bulk file is on disk:
  `openfoia records opensanctions-data --download` (asks first; about 480 MB
  from data.opensanctions.org, size and SHA-1 checked against the published
  index, the old file kept until the new one verifies). With the file present
  `openfoia search` lists OpenSanctions as searched on this machine, not as
  contacted, and asks for no confirmation; `crossref` uses the file without
  `--opensanctions-data`. `openfoia records opensanctions-data` alone shows
  what is on disk. Offline matching is on whole names and aliases only, so an
  offline search with no match says that it is not proof the name is not
  listed.
- `records search -s aleph` and `records fetch -s aleph`: OCCRP Aleph (Aleph
  Pro), company registries, leaks, court records and other datasets as
  FollowTheMoney entities. `--type` filters by kind (person, company,
  organization, vessel, document and others) and `-j` by country code; results
  that do not match a filter are dropped locally, so a filter Aleph ignores
  never shows unfiltered results. `records fetch <entity id>` stores the
  entity and its neighbours (directors, owners, linked entities) as a document
  in the active case and imports them into the entity graph through the
  FollowTheMoney importer. Needs a personal API key in
  `OPENFOIA_ALEPH_API_KEY` (environment only): Aleph refused searches without
  one when checked on 2026-11-19. Accounts are reviewed by OCCRP. The key
  identifies you to OCCRP, which can link your searches to your account, so it
  is never sent over Tor and Aleph is skipped in Tor mode. OCCRP's terms allow
  journalism use only. OpenFOIA limits itself to 30 requests a minute and 500
  a day (`OPENFOIA_ALEPH_IGNORE_BUDGET=1` lifts this); OCCRP publishes no
  number.
- `records search -s companieshouse` and `records fetch -s companieshouse`:
  UK Companies House companies, officers (`-t officer`), persons with
  significant control (owners) and filing history. `records fetch <company
  number>` stores the company with its officers, owners and filings and
  imports them, with directorships and ownerships, into the entity graph;
  `officer:<id>` stores one person's appointments. Needs a free API key from a
  Companies House account in `OPENFOIA_COMPANIES_HOUSE_API_KEY` (environment
  only). The key belongs to your account and identifies you to Companies
  House, so it is never sent over Tor and the source is skipped in Tor mode.
  Requests are counted locally against Companies House's 600 per 5 minutes; a
  company fetch is 4 requests.
- `openfoia search` includes both sources when their key is set, and reports
  them as skipped, with the reason, when it is not or when Tor is on.

### Changed

- CI and release workflows use `actions/checkout` v7.0.1 and
  `actions/setup-python` v7.1.0 (pinned by commit SHA), which run on Node 24;
  the pinned v4/v5 were on the deprecated Node 20 runtime.
- OpenSanctions API checks use `POST /match/default` (a real match score;
  the name goes in the request body, which OpenSanctions does not log)
  instead of `GET /search/default`, whose URLs it keeps in logs for 90 days
  and whose results carry no score, so crossref's old score filter dropped
  every API result. Crossref and the records adapter share this one code path.
- Without a usable OpenSanctions key (none set, or withheld over Tor) no
  request is sent at all; crossref lists the source as not contacted and
  still reports it as errored. Crossref hits link to the entity's page
  instead of a search URL containing the name.

### Fixed

- In Tor mode, entity extraction no longer downloads an uncached GLiNER model
  (English or multilingual) straight from huggingface.co, which would show your
  real IP. It says so once and continues with the other tiers; download the
  model once with Tor off, then extract again.
- Tier-2 model downloads stay on the stick in portable mode for every entry
  point (agent, MCP and web server too), not only the CLI. The download
  notice names the model and its measured size.

### Security

- In Tor mode, `request send` used to warn that email, fax and physical mail
  go directly, not through Tor, and then send anyway (without asking, when not
  run in a terminal). Now all three go through Tor or are not sent. Email goes
  over SMTP through the Tor SOCKS proxy, with the mail server's name resolved
  at the exit and STARTTLS still checking its certificate. Fax and mail call
  the Twilio and Lob APIs through Tor (this needs `openfoia install-extras
  tor`; without it they refuse). `request send` checks that Tor is running
  before sending, and a send that Tor or the provider refuses fails instead of
  being retried directly. Many mail providers refuse Tor: the new `--direct`
  flag sends one request without Tor, from your real IP address, and says so
  (`--tor` forces Tor for one run). SendGrid is not used in Tor mode. Tor
  hides your IP address from the provider; your login or API key and the name
  on the request still identify you to it.
- Twilio and Lob are now called over their REST APIs instead of their Python
  SDKs, which made their own connections outside OpenFOIA's network settings.
  A fax or letter that was sent but got no answer (a timeout, more likely over
  Tor) is reported as possibly accepted, with a warning to check the Twilio or
  Lob dashboard before sending again; a failure to connect says nothing was
  sent.
  The `fax` extra no longer installs `twilio`, and the `mail` extra installs
  nothing.
- Deleted database content is now overwritten. Every database connection
  turns on SQLite's `secure_delete`, so deleted rows are zeroed instead of left
  in free pages. SQLite's rollback journal, which receives a copy of what a
  write deletes, is kept as a file (`journal_mode=PERSIST`) and overwritten
  with zeros after every session, instead of being deleted by SQLite with that
  copy still on disk. After page text is deleted or replaced, the full-text
  index is merged so the old words go too; the deleting transaction records
  that the merge is owed, so a merge that is interrupted or blocked by another
  process is done by the next session. Temporary tables and sorts stay in
  memory. Overwriting cannot reach SSD wear-levelling or copy-on-write
  filesystem copies, and content deleted by earlier versions is not
  retroactively zeroed; see docs/THREAT_MODEL.md (Known Limitations 2 and 6).
  Ingest is about 15% slower; deleting or replacing a document's pages takes
  longer on large databases (0.3 s at 10,000 pages on the test machine).
- Records downloads in direct mode are now pinned to the address that was
  checked. The download's host name used to be checked for public addresses
  and then resolved again for the connection, so a DNS server could answer a
  public address to the check and 127.0.0.1 to the download (DNS rebinding).
  The name is now resolved once, in the connection itself, every address must
  be public, and the socket goes to that address, with TLS still verified
  against the host name. This covers MuckRock, NARA, CourtListener, Federal
  Register and CIA downloads and DocumentCloud's text files, including hosts
  listed in `NO_PROXY`. Not covered: an `HTTPS_PROXY` from the environment
  (the proxy resolves the name) and Tor mode (the exit resolves it).

## [5.0.0] - 2026-11-18

This release fixes 18 security problems found by an outside audit, one of them
critical: duress mode could leave the real investigation unencrypted. Read the
Security section and do what it says for your setup. It also adds
`openfoia search` (one query to every records source), CourtListener and the
Federal Register as sources, versioned extraction runs, optional offline
semantic search, and an MCP server so AI agents can use OpenFOIA through the
same safeguards as the command line.

### Breaking changes

- The web UI no longer accepts its token in a `?token=` URL. `openfoia serve`
  opens a single-use login link; API clients send `Authorization: Bearer`.
- Exports and downloads now go to `<data dir>/exports/` by default instead of
  the current directory, so `purge` can find them.
- `openfoia init --duress-password` without a real passphrase (`--encrypt` or
  `--password`) now refuses and exits 1.
- `openfoia purge` exits 1 and lists the files when any could not be removed.
- Entity extraction asks before sending document text to an AI provider that
  is not on this machine (or needs `ai.allow_remote`), and refuses in Tor mode.
- `analyze extract --force` keeps the earlier entities as an older run instead
  of deleting them.
- `OPENFOIA_SEC_USER_AGENT` is used in direct mode only; over Tor, SEC gets the
  common browser User-Agent.

### Added

- `openfoia search "<query>"`: one query to every records source (or those
  named with `--source`), a few at a time. Each source is reported as ok, no
  results, error with the reason, or skipped with the reason; one failing does
  not stop the others. Every result carries `source`, `title`, `url`,
  `snippet`, `retrieved_at` (UTC) and `egress`. It lists the sources and the
  route and asks before sending (`--yes` skips the question). `--egress
  tor|direct` overrides `network.tor` for one run, and Tor fails closed.
  Sources that need a personal key, which is not sent over Tor (MuckRock,
  NARA), are skipped. `--json` prints one JSON document on stdout with the
  warning on stderr; `--limit` is per source; `--since YYYY-MM-DD` drops
  older results after retrieval. The agent interface has the same search as
  the `search_records` tool, which needs `allow_network` in the agent config
  and a `confirmed` call after the user saw the warning (#66).
- `openfoia mcp serve`: a local MCP server for Claude Desktop, Claude Code and
  other MCP clients, over stdin/stdout only (no network port). Optional extra:
  `openfoia install-extras mcp`; `openfoia mcp tools` lists the tools without
  it. `openfoia_search` is the agent's `search_records` (same warning, same
  JSON as `openfoia search --json`): it sends nothing unless the server was
  started with `--allow-network`, the first call only returns the warning,
  a configured Tor route cannot be switched to direct, and Tor fails closed.
  Read-only local tools: `openfoia_docs_grep` (keyword, or semantic when that
  extra and model are installed), `openfoia_read_page`, `openfoia_list_cases`,
  `openfoia_case_summary`, `openfoia_list_requests`, `openfoia_entities`. No
  tool deletes, purges, sends requests, email, fax or mail, ingests files,
  takes a file path or changes config. stdout carries only protocol messages;
  logs go to stderr without queries or document text. Everything a tool
  returns goes to the client's model provider: see `docs/THREAT_MODEL.md`
  (#66).
- `records search --source courtlistener` and `records fetch -s courtlistener`:
  federal court dockets and filings from CourtListener's RECAP archive, and
  case law (#120). `--type` picks r (dockets with matching filings, the
  default), rd (filings), d (dockets) or o (opinions); `-j` takes court ids.
  Fetching a docket id stores a docket sheet with its first page of entries,
  parties and attorneys (up to 4 API requests); `rd:<id>` stores a filing's
  text, or downloads its PDF from storage.courtlistener.com (without the
  token) and ingests it when CourtListener has no text; `op:<id>` stores an
  opinion. Needs a free personal token in `OPENFOIA_COURTLISTENER_API_KEY`
  (environment only, not config.json, not sent over Tor). Requests are counted
  locally against CourtListener's 5 a minute, 50 an hour and 125 a day: the
  minute window is waited out, an exhausted hour or day is refused with the
  time it frees up, and a 429 with a long `Retry-After` stops further requests
  until then. API strings are stripped of control characters and capped
  before they are shown or stored.
- Optional, experimental: `openfoia docs grep --semantic "<query>"` ranks
  stored pages by similarity of meaning instead of matching words (#118).
  Needs `openfoia install-extras semantic` (model2vec and sqlite-vec, about
  90 MB installed; the core install is unchanged) and a one-time model download
  with `openfoia docs embed-model`. That download is the only network step: it
  says what is sent (your IP address and the model's name, nothing from your
  documents), asks first, honours `--tor`, checks pinned SHA-256 hashes and
  stores the model in the data directory's `models/` rather than `~/.cache`.
  Embedding (`openfoia docs embed`, also done by `grep --semantic` for new
  pages) and search run offline. Models: `potion-base-8M` (English, 31 MB,
  default), `potion-retrieval-32M` (English, 131 MB), `potion-multilingual-128M`
  (101 languages, 531 MB, about 1.9 GB peak RAM).
  - Caveats: results are ranked, never "no match", so read them rather than
    count them. On a generated 1,000-page test set the default model put a
    reworded passage in its top 10 for 3 of 10 queries (keyword grep: 0 of 10);
    exact names and numbers are still a job for plain `docs grep`.
    sqlite-vec is pre-1.0; where it cannot load (for example macOS's system
    Python, which cannot load SQLite extensions) search falls back to numpy and
    says so. sqlite-vec does load inside a SQLCipher-encrypted database.
    Measurements: `docs/benchmarks/semantic-search.md`.
  - Embeddings are stored in the database next to the page text (encrypted
    with it), deleted with their page or document by database triggers, and
    removed by `openfoia docs embed --drop` or `purge`. They can leak the text
    they came from; `docs/THREAT_MODEL.md` says what is and is not covered.
- `openfoia analyze graph --view`: the graph page is reworked so a large case
  can be read.
  - People, organizations and places each have a colour and a shape. Amounts,
    dates and identifiers are small neutral marks whose names show on hover,
    when a connected entity is selected, or when zoomed in.
  - Large marks carry initials (legal forms such as LLC, Ltd, ООО, 有限公司 are
    dropped first), medium marks a type icon, small marks nothing. Marks are
    sized by connections (or mentions).
  - Groups of entities that belong together are outlined and captioned with
    their best-connected member and size.
  - Names are placed where they do not cover each other; the best-connected
    entities are always named. Zooming in shows more.
  - Hover gives a summary. Click zooms to the entity and its neighbours, shows
    the relationship type and direction beside each neighbour, lists every
    mention's source document, page and confidence, and dims the rest.
  - A table view lists the same entities with connections, mentions, documents
    and most frequent relationship types; it is sortable, follows the filters
    and the search box, and a row selects that entity in the graph.
  - Minimum-confidence filter, fit to screen (`F`), `/` to search, a search that
    finds entities hidden by a filter, light and dark themes that follow the
    system setting. Entities with no relationship are set out in a block under
    the graph. Right-to-left and CJK names are drawn with whatever fonts the
    machine has; the page ships none.
- The graph page now carries a Content-Security-Policy that blocks every
  network load and runs only its own inline script (pinned by hash).
- With mat2 installed (`apt install mat2`; preinstalled on Tails), ingest also
  cleans OpenDocument, XLSX, PPTX, EPUB, audio, video, HEIC, GIF, SVG and other
  formats the built-in stripper does not cover. mat2's result is checked with a
  second `mat2 --show`, not trusted: a broken install, an unsupported format,
  a timeout or metadata left behind are reported as not stripped (#121).
- Every outbound request now retries GET/HEAD up to 3 times on HTTP 429/503,
  connection errors and read timeouts (exponential backoff with jitter,
  honoring `Retry-After` up to 30s), and is spaced to at most 10 requests per
  second per host. Tor routing, fail-closed behavior and environment proxies
  (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`) work as before.
- `--csv PATH` (`-` for stdout) on `records search`, `request list`,
  `analyze extract`, `crossref` and `deadlines list` writes the table's columns
  as CSV for spreadsheets. Cells that would run as a spreadsheet formula are
  prefixed with `'` (#53).
- One api.data.gov key for `fec`, `govinfo` and `regulations` in `records search`
  and `crossref`: `OPENFOIA_API_DATA_GOV_KEY` or `records._api_data_gov_key` in
  config.json (the shared `DEMO_KEY` stays the default). Errors from these
  sources no longer echo the key. `network.max_attempts`
  (`OPENFOIA_NETWORK_MAX_ATTEMPTS`, default 3, 1 disables retry) sets the retry
  count for commands that read `network` config (#56).
- Federal Register source (`records search -s federalregister`): federal rules,
  proposed rules, notices and presidential documents from 1994 on, from the
  Federal Register API, with no API key. Filters: `--agency` (slug, name or a
  short name such as EPA), `--type` (rule, proposed-rule, notice,
  presidential), `--since` / `--until` (publication date) and `--docket`; the
  search term is optional when a filter is given. Results show each document's
  agencies, docket ids and the date comments close. An unknown document type
  is reported as an error, because the API answers it with zero results.
  `records fetch <document number or URL> -s federalregister` downloads the
  PDF from GovInfo (only from GovInfo or the Federal Register's
  public-inspection host) and ingests it into the active case; a PDF with no
  extractable text is kept on disk but not stored, so a later fetch retries
  it (#55).
- Extraction runs (#63). Each `analyze extract` is stored as a run with its
  backend (`llm`, `gliner`, `spacy`, `regex` or `ensemble`), model, start and
  end time, entity count and, for LLM runs, a SHA-256 of the prompt template.
  `openfoia analyze runs <doc-id>` lists a document's runs;
  `openfoia analyze extract <doc-id> --prefer-run <run-id>` makes an earlier
  run the one in use; `openfoia analyze runs <doc-id> --prune` deletes every
  other run with its entities and relationships. Database migration 008 adds
  the `extraction_runs` table and is applied automatically.

### Changed

- `analyze extract --force` no longer deletes the document's earlier
  entities: it adds a new run and keeps the old ones in the database until
  `analyze runs --prune` or `openfoia purge`. The graph, crossref, FtM export,
  case summary, web UI and agent tools use only the newest run of each
  document (or the one picked with `--prefer-run`), so a re-extracted document
  is not counted twice. Entities extracted before this release keep working;
  the first `--force` re-extraction lists them as a run with backend `unknown`.
- `analyze export` writes only relationships between the entities it exports.
- The graph page draws one node per entity (same type and label). Mentions of
  the same label with different types used to be merged into one node; they are
  now separate. The header and `analyze graph` output report entities and
  mentions separately (`Entities: 260 (319 mentions)`).
- The graph layout no longer uses random starting positions, so the same export
  opens with the same layout every time. It still cools and stops (#58).

### Fixed

- The GLiNER download notice said about 300 MB; gliner 0.2.30 downloads both
  weight formats of `urchade/gliner_medium-v2.1`, about 1.6 GB. It now says so
  (measured in `docs/benchmarks/gliner2.md`).
- **`analyze export` wrote no relationships.** It passed each link's ends as
  database ids, but the FollowTheMoney writer joins them to entities by name, so
  every relationship was dropped and the export held only the entities.
- The graph page's document reader no longer builds its text with `innerHTML`;
  it uses text nodes and elements only. A `source_url` that is not `http(s)` is
  no longer turned into a link. The page is written as UTF-8 on every platform.
- With `network.tor: true`, personal credentials still went out with records
  requests and told the server who was asking, even though the real IP was
  hidden: `OPENFOIA_MUCKROCK_TOKEN`, `OPENFOIA_NARA_API_KEY` /
  `CATALOG_API_KEY`, `OPENFOIA_GOVINFO_API_KEY`, and the crossref
  `OPENFOIA_OPENSANCTIONS_API_KEY`. Over Tor, MuckRock and OpenSanctions now
  send no key, GovInfo (and fec, regulations) use the shared `DEMO_KEY`,
  and NARA, which needs a personal key, is skipped: `records search -s nara`
  and `records fetch -s nara` exit with an explanation, and `--all-sources`
  lists it as skipped. The route line reads "via Tor, real IP hidden,
  credentials withheld" when a credential was held back. Tor still does not
  hide what you search for (#131).
- A DocumentCloud `auth_token` passed to the adapter is withheld over Tor
  too. Nothing passes one today; this closes the gap before something does.
- Local models under 8B and the qwen3 family now get a short extraction
  prompt (core entity types, no relationships; override with
  `ai.compact_prompt: true|false` or `OPENFOIA_AI_COMPACT_PROMPT`), and
  `<think>` blocks from reasoning models like qwen3 are stripped before JSON
  parsing; qwen3:8b went from unparseable output to 13 of 14 entities on the
  test letter (#59).
- Entity extraction drops full sentences, run-on lines over 80 characters,
  and OCR garbage like `EC .Orchestrating a or g-?te' 22`, and down-weights
  punctuation-heavy text and PERSON hits over 5 words (#57).
- **Ingest no longer reports a file as done when its metadata was left in.**
  `docs ingest` printed the same green check for a file it stripped and one it
  could not (an `.odt`, `.xlsx`, legacy `.doc`, or a PDF it could not open),
  and directory ingest printed nothing per file. Each file now says what
  happened to its stored copy (`stripped 4 metadata fields`, `plain text, no
  embedded metadata`, `metadata NOT stripped: ...`), and the run ends with a
  count and the names of copies that still carry metadata. The agent's
  `process_document` tool returns the same verdict (#121).
- **Web-UI uploads were stored with all their metadata.** `/api/documents/upload`
  never stripped anything, though the README said it did. It now strips like
  `docs ingest` and returns the verdict as `metadata` in its response.
- **A PDF whose author sat only in its XMP packet was stored unchanged.** XMP
  was removed only when the `/Info` dictionary also had a sensitive key.
- **Ingesting a photo crashed when Pillow was not installed.** Pillow is not a
  core dependency, so on a clean install every `.jpg`, `.png`, `.tiff` or
  `.webp` failed with `No module named PIL` and was not ingested. Without
  Pillow, images now go to mat2 if it is installed; otherwise they are ingested
  and reported as `metadata NOT stripped`, with the install command. A
  truncated or corrupt image also no longer crashes the ingest: it is reported
  as not stripped. Pillow is now listed in the `ocr` extra, which already
  pulled it in.
- **Names in non-Latin scripts were thrown away by every extractor.** Entity
  scoring counted only `A-Z` letters and looked for an `A-Z` capital, so every
  name in Cyrillic, Greek, Arabic, Persian, Hebrew, Devanagari, Bengali, Thai,
  Chinese, Japanese, Korean, Georgian, Armenian or Ethiopic script scored 0 and
  was dropped, whether spaCy, GLiNER or an LLM found it. Scoring now counts
  letters in any script, treats vowel signs and harakat as part of the word,
  counts a Han, kana or hangul character as a syllable (so a two-character
  Chinese name is a name), and applies the no-capital-letter penalty only to
  scripts that have capitals. Scores for Latin text are unchanged: an
  old-versus-new comparison over 8.5 million ASCII scorings found no
  difference. The regex fallback still only finds Latin-script names.
- `network.tor: true` was ignored by `records search -s <source>` (every source
  except cia), `records search --all-sources` (all sources, cia included),
  `records fetch -s documentcloud`, `records fetch -s nara` without
  `--objects`/`--list-objects`, and `records download -s muckrock`: they sent
  your query or identifiers from your real IP with no Tor check. They now route
  through Tor, refuse to run when Tor is configured but unreachable, and print
  the route ("via Tor, real IP hidden" or "direct, real IP") before sending.
- `openfoia browse` ignored `network.tor: true` and loaded pages from your real
  IP unless you passed `--tor`. It now follows the config (`--tor` / `--no-tor`
  override it), refuses to open the page when Tor is configured but
  unreachable, and prints the route before loading (#132).
- The "Tor is not reachable" error now goes to stderr, so it no longer lands
  in `--json` or `--csv -` output, and tells you to start Tor or set
  `network.tor` to false instead of suggesting a `--tor` flag most commands
  do not have.
- `--csv PATH` on `records search`, `request list`, `analyze extract` and
  `deadlines list` now writes a header-only file when there are no results,
  instead of leaving a stale file from an earlier run in place.
- `records search --csv` keeps full USAspending descriptions and ranked-search
  snippets; only the on-screen table shortens them.
- The entity graph now cools and settles instead of jittering forever: forces
  decay over ~300 frames, the animation loop stops once settled, overlapping
  nodes are pushed apart, and dragging a node reheats the layout (#58).
- Entity names and record identifiers are now URL-encoded where URLs are
  built by string formatting (crossref links, FEC receipts link, ProPublica,
  OpenCorporates, Regulations.gov and GovInfo fetches).
- DocumentCloud searches now distinguish Cloudflare or bot-block responses and
  uncertain read timeouts from ordinary API failures, with a browser and local
  `docs ingest` fallback.

### Security

These come from an outside security audit (November 2026).

- **Duress mode could leave the real investigation unencrypted.**
  `openfoia init --duress-password X` without `--password`/`--encrypt` printed
  "Duress mode configured" while the real database (`profile_0.db`) stayed a
  plaintext SQLite file next to an encrypted decoy, which pointed an examiner
  straight at it. `init` now refuses and creates nothing, `init --duress` on
  an existing database refuses unless that database is encrypted, and success
  is only printed after both files are checked on disk. **If you set up duress
  mode this way, check:** `head -c 15 profile_0.db` printing `SQLite format 3`
  means the real database is plaintext. Run `openfoia db encrypt`, then set up
  the decoy again with `openfoia init --duress`.
- `openfoia browse --tor` works. It asked Chromium for a `socks5h://` proxy,
  a scheme Chromium does not support, so every Tor browse failed with
  `ERR_NO_SUPPORTED_PROXIES` (closed, never in the clear). It now uses
  `socks5://`, through which Chromium sends hostnames to Tor rather than
  resolving them itself, and switches the browser's own DNS resolver off for
  the session (`--host-resolver-rules`). The browser also gets a throwaway
  home directory inside the data directory, so its crash reports and caches
  do not land in your home directory.
- `openfoia serve` no longer puts the web UI's session token on the browser's
  command line, where every local account could read it. The browser opens a
  login link (`/login?nonce=...`) that works once and expires after 60
  seconds; it sets an HttpOnly, SameSite=Strict session cookie and redirects
  to `/`. Press Enter in the server's terminal for a fresh link. A link used
  twice shows "already used" and the terminal prints a warning. The token is
  no longer accepted from a `?token=` query string: the UI uses the cookie,
  API clients send `Authorization: Bearer`. The cookie is ignored on requests
  a browser marks as coming from another origin (such as a page on another
  local port), and the CORS allowance for every localhost origin is gone.
  Every response, `/static/*` and `/api/health` included, carries
  `Cross-Origin-Resource-Policy: same-origin` and
  `X-Content-Type-Options: nosniff`. The startup banner shows the real data
  directory instead of always `~/.openfoia/`.
- Portable mode no longer creates `~/.openfoia` on the host. The config's
  data directory follows portable mode (the `.openfoia-portable` marker or
  `OPENFOIA_DATA_DIR`), and loading the config creates nothing. In portable
  mode the caches of optional libraries (`HF_HOME`, `TORCH_HOME`,
  `MPLCONFIGDIR`, `XDG_CACHE_HOME`) point at `cache/` in the data directory
  unless you set them yourself; set `HF_HOME` to keep using models already
  downloaded on this machine. What the OS itself records (swap, temp files,
  browser and shell history) is unchanged; see `docs/THREAT_MODEL.md`.
- Release workflow: every GitHub Action is pinned to a full commit SHA, no
  checkout keeps the token in `.git/config`, and the release is split so the
  job that installs dependencies and runs the tests has a read-only token,
  while the job that tags and publishes (the only one that can write)
  installs nothing and acts on the commit that was tested. CI's token is
  read-only too. See `docs/RELEASING.md`.
- Text from records APIs, crossref sources, imported FollowTheMoney files and
  documents is now cleaned before it reaches the terminal. Terminal escape
  sequences (for example OSC 52, which writes the clipboard, and OSC 0, which
  retitles the window), other control characters, bidi overrides and lone
  surrogates are removed; Rich markup in upstream text such as
  `[link=...]` is printed as text instead of becoming a hyperlink. Zero-width
  joiners are kept. `--json`/`--raw` output escapes the same characters as
  `\uXXXX`. One shared helper (`openfoia/termsafe.py`) is used by the CLI and
  by `openfoia search`. `case export --format md` output is cleaned the same way.
- Entity extraction no longer sends document text to an AI provider that is
  not on this machine without consent. Only `localhost` and loopback addresses
  (127.0.0.0/8, `[::1]`) count as local; a base URL that merely contains
  "localhost" (such as `https://localhost.example.net/`) does not. A remote
  Ollama, a remote OpenAI-compatible server and the cloud APIs now print a
  warning naming the host, and are used only after you confirm at the prompt
  or set `"ai": {"allow_remote": true}` in config.json (or
  `OPENFOIA_AI_ALLOW_REMOTE=1`); otherwise extraction falls back to the local
  tiers. The agent interface and the `entities import` helpers follow the
  same rule. In Tor mode a remote AI provider is never used, because these
  requests cannot be routed through Tor.
- SEC EDGAR requests no longer send the fixed User-Agent
  `Research Client/1.0 (contact: research@example.org)`, which only this
  project used and so marked every request as OpenFOIA's, over Tor too. Over
  Tor they send the same common browser User-Agent as every other request.
  Direct, they send `OPENFOIA_SEC_USER_AGENT` if you set it (SEC's fair-access
  policy asks for a name and contact email, which identifies you), else the
  common browser User-Agent, with a one-time notice that SEC may throttle
  requests it considers undeclared.
- Download URLs from records APIs are checked more strictly. Numeric host
  spellings of internal addresses (`2130706433`, `127.1`, `0x7f000001`,
  `0177.0.0.1`), `localhost.` with a trailing dot, `.local`/`.internal` names,
  IPv4-mapped and NAT64 IPv6 forms and every address that is not globally
  routable (including carrier-grade NAT, 100.64.0.0/10) are refused. In direct
  mode the hostname is also resolved before the download and refused if any
  address is not public. In Tor mode nothing is resolved locally (that would
  leak the name outside Tor); there, protection against a name that points at
  an internal address relies on the Tor exit relay's exit policy. Downloads
  do not follow redirects. A DNS answer that changes between the check and the
  download (DNS rebinding) is not prevented.
- Email delivery no longer announces the computer's hostname (often the
  owner's name, such as `janes-macbook-pro.local`) in the SMTP EHLO greeting,
  which mail servers log and may copy into the headers the agency receives;
  it sends the address literal `[127.0.0.1]` instead. In Tor mode
  `request send` now warns that email, fax and physical mail are sent
  directly, not through Tor, and asks before sending when run in a terminal.
- Archived web pages could still make network requests when the saved file
  was opened later, from your real IP even if the page was fetched over Tor:
  the regex sanitizer missed `<svg/onload=…>`, `</script >`, `<meta
  http-equiv=refresh>`, CSS `@import`, SVG `<image href>`, `<input
  type=image>` and `<body background>`. Archived pages are now rebuilt from
  the parsed page using a short list of text and structure tags (headings,
  paragraphs, lists, tables, emphasis, links) with no attribute that can hold
  a URL, script or style, and each file starts with a Content-Security-Policy
  that blocks every load. Images, styling, forms, SVG and embedded media are
  no longer kept; a link keeps its text and shows its old target on hover but
  cannot be followed. Pages archived before this release are still unsafe to
  open in a browser: delete them, or archive the URL again. The extracted text
  is unchanged.
- A small image could use gigabytes of memory while its metadata was stripped
  (a 198 KiB, 8000x8000 PNG peaked at 5.4 GiB), on `docs ingest` and on web
  UI uploads. The image is now copied without a Python object per pixel
  (that PNG's 7000x7000 neighbour now peaks at about 420 MiB instead of
  4.1 GiB), and an image over 50 megapixels is refused from its header before
  it is decoded: it is stored with its metadata and reported as "metadata NOT
  stripped: image too large to clean safely". JPEG comments, XMP, ICC profiles
  and PNG text chunks, which were already dropped, are now listed in what was
  stripped.
- Cleaned PDF and DOCX files could be reported clean while they still named
  people. PDFs kept any document-information key outside a fixed list (for
  example `/Company`), the author and dates of comments and highlights, XMP
  attached to images and pages, and EXIF/GPS inside embedded JPEG photos; a
  PDF whose latest revision had no listed key was not rewritten at all, so
  earlier revisions stayed in the file. DOCX files kept tracked-change and
  comment authors, initials and dates, the reviewer list with account ids
  (`people.xml`), revision-session ids, SharePoint data (`customXml`), the
  attached-template path (often `C:\Users\<name>\...`), document variables,
  the first-page thumbnail, the source paths of inserted pictures, EXIF/GPS in
  embedded photos and zip timestamps. All of these are now removed. A PDF is
  rebuilt from its pages with no document information at all (bookmarks,
  attachments listed in the catalog and document JavaScript are not kept). What
  the file can still carry and OpenFOIA cannot clean (attached files, JPEG 2000
  images, EMF/WMF/GIF/TIFF images and embedded objects in a DOCX) is now
  reported as "metadata only partly stripped; still present: ..." instead of
  clean. Comment text and tracked insertions and deletions are content and are
  kept: accept or reject changes and delete comments before publishing. If you
  published or shared a PDF or DOCX that OpenFOIA had reported as stripped,
  check it with a second tool (for example `exiftool` or `mat2 --show`, and
  open it to look at comments and tracked changes), or ingest the original
  again and use the new stored copy.
- A small DOCX could use gigabytes of memory while its metadata was stripped:
  a 1 MB file declaring a 1 GiB image part peaked at 3.1 GiB and was then
  reported clean. The zip directory is now checked before anything is
  decompressed (at most 128 MiB per part, 1 GiB in total, 10,000 parts, and no
  part over 1 MiB that expands more than 200 times), and members are cleaned
  one at a time. A file over a limit is stored as received and reported as
  "metadata NOT stripped: too large to clean safely". Text extraction applies
  the same check, so such a file is not opened for its text either.
- **One unwritable file stopped `purge --secure`.** Ingest copied a read-only
  original's mode (0444) onto the stored copy, and the first file purge could
  not open for writing aborted the purge, leaving every file after it and the
  shell history untouched. Stored copies are now 0600; purge makes read-only
  files writable before overwriting, carries on past any file it cannot
  overwrite (deleting it without overwriting if it can), always scrubs shell
  history, and ends by listing every file that was not overwritten or is
  still on disk, with exit status 1.
- **The setup guides put passphrases on the command line.** TAILS.md, USB.md,
  AIRGAP.md, GUIDE.md and THREAT_MODEL.md showed
  `openfoia init --password ... --duress-password ...`, which writes both
  passphrases into shell history. They now use `init --encrypt --duress` and
  `db encrypt`, which prompt, and `read -rs OPENFOIA_DB_PASSWORD` for later
  commands. **If you followed the old instructions,** delete those lines from
  your shell history and treat both passphrases as exposed.
- **The decoy database was easy to tell from a real one.** It was 0644 where
  the real file is 0600, had no migration record or full-text index, three
  agencies instead of the full list, and the same fixed content on every
  install. It is now built through the same migrations and agency seed as a
  real database, made 0600, and filled with randomized requests, documents and
  entities spread over past months. The generator is public source code, so
  the decoy still does not survive someone who reads it; see
  docs/THREAT_MODEL.md. Re-create an existing decoy with `openfoia init --duress`.
- **Shell-history scrubbing missed fish, `$HISTFILE` and `./run.sh`.**
  `purge --secure` now also cleans `~/.local/share/fish/fish_history` and the
  file `$HISTFILE` names, and removes `run.sh` wrapper lines, `python -m
  openfoia` lines and their backslash continuations. It overwrites the old
  bytes instead of truncating. It also tells you that the shell you run it
  from writes its in-memory history back when it exits, and how to stop that.
- **Exports were written to the current directory, where purge never looked.**
  `analyze graph` (`graph.json`), `analyze export` (`entities.ftm.json`),
  `entities export` and `records download` (`./downloads`) now default to
  `exports/` in the data directory. When you name an output path elsewhere
  (`--output`, `--csv`), it is recorded in `exports_manifest.json` in the data
  directory; purge lists those files in its prompt and removes them. **Files
  exported by earlier versions are not recorded**: find and delete any
  `graph.json`, `graph.html`, `entities.ftm.json` and `downloads/` you left
  in working directories. The purge prompt now also says what it does not
  remove, and that fast purge does not overwrite.
- **`init --force` left the old database recoverable.** It plain-unlinked
  `data.db` and left its `-wal`/`-shm` files and, with duress mode, both
  profile files. It now overwrites and removes all of them and says that
  other files in the data directory were not touched.
- **OCR page images were deleted with an ordinary unlink.** The rasterized
  pages of a PDF being OCR'd are now overwritten before they are removed.
- **`openfoia db encrypt` failed on any database with stored pages** ("no such
  table: document_pages_fts"), so a database could not be encrypted once
  documents had been ingested. It now copies with SQLCipher's exporter (every
  table, index, trigger and full-text index), checks the encrypted copy before
  touching the original, and reads the plaintext read-only so its `-wal` file
  is overwritten rather than deleted by SQLite.

## [4.7.0] - 2026-10-23

### Added

- Offline OpenSanctions screening: `openfoia crossref --sources
  opensanctions-local --opensanctions-data <dir>` matches entity names
  against a downloaded `targets.simple.csv` (449 MB, from
  https://www.opensanctions.org/datasets/default/) with no network and no
  prompt. Names match after lowercasing, stripping punctuation and collapsing
  whitespace: the primary name scores 1.0, an alias 0.8. A match is marked
  SANCTIONED only when one of its list titles is a sanctions list (title
  says "sanction", or an OFAC list); debarments, health-care exclusions and
  wanted notices show their list title instead. The data is CC BY-NC 4.0,
  free for journalists and non-commercial use.
- `OPENFOIA_OPENSANCTIONS_API_KEY` (environment only) is sent as
  `Authorization: ApiKey ...` to the OpenSanctions API. The hosted API now
  refuses keyless requests; a 401/403 is reported as
  `API key required: set OPENFOIA_OPENSANCTIONS_API_KEY` instead of a bare
  HTTP status, and no further names are sent to it for the rest of the run.
- Crossref dedup now strips 50+ company legal forms and honorifics; no new
  dependency. "Clearview AI Inc.", "Clearview AI, Ltd" and "CLEARVIEW AI
  LIMITED" become one lookup, as do "Petrobras S.A." and "Petrobras SA", and
  "Dr. Jane Doe" matches "Jane Doe". (#116)

### Fixed

- `crossref --sources icij` or `opensanctions-local` without the matching
  data flag exits with an error instead of running zero sources and reading
  as a clean result.

## [4.6.2] - 2026-10-20

### Fixed

- `records fetch <NAID> -s nara --objects` still skipped most records:
  besides `/medialive/`, the live Catalog API serves scans under
  `https://catalog.archives.gov/medialz/` (19 of 27 records sampled), which
  the download allowlist refused. Both paths are allowed now (https only, no
  `..`).
- A rerun of `--objects` downloaded files again when NARA's catalog lists a
  placeholder size (1,234 bytes) for them. Downloads now write to a `.part`
  file and rename it when complete, so a file on disk is always whole and a
  rerun skips it. This applies to every download openfoia makes.
  `--list-objects` shows such sizes as "size unknown".
- `records search --help` listed 2 of 11 sources and said no API keys are
  needed. It now lists every source and the key each one reads.

## [4.6.1] - 2026-10-19

### Fixed

- `records fetch <NAID> -s nara --objects` downloaded nothing on real
  records: the live Catalog API links scans under
  `https://catalog.archives.gov/medialive/`, which the download allowlist did
  not accept, so every file was skipped as "not NARA's object storage". That
  path is now allowed (https only, no `..`); other catalog paths and other
  hosts are still refused. The download notice now names the hosts the
  files actually come from. Found by the first live run with a real key.

## [4.6.0] - 2026-10-19

### Added

- `install.sh --with-fonts` fetches the PDF engine's open-source font pack
  (`fonts.tar.gz`, 12.6MB download, ~24MB on disk, checksum-verified, from
  the public pdf-to-text release) into `~/.local/share/glyph-api/fonts`, or
  next to the binary in portable mode, and the extractor is pointed at it.
  It is opt-in because it rarely matters: with engine 0.8.0 on 175 real
  PDFs, unresolved glyph totals are identical with and without it (one file
  differed by 2 glyphs). It feeds the engine's fingerprint stage, which only
  engages for embedded fonts with no usable character map. `uninstall.sh`
  removes it and `openfoia init` says whether it is present. A font dir you
  set yourself (`GLYPH_API_FONTS_DIR` or `GLYPH_FONTS_DIR`) still wins; a
  pack next to the binary wins over one in the user data dir, so a portable
  install uses its own. A failed download or checksum skips the fonts and
  the rest of the install continues.

- NARA Catalog works the way NARA's own bulk-download scripts do.
  `records search -s nara --ancestor <NAID>` finds every record under a series
  or file unit (the search term is optional), and `--all` walks every page up
  to `--max` hits (default 1000), saying first how many quota-counted queries
  it may take. `records fetch <NAID> -s nara --list-objects` previews a
  record's scans and PDFs without downloading; `--objects` downloads them from
  NARA's storage on Amazon S3 into `<data dir>/nara/<NAID>/`, skips files
  already there so a re-run resumes, and OCRs them into the active case next
  to the record's text. The key can also be set as `CATALOG_API_KEY`, the name
  NARA's scripts use.

### Changed

- PDFs read by an older `pdf-extract` that has no `--json` output (so no
  per-page verdicts) are now checked for text quality: if the text averages
  under 20 characters a page, or under 20% of its non-space characters are
  letters, the whole document goes to OCR. If OCR is not installed or finds
  nothing, the extracted text is kept and `openfoia install-extras ocr` is
  suggested once. With the current `pdf-extract` the only change is that the
  "too little text, OCR everything" check counts non-space characters:
  scanned and garbled pages are still OCR'd one by one, and tables and FOIA
  logs keep their exact text-layer numbers. Tune the gates with `OPENFOIA_PDF_EXTRACT_MIN_CHARS`
  (default 50), `OPENFOIA_PDF_EXTRACT_MIN_CHARS_PER_PAGE` (default 20) and
  `OPENFOIA_PDF_EXTRACT_MIN_ALPHA_RATIO` (default 0.20), or the matching
  `pdf_extract` keys in `config.json`. `docs ocr` now uses these settings too.

## [4.5.0] - 2026-10-14

### Added

- All 50 states and DC now carry sourced statute, clock, fee, residency and
  appeal data for their public-records law, read from the Reporters Committee
  for Freedom of the Press Open Government Guide
  (https://www.rcfp.org/open-government-guide/); Tennessee is partial (its
  response clock was not in the fetched text). `openfoia jurisdiction list`
  ends with a verified/unverified count. `scripts/rcfp_jurisdictions.py`
  drafts a jurisdiction file from a saved guide page, so the data can be
  rebuilt without retyping it; it fetches nothing itself.
- Request clocks come from the agency's jurisdiction: `openfoia request mark
  <id> acknowledged|extended|tolled --until <date>|received|denied|appealed|
  still-interested --due <date>|replied|closed [--on <date>]` records the
  event in the timeline and recomputes every clock from the law each time it
  is shown: the response deadline (business days skip federal holidays),
  the extension, tolls paused in the clock's own unit, the appeal window
  (federal 90 calendar days, Michigan 180) and the "still interested" reply
  date. An appeal retires the response clock; only federal FOIA has an
  appeal-decision clock (20 business days). `request status`, `deadlines
  list` and `deadlines check` cover all of them, overdue first, and a law
  with no statutory clock is reported as "no statutory deadline" instead of
  an invented date, even for requests sent before this release. The agent's
  send tool uses the same code path as the CLI. Agencies with no
  jurisdiction fall back to federal FOIA and say so. Database migration
  `007`.
- Jurisdictions: federal FOIA is no longer the only law openfoia knows. One
  JSON file per public-records law lives in `openfoia/jurisdictions/`
  (`us` plus all 50 states and DC) with the statute, response clock, fee,
  residency and appeal rules; a null field means unknown, never "none", and
  stubs say `verified: false`. `openfoia jurisdiction list|show <id>|search
  <text>` reads them, each with its sources.
- Local public bodies: `openfoia agency add --name ... --jurisdiction us-mi
  --level school_district [--email --address --portal --custodian-title
  --response-days]` adds a school district, city, county or university with
  its state's law and clock. `agency list --jurisdiction us-mi --level
  school_district` filters; `agency info` shows the law and the custodian.
  Database migration `006` (nullable columns only; existing agencies are
  marked federal).
- Jurisdiction-aware request letters: `openfoia template generate standard
  --jurisdiction us-mi` (or any agency added with a jurisdiction) writes a
  public-records letter under that state's law instead of federal FOIA. It
  cites the statute and exemptions section when the jurisdiction file knows
  them and leaves `[CITE STATUTE]` otherwise, states the response clock only
  when it is known, asks for an itemized fee estimate before work with a
  `[FEE CAP]` placeholder, an exemption citation for every withheld record,
  and the retention schedule plus destruction log for any record reported
  destroyed. Federal letters are unchanged. `template show <name>
  --jurisdiction <id>` prints the skeleton; `template list` marks which
  templates take a jurisdiction.
- `school-program` template: asks a school district or state education agency
  for program records (board minutes, plans, screening instruments, vendor
  contracts, evaluations, grant files) and aggregate counts, and states that
  individual student records under FERPA (20 U.S.C. 1232g) are not requested
  and give no ground to deny the request as a whole.
- National Archives Catalog source (`--source nara`): `records search`
  queries catalog.archives.gov's API v2 and `records fetch <NAID> -s nara`
  stores the record's OCR text page by page (or its description when the
  catalog has no text) in the active case. Needs a free key in
  `OPENFOIA_NARA_API_KEY` (email Catalog_API@nara.gov); queries are counted
  locally against the 10,000/month quota with a warning at 80 percent and a
  refusal at 100 percent, and sent one per second. `--all-sources` reports
  `skipped (no OPENFOIA_NARA_API_KEY)` instead of an error without a key.
- `OPENFOIA_GOVINFO_API_KEY` supplies a GovInfo (api.data.gov) key; a 403 or
  429 from GovInfo now names it.

- `docs/RECORDS_LADDER.md`: which rung of the US public-records system holds
  a record (the public body, the state law, state agencies and archives,
  federal FOIA, non-FOIA paths such as NARA and CREST), how to ask at each,
  what goes wrong, a worked Detroit example, and what openfoia covers today.

### Internal

- Text-pulling adapters share one storage path (`openfoia/records/store.py`),
  so DocumentCloud and NARA documents are stored, re-fetched and attached to
  cases the same way.

## [4.4.0] - 2026-10-14

Cases get update and delete: rename, re-describe, remove, and move documents
and findings between cases as an investigation changes shape. No schema
change; the `pdf-extract` 0.7.0 binaries on the 4.3.0 release still apply.

### Added

- Cases are now fully editable: `openfoia case edit [--name <new>] [--desc
  <text>]` renames a case (the slug follows) or changes its description,
  `openfoia case rm <name> [--yes]` deletes a case with its notes and query
  log after confirmation while keeping its documents in the database,
  detached, and `openfoia case note edit <id> [new text] [--tier --page
  --quote --doc]` changes a finding in place. `case note edit <id> --to
  <case>` moves a finding to another case, and `openfoia case move <doc-id>
  --to <case>` moves a document (with the documents fetched alongside it, and
  the notes that cite them) to another case.

## [4.3.1] - 2026-10-14

Plugin and fixes found by running the 4.3.0 investigation loop end to end.
No schema change; the `pdf-extract` 0.7.0 binaries on the 4.3.0 release
still apply and `install.sh` picks them up.

### Fixed

- `analyze graph --mentions A B` now also checks the stored page text, so a
  name the extractor never tagged still counts as a mention and the pages are
  listed. `docs grep --save` records its notes as tier `says` (they are
  verbatim passages), so they carry the tier in `case notes` and exports.

### Changed

- Claude Code plugin 0.2.0: the `openfoia` skill and `/foia-investigate` now
  teach the case loop (`case new`, ranked `records search --json`,
  `records fetch --from`, `docs grep`, cited `case note`, scoped graph,
  `case export`) with the three evidence tiers, instead of the old
  search-download-OCR-extract sequence. `docs/GUIDE.md` no longer suggests
  automating a browser against cia.gov's bot filter.

## [4.3.0] - 2026-10-13

The deep-research release: cases, per-page text with offline full-text
search, citations, batch fetch, a CIA reading-room source, and per-page
OCR routing driven by the `pdf-extract` 0.7.0 engine's `--json` verdicts.
The engine binaries for this release are built separately and attached to
this release page. Known limit: cia.gov's bot filter rejects non-browser
requests to the reading room, so `--source cia` reports "blocked" today; the
documented workaround is a browser download plus `openfoia docs ingest`.

### Added

- Case notes: `openfoia case note "<text>" [--doc <id> --page N --quote "<text>"
  --tier says|infer|speculation]` records a finding on the active case,
  `case notes [--json]` lists them with citations, `case note rm <id>` removes
  one. `docs grep --save` attaches every printed hit (document, page, passage)
  to the active case; `--note "<text>"` saves them with a note. While a case
  is active `docs grep` searches only that case's documents (`--all-docs`
  for everything), `--save` never stores hits from other cases and skips
  duplicates. Database migration `004`.
- Citation export: `case export` (Markdown and JSON) now has a Findings
  section (tier, note, quoted passage, then title, DocumentCloud or other
  source id, CREST number found in the text, page with the `*` caveat when
  fewer pages are stored than the source has, retrieval date) and a Sources
  list with URLs. `case show` prints the note count.
- Batch fetch: `records fetch <id> <id> ...` and `records fetch --from
  <results.json>` (the output of `records search --json` or `--raw`) fetch
  several documents from one source, skip ids already stored unless
  `--refresh`, continue past failures and end with a fetched / skipped /
  failed summary (exit 2 when some failed, 1 when all did).
- `analyze graph --mentions "<A>" "<B>"` lists the documents in scope where
  both entity labels occur, with the pages, and the shortest path between
  them in the saved `--name` graph. Nothing is exported.
- `records search --rank child,school,gifted` scores each result by keyword
  hits in its title and snippet, sorts by the score and adds it to the table
  and to `--json` output (also with `--all-sources`).
- CIA FOIA Electronic Reading Room source (`--source cia`): `records search`
  scrapes the public site's search (title, document URL, ESDN/CREST number,
  snippet) and `records fetch <CREST | MORI | ESDN | readingroom URL> --source
  cia` downloads the PDF under the data directory, runs the normal ingest
  (text, OCR, pages) and attaches it to the active case. All requests go
  through the egress client at one request per second, print the usual
  pre-contact notice, and a bot-filter or CAPTCHA page is reported as
  "blocked", never as zero results. No new dependencies.
- Cases: `openfoia case new|list|use|show|export|close` groups one
  investigation. While a case is active, `records search` logs each query to
  it, `records fetch` and `records download --ingest` attach their documents
  to it, and `analyze graph` graphs only that case (`--case <name>` to pick
  one, `--all` for everything) and prints which scope it used. `case export`
  lists each document (title, source URL, DocumentCloud id or filename, pages,
  retrieved date) and the query log as Markdown or JSON. The active case is
  stored by id only in `active_case.json` under the data directory. Database
  migration `002`.
- An existing database is upgraded to the current schema automatically the
  first time any command opens it ("Upgrading database schema 001 -> 002" on
  stderr); no need to run `openfoia db upgrade` first.
- `records search --json` prints one compact object per result (id, title,
  source, pages, created, url, 200-character snippet), one per line.
- `records search --all-sources` queries every registered source and prints
  a status line for each: `ok N`, `error: ...`, or `skipped` when a
  `--jurisdiction`/`--type` filter does not apply to that source. Exit code
  0 when nothing errored, 2 when some sources errored, 1 when none succeeded.
- `OPENFOIA_MUCKROCK_TOKEN` supplies a MuckRock API token.
- **Page-aware document text.** Every stored document now keeps its text per
  page. `records fetch` pulls DocumentCloud's per-page text (one request per
  page, four at a time) and falls back to the full text as a single page if
  any page cannot be fetched. Locally ingested PDFs keep the page breaks from
  the PDF extractor or OCR. Documents stored before this release are kept as
  one page; re-fetch or re-ingest them for real page numbers.
- `openfoia docs grep "<query>"` — offline keyword-in-context search over
  every stored page, printing document id, title, page number and the passage
  around each match. Uses a local SQLite FTS5 index (phrases, `OR`, `NEAR`);
  on a SQLite build without FTS5 (some SQLCipher builds) it falls back to a
  plain substring scan and says so. `--context`, `--limit`, `--doc`, `--json`.
- `openfoia docs show <id> [--page N]` prints a stored document's text and
  page map; `openfoia docs list` lists stored documents with page counts,
  source and text length. Both take `--json`.
- `openfoia analyze extract --tier gliner|spacy|regex|llm` forces one
  extraction backend and fails clearly if it is not installed. The local
  tiers never call an LLM, so they also skip the slow LLM validation step.
- **Per-page extraction verdicts.** PDF text extraction now uses the
  extractor's `--json` output, which reports each page as `text_layer`,
  `garbled` or `image_only`. Only garbled and image-only pages are OCR'd
  (one page at a time, with tesseract); readable pages keep the extracted
  text. The verdict is stored per page (`ocr:<original>` once a page was
  OCR'd) and shown by `docs list` and `docs show`. Older extractors without
  `--json` still work through the form-feed path. Database migration `005`.

### Changed

- GLiNER input is split into sentence-aligned windows under its 384-word
  limit instead of 4,000-character chunks the model silently truncated, so
  names late in a long passage are no longer missed.
- Database schema migration `003` adds the `document_pages` table and its
  full-text index, applied automatically the first time a command opens the
  database.
- PDF extraction no longer gives up after a fixed 30 seconds: the limit is
  10 s plus 1 s per MB (never under 30 s, max 600 s), and hitting it prints a warning naming
  the file before falling back to OCR.

### Fixed

- GLiNER entity extraction now loads the model from the local Hugging Face
  cache without contacting huggingface.co. Only a missing cache triggers the
  one-time download, and a warning says so first.
- `records search --limit` above 25 now pages DocumentCloud (up to 100 per
  request) instead of silently stopping at 25. If a later page fails, the
  results already retrieved are still shown and the command exits non-zero.
- A MuckRock HTTP 401/403 is now an error ("MuckRock API requires an API
  token ... Set OPENFOIA_MUCKROCK_TOKEN.") instead of "No results found"; MuckRock 429 and 5xx responses are
  errors too.
- A single-source `records search` that fails (including DocumentCloud
  timeouts and rate limits) now exits non-zero in every output mode, not only
  with `--raw`.
- `template generate` printed a literal `{requester.name}` under
  "Sincerely," in standard and records-about-yourself letters.
- `OPENFOIA_AI_PROVIDER=none` now disables the LLM even when an API key is
  stored in the config file.
- `OPENFOIA_AI_PROVIDER=none` now wins over `OPENFOIA_ANTHROPIC_API_KEY`,
  `OPENFOIA_OPENAI_API_KEY` and `OPENFOIA_OLLAMA_BASE_URL`; before, setting any
  of those silently switched the LLM provider back on.
- Re-fetching a DocumentCloud document whose per-page text cannot be fetched
  keeps the pages already stored instead of collapsing them into one page.

### Internal

- Releases are automated. Merging a `release/X.Y.Z` branch into `main` tags
  the merge commit and publishes the GitHub release, with notes taken from
  this file. A check on the release pull request fails first if the branch
  name, `pyproject.toml`, `__version__` and this changelog disagree, and the
  test suite re-runs on the exact commit before it is tagged. See
  `docs/RELEASING.md`.
- `scripts/` is now covered by CI lint and format checks and the pre-commit
  hook.

## [4.2.0] - 2026-09-26

Public-records and cross-reference release (merged via PRs #73–#78). The
theme is honesty about what a search actually covered: a failed source, an
empty data directory or a coverage gap no longer reads as a clean "no
results".

### Added

- `openfoia records filings <ticker|CIK>` — a company's SEC filing history
  in reverse chronological order, read from EDGAR's submissions API including
  archived shards. Filters: `--since YYYY-MM-DD`, `--forms 10-K,10-Q`,
  `--limit`. Before anything leaves the machine it warns that the ticker/CIK
  goes to SEC, states whether egress is direct or Tor (`--tor/--no-tor`), and
  asks for confirmation (`--yes` to skip). It retrieves metadata only and never
  downloads filing documents. Remote metadata is validated; a suspicious
  `primaryDocument` falls back to the filing's index URL rather than being
  interpolated into a link. Requests are paced to stay under SEC's fair-access
  limit, and archive shards dated entirely before `--since` are not fetched.
- Cross-reference reports record a status per source per entity (`matched`,
  `checked`, `ERRORED(<kind>)`, `skipped(rate-limited)`) and a report-level
  `source_errors` map, in both the terminal summary and the `--output` JSON.

### Changed

- `records search --help` and the README list all nine searchable sources
  (previously three). The README now states plainly that each search sends its
  query to the selected third party without a confirmation prompt.
- An empty SEC search now says EDGAR full-text search can be incomplete and
  that zero results is not proof no filing exists, and shows any `--type`
  filter that was applied.

### Fixed

- **Cross-reference presented failed sources as clean no-matches.** Every
  checker swallowed errors and returned no hits, so an API outage, a rate limit
  or an unreadable ICIJ file produced the same green "No cross-reference hits
  found" as a genuine clean result. Failures are now reported per source, the
  summary lists every source that errored, and a no-hit result with errored
  sources is labelled incomplete instead of clean.
  - A partially failed source keeps the hits it found before failing: one
    unreadable ICIJ CSV no longer discards matches from the files that opened.
  - The failure kind is reported (`HTTPStatusError`, `ConnectError`, …)
    instead of a generic `RuntimeError` for every remote source.
  - An ICIJ data directory containing no CSV files is reported as
    `NoICIJData` rather than as searched-and-clean.
- `records search --raw` output is now parseable JSON only: no spinner or Rich
  markup, and control characters in upstream data are escaped. An adapter
  error or crash goes to stderr with exit code 1, so a script can tell an API
  failure from an empty result instead of receiving `[]`.

### Security

- Cross-reference warnings no longer log the entity name being looked up or
  upstream error text, which could echo it via a URL. Exported source statuses
  carry only the exception name.

### Known issue

- `records search` still sends the query to the chosen source with no warning,
  no confirmation and no Tor option, unlike `records filings` and `crossref`.
  This is documented in the README; closing it will change CLI behavior for
  existing scripts and is tracked as a separate decision.

## [4.1.0] - 2026-08-11

Additive release on top of the 4.0.0 security hardening. No security
regressions: the 4.0.0 network egress choke point, graph escaping, CDN
removal, and fail-closed installer verification are all preserved.

### Added

- A Claude Code plugin (`plugin/`) — an `openfoia` skill plus four slash
  commands (`/foia-install`, `/foia-search`, `/foia-investigate`,
  `/foia-graph`). Install with
  `/plugin marketplace add JordanCoin/openfoia` then
  `/plugin install openfoia@openfoia`. Every documented `openfoia ...`
  invocation is validated against the live 4.0.0 command tree, including the
  new `egress-status` command.
- `openfoia --version` (also `-V`), sourced from `openfoia.__version__`.
- `openfoia analyze graph --no-text` — export the entity graph without
  embedding document bodies. When text *is* included, the command now warns
  that the export is plaintext and lives outside the encrypted database.
- `CHANGELOG.md` (this file) and a web-UI section in `docs/AIRGAP.md`.

### Fixed

- **Installer could mistake a checksum file for the binary.** `install.sh`
  matched release assets by unanchored substring, so `pdf-extract-<platform>`
  also matched `pdf-extract-<platform>.sha256`. With no guaranteed asset
  ordering, the installer could have downloaded the checksum file and installed
  it as the extractor. The match is now anchored to the exact asset name. This
  sits on top of 4.0.0's fail-closed checksum verification.
- The benchmark's graph writer (`tests/benchmark_extraction.py`) spliced raw
  JSON into an inline `<script>` via `JSON.parse('...')`, which both broke on
  the apostrophes and quotes FOIA data is full of (`O'Brien`,
  `Prince George's County`) and re-opened the same injection vector 4.0.0
  closed in the main renderer. It now uses `escape_json_for_script`.

### Internal

- `pyyaml` added to the `dev` extra — `tests/test_plugin.py` parses plugin
  frontmatter and imported it without it being declared.
- `tests/test_plugin.py` resolves every documented plugin invocation against
  the real command tree, and fails if a top-level command is undocumented in
  the skill.
- `tests/test_security.py` pins the graph escaping and the absence of external
  resources in the web UI, complementing the broader 4.0.0 security suite.
- `test_graph.html`, a generated benchmark artifact, is no longer tracked.

## [4.0.0] - 2026-08-09

Security hardening release (merged via PRs #64 and #65). A parallel
security/OPSEC pass; the notes below describe what it changed, factually.

### Security

- **Fail-closed network egress choke point.** A single egress layer
  (`openfoia/net.py`) routes outbound requests and can force everything through
  Tor's SOCKS5 proxy; if the requested policy cannot be honored the request
  fails rather than silently going out direct. Crossref and web archiving were
  routed through it, and the tool's outbound fingerprint was dropped.
- **`egress-status` command.** Reports honestly whether traffic goes DIRECT or
  via Tor, whether the Tor proxy is actually reachable, and what is and is not
  protected.
- **Graph HTML could execute code from document text.** Untrusted document text
  and entity labels were spliced into the graph's `<script>` block; a FOIA
  response containing a literal `</script>` broke out and ran arbitrary
  JavaScript on `file://`. `escape_json_for_script` now escapes `<`, `>`, `&`,
  and U+2028/U+2029. Regenerate any `graph.html` produced before this release.
- **The web UI loaded JavaScript from a CDN.** `openfoia serve` pulled Tailwind
  from `cdn.tailwindcss.com` on every page load, disclosing your IP and the
  timing of your sessions. Replaced with a stylesheet served from disk; the web
  UI now makes zero external requests, sends a restrictive Content-Security-
  Policy header, rejects non-loopback `Host` headers, and keeps the auth token
  out of the URL and the `Referer`.
- **Metadata, resource caps, and at-rest hardening.** Metadata stripping was
  broadened, downloads and extraction gained size/resource caps, and database
  file permissions were tightened. The gateways (email, fax, mail) were
  hardened.
- **Installer verification fails closed.** `install.sh` verifies the
  pdf-extract binary against a published `.sha256` and refuses to proceed when
  it cannot verify, rather than warning and continuing.

## [3.2.2] - 2026-04-10

### Added

- LLM validation now reports keep/remove counts and surfaces errors instead of
  failing quietly.

### Changed

- The extraction warning distinguishes a local AI provider from a cloud one, so
  "AI is running" no longer reads the same whether or not documents are leaving
  the machine.

## [3.2.1] - 2026-04-10

### Added

- Cassette-compatible LLM routing and selectable PDF extraction profiles.
- Multi-backend extraction pipeline with mention merging and an `--ensemble`
  mode.
- LLM used as a validator rather than an extractor, plus junk filtering and
  OCR-aware fuzzy merging (477 → 333 entities on the benchmark).
- `--model` flag and Qwen3 support.

### Fixed

- Crossref rate limiting, deduplication, error handling, progress output, and a
  ProPublica 404.
- Forced re-extraction (`--force`).

## [3.2.0] - 2026-03-24

### Added

- DocumentCloud adapter and an interactive document reader in the graph view.
- Multi-layer MuckRock search with cleaner table display.
- MSG email support and file-type display in search results.

### Fixed

- spaCy auto-download.
- Web upload text extraction. (The upload path was later routed through the safe
  ingest API and CSP-hardened in 4.0.0.)
- Portable-mode config, request-send persistence, and agent draft handling.

## [3.1.1] - 2026-03-23

### Added

- Python CI, a pre-commit hook running ruff lint and format, and `CLAUDE.md`
  with the project's mission and principles.

### Fixed

- ruff lint and format across the codebase.

## [3.1.0] - 2026-03-23

### Security

- Duress mode redesigned: no stored password hash, an encrypted decoy database,
  and opaque filenames.
- Honest security messaging, a written threat model, and install checksums.
- Addressed seven findings from an adversarial review.

### Fixed

- LLM-extracted entities are validated against the source text.
- MuckRock search uses tags (the API has no full-text search).
- The install script searches all releases for the pdf-extract binary.

## [3.0.1] - 2026-03-22

### Changed

- Core install is lightweight; heavy packages are opt-in extras.
- Every missing-dependency error now names the `openfoia install-extras`
  command that fixes it.

### Added

- Portable install — the entire app lives on the USB stick.

### Fixed

- Install uses an isolated venv rather than polluting the system Python.

## [3.0.0] - 2026-03-22

Baseline for this changelog. Earlier tags (`v0.0.1` through `v2.0.0`,
2026-02-19 to 2026-03-22) predate it; see the git history for details.

[5.1.0]: https://github.com/JordanCoin/openfoia/compare/v5.0.0...v5.1.0
[5.0.0]: https://github.com/JordanCoin/openfoia/compare/v4.7.0...v5.0.0
[4.7.0]: https://github.com/JordanCoin/openfoia/compare/v4.6.2...v4.7.0
[4.6.2]: https://github.com/JordanCoin/openfoia/compare/v4.6.1...v4.6.2
[4.6.1]: https://github.com/JordanCoin/openfoia/compare/v4.6.0...v4.6.1
[4.6.0]: https://github.com/JordanCoin/openfoia/compare/v4.5.0...v4.6.0
[4.5.0]: https://github.com/JordanCoin/openfoia/compare/v4.4.0...v4.5.0
[4.4.0]: https://github.com/JordanCoin/openfoia/compare/v4.3.1...v4.4.0
[4.3.1]: https://github.com/JordanCoin/openfoia/compare/v4.3.0...v4.3.1
[4.3.0]: https://github.com/JordanCoin/openfoia/compare/v4.2.0...v4.3.0
[4.2.0]: https://github.com/JordanCoin/openfoia/compare/v4.1.0...v4.2.0
[4.1.0]: https://github.com/JordanCoin/openfoia/compare/v4.0.0...v4.1.0
[4.0.0]: https://github.com/JordanCoin/openfoia/compare/v3.2.2...v4.0.0
[3.2.2]: https://github.com/JordanCoin/openfoia/compare/v3.2.1...v3.2.2
[3.2.1]: https://github.com/JordanCoin/openfoia/compare/v3.2.0...v3.2.1
[3.2.0]: https://github.com/JordanCoin/openfoia/compare/v3.1.1...v3.2.0
[3.1.1]: https://github.com/JordanCoin/openfoia/compare/v3.1.0...v3.1.1
[3.1.0]: https://github.com/JordanCoin/openfoia/compare/v3.0.1...v3.1.0
[3.0.1]: https://github.com/JordanCoin/openfoia/compare/v3.0.0...v3.0.1
[3.0.0]: https://github.com/JordanCoin/openfoia/releases/tag/v3.0.0
