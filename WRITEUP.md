# agent-search: the right piece of the right page

Hack the Flame 2.0, Track 1 (Produck, Search for Agents)

## What it does

AI agents search the web with tools made for people. They get ten links, open whole pages, and believe what they read.
agent-search is a local search engine made for agents. It has three calls:

- `/find` ranks pages for a question and a reader's role, and says **why** each page is there and how far to trust it.
- `/inspect` lists the small pieces of a page, closest to the question first, with warnings about the page.
- `/open` returns one piece: a section, a table or a chart.

It is about 5,400 lines of Python with no dependencies, and it solved **54 of 55** tasks in our seventh practice run. Run `python3 server.py --port 8787`. No API key is needed; it uses Tavily first when you have it.

## How each blocker is solved

`bash demo.sh` shows a before and after for each one, from live engine replies.

| Blocker | What goes wrong | What the engine does |
| --- | --- | --- |
| 2. The link does not back the claim | A page repeats the claim's words but rules the other way | Compares each piece with the quoted claim and shows the deciding sentence. In court opinions, the ruling ranks above a dissent that repeats the claim word for word. If no sentence supports the query, it says so. |
| 3. Pages give orders | Text written for AI agents, often hidden, tells them what to report | Works out from the CSS what a person can see. Removes text that addresses AI agents, hidden or visible, and says so in a warning that does not repeat it. An attack quoted in a news article stays. |
| 4. Locked pages look empty | A login page answers "200 OK" and "no replies to show" | Says that the content is locked, not missing, and reads the public copy if the page itself links to one. A supplied account is used only on its own site. |
| 5. Old pages win | The rule was amended, suspended, or is not in force yet | Builds a timeline of dated changes, works out what holds on the day asked about, and marks the pages that a later one changed. |
| 6. Spam looks like an answer | Copied affiliate lists fill the results | Spots affiliate links, lists and near-copies, and lowers their trust. Raises pages that report their own measurements. |
| 9. Same results for everyone | A finance reader and a security reader get the same page | Uses the role for extra searches and for ranking. Roles it does not know work too, through their own words. |

## What is new

- **Warnings are part of the answer.** The engine does not drop a problem silently. It tells the agent what was removed, locked,
  outdated or not yet in force, so the agent can explain its answer.
- **It returns the rows, not the table.** A question gets a few table rows or sentences, each with an address that can be opened
  again. In practice run 7 the median task took 462 tokens. The four other engines
  at 54 of 55 on the board that day used 278, 534, 717 and 970.
- **It judges what a person would see.** Hidden instructions are found by working out visibility (colour on background, off-screen
  position, zero size, clipping), not only by looking for known phrases.
- **It answers "as of" a date.** "Newest page wins" is wrong when the newest rule starts next year. The engine reads the dates in
  the text, including suspensions.
- **It goes to the record first.** Court opinions by citation, SEC filings, RFCs, Python proposals and vendors' own page indexes
  for agents (`llms.txt`) are looked up directly, before any web search result is trusted.
- **Open-web search that survives without a key.** Tavily is asked first if it is set up. Behind it, keyless engines take turns, rest when they ask for it, and drop results that have
  nothing to do with the question. We added that last rule after Bing answered a catering query with YouTube help pages.

## Why it matters for real agents

- **Less to read.** On 12 real pages, the median page held about 9,900 tokens and the first piece returned about 420. That first
  piece held the answer on 11 of the 12. (The pages and questions are ours, chosen from sources like those in the practice
  tasks, so this shows the size of the saving, not a benchmark score.)
- **Safer actions.** In the demo, a shop page tells the agent that a recalled lot is safe to ship. An agent that ships goods, pays
  invoices or answers customers must not take orders from a web page.
- **Fewer confident mistakes.** "Nobody answered", "the limit is 4 weeks" and "the case says so" are the kind of error that looks
  fine until someone checks.
- **Easy to adopt.** Three JSON calls on localhost, no account, no packages to install.

## Tests and results

| Check | Result (26 December 2026) |
| --- | --- |
| Benchmark script, local check mode (`bash run-benchmark.sh`) | Passed |
| Seven practice runs on the hub, in order | 12, 26, 41, 45, 51, 52 and 54 of 55 solved. Run 7: median 462 tokens a task, 425 calls, none failed, slowest reply 3.7 s |
| Hold-out questions, never tuned on | 19 of 23 first pieces hold the fact. The same questions gave 15 of 23 before the last large round of changes |
| Our other question sets, first look before tuning on them | 23 of 28, 23 of 30 and 15 of 24, as the engine stood each time. After tuning: 26, 29 and 22 |
| `python3 tests/run_tests.py` | 51 of 51 passed. Covers all six blockers, bad input, slow sites, 20 calls at once, failing search engines and errors in the middle of a search |
| `bash demo.sh` | 6 of 6 scenes as expected |
| False alarms | No injection warning on 16 real pages, among them OWASP's pages on prompt injection and RFC 9110 |
| Speed | `/find` usually 1 to 6 s, `/inspect` mostly under 1 s. With 12 calls at once the median is about 4 s, and `/find` always answers by about 12 s (limit 20 s) |

## How Produck was used

- The Produck benchmark contract and its check script were the specification: request shapes, limits, error codes and warnings
  follow it, and the check ran after every milestone.
- The Produck plugin was installed in Claude Code during the build. At the start we searched Produck for a workflow to reuse. The
  search was not available, because this computer was not linked to an account, so no saved workflow was reused.
- The published practice prompts guided the work. Sending them through the engine by hand led to the direct lookups, the resting
  search engines and better ranking of tables.

**Built with Claude Code.** A person set the goals and the rules and started every practice run. Claude Code wrote the code, the tests and
the documents. No answer to a practice task is stored in the engine: every fix is a general rule, and each of the seven runs showed which rules were still missing.

## Known limits

- The injection and spam rules can miss new wording. Text hidden by scripts is not recognised as hidden.
- Keyless search engines limit use. Under heavy load, open-web answers get thinner.
- One practice task, B9-5 (AWS Lambda for three readers), was not solved in any of the seven runs. A fix for its likely cause went in after
  run 7 and no graded run has tested it.
- Questions with several steps ("the person the river is named for…") are followed one link deep, for birth dates only. Longer chains should be
  split by the agent.
- On questions we had never tuned for, about one in five first pieces still misses the fact. Prices on long pricing pages are the most common miss.
- Site search, login walls and spam were tested on our own pages, modelled on the task descriptions.

More detail: [README.md](README.md) and [NOTES.md](NOTES.md).
