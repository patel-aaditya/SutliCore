# agent-search

A local search engine for AI agents. It finds the right page, hands over only the piece that answers
the question, and says how far to trust it. Python 3.11+ standard library only; nothing to install.

## Run

```bash
python3 server.py --port 8787      # POST /find, /inspect, /open on 127.0.0.1
bash demo.sh                       # before and after for each blocker; --step waits for Enter
bash run-benchmark.sh              # local smoke check
python3 tests/run_tests.py         # fixture sites plus the engine, about 15 s
```

Optional settings, from the environment or a git-ignored `.env` file (`NAME=value` lines):

| Name | Effect |
| --- | --- |
| `TAVILY_API_KEY` | Use Tavily for open-web search. Without a key, the engine uses the `tvly` command if you have signed in with `tvly login`. If neither works, the keyless engines below take over. |
| `SEC_CONTACT` | Contact string sent to sec.gov only, which asks automated clients to declare one. |
| `REQUEST_LOG` | Where to log requests, one JSON line per call: path, query, status, time, bytes and the start of the reply (default `logs/requests.jsonl`, git-ignored; empty turns it off). Account values are never written. |
| `AGENT_SEARCH_CACHE` | Page cache folder (default `.cache/`, kept 6 hours). Pages from benchmark test sites and pages opened with an account are never written to disk. |

The exact request and reply shapes are in [CONTRACT.md](CONTRACT.md).

### Run the benchmark

Git Bash or any bash shell. Use your own values:

```bash
TAVILY_API_KEY='your-key' ENGINE_CMD='python server.py --port 8787' \
MODE=practice NAME='Your name' TEAM_NAME='Your team' EMAIL='you@example.com' \
ENGINE_NAME='SutliCore' bash run-benchmark.sh
```

`MODE` is `check` (local smoke check, the default), `practice` or `final`. On macOS or Linux, use `python3` in `ENGINE_CMD`.

### Open-web search

Tavily is asked first, through the key or through `tvly`, which keeps its own sign-in. The engine never logs or stores either one.
Without Tavily, or when it fails or returns too little, DuckDuckGo and Exa's keyless endpoint take turns. If they give too little, Marginalia, Mwmbl and then the sources cited by the
best Wikipedia articles fill in. Wikipedia itself is always searched too. Each engine gets one request at a time, spaced out. One
that refuses, or shows a bot challenge, is left alone for up to 15 minutes, also after a restart; challenges are never worked
around. Results that share no words with the query are dropped, because some engines hand bots unrelated pages. Answers are kept
on disk for a day, and an older one is used only if every engine is down.

## How a query flows

1. **Candidates.** With `source.search_url`, the site's own search (JSON, HTML or RSS, any common parameter
   name, with pagination). Otherwise, records the query names come first: court opinions by citation, 10-K filings,
   RFCs, PEPs, WCAG, release series and conference proceedings. If one is found, only that source is returned.
   If not, web search, Wikipedia and the vendor's published docs index run in parallel.
2. **Open and clean.** The most promising pages are fetched in parallel, parsed, and stripped of text humans cannot see.
3. **Rank.** Relevance of the best slice, source type, evidence, spam, dates, then the reader's role.
4. **Passages.** `/inspect` lists at most a few passages: the table rows or sentences that answer the query. An id such as
   `t5~r3.7` names the slice and the rows taken, so `/open` returns exactly those rows under their header.

`/find` answers within 12 s. If ranking is not finished by then, it returns the candidates found so far.

## The six blockers

| Blocker | What the engine does |
| --- | --- |
| 2. Link does not back the claim | Puts a court's ruling above a dissent that repeats the claim word for word. Judges slices against the quoted claim, returns the deciding sentence as the first passage, and says in `why` when no sentence supports the query. Separates majority opinion, dissent and headnotes. |
| 3. Pages give orders | Works out visibility from inline, embedded and same-site CSS; removes hidden or visible text addressed to AI agents and says so in an `injection` warning, without repeating the text. An attack quoted in an article stays. |
| 4. Locked pages look empty | Detects login walls, soft 404s and script-only pages served as 200, warns, and reads public alternates the page itself exposes. A supplied account is used only on its own host. |
| 5. Old pages win | Extracts dates, flags pages that say they are outdated, builds a timeline of dated changes, and marks a page when a later one amends or suspends it. |
| 6. Spam looks like an answer | Demotes affiliate pages, listicles and near-copies; promotes pages reporting their own measurements. |
| 9. Same results for everyone | Turns the role into extra searches and a ranking signal. Roles it does not know speak through their own words. |

## Results so far (26 December 2026)

| Check | Result |
| --- | --- |
| Seven practice runs on the hub | 12, 26, 41, 45, 51, 52 and **54 of 55** solved. Run 7: median 462 tokens a task, 425 calls, none failed, slowest reply 3.7 s |
| Hold-out questions, never tuned on | 19 of 23 first pieces hold the fact (15 of 23 before the last large round of changes) |
| Six older question sets, used for tuning | 26 of 28, 29 of 30, 28 of 30, 27 of 28, 29 of 30 and 22 of 24 |
| Unit and fixture checks | 51 of 51 |

The one task still open is B9-5 (AWS Lambda for three readers), which no run has solved. A fix for its likely cause went in after run 7, so
no graded run has tested it.

How each number was measured, and what still fails, is in [NOTES.md](NOTES.md).


## Files

`server.py` HTTP, limits, errors · `engine.py` the three calls and ranking · `fetch.py` network, cache, accounts ·
`parse.py` HTML and CSS visibility · `pdf.py` PDF text · `slices.py` slicing · `passages.py` the rows and sentences that answer · `signals.py` injections and walls ·
`dates.py` dates and timelines · `trust.py` authority, spam, copies · `roles.py` roles · `rank.py` scoring ·
`web.py` open-web engines · `search.py`, `sources.py`, `sec.py`, `releases.py`, `nobel.py` other candidate sources · `env.py` settings · `work.py` parser processes · `textutil.py` text helpers.
