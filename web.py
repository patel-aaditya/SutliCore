"""Open-web search that keeps working without a key.

Tavily answers first when there is a key or a signed-in tvly command. Otherwise the engines below take turns: each gets one request at a time, spaced
out; one that refuses or shows a bot challenge is left alone for a while, not worked around. Answers are kept on disk, and
if every engine is down, the sources cited by the best Wikipedia articles and older saved answers still give candidates."""
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import env  # noqa: F401  (reads .env)
import fetch
from textutil import clip, condense, tokens
import search

FRESH, WEAK, STALE = 24 * 3600, 300, 30 * 86400    # how long saved answers count: good ones, those of backup engines only, last resort
ENOUGH = 5


class Refused(Exception):
    """The engine asked us to stop. `wait` is how long to leave it alone."""

    def __init__(self, wait):
        super().__init__(wait)
        self.wait = wait


def _call(url, timeout, headers=None, body=None):
    req = urllib.request.Request(url, data=body and json.dumps(body).encode(),
                                 headers={"User-Agent": fetch.UA, "Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429, 503):
            after = e.headers.get("Retry-After") or ""
            raise Refused(min(int(after), 900) if after.isdigit() else 60 if e.code in (429, 503) else 600)
        raise


# ---- engines: (query, timeout) -> candidates

def _tavily_login():
    """(key, tvly command): a key from the environment, .env or tvly's own settings, else the tvly command if it is signed in.
    Neither may be logged or appear in an error."""
    key, conf = os.environ.get("TAVILY_API_KEY"), {}
    if not key:
        try:
            with open(os.path.expanduser("~/.tavily/config.json"), encoding="utf-8") as f:
                conf = json.load(f)
            key = next((conf[k] for k in ("api_key", "apiKey", "TAVILY_API_KEY") if isinstance(conf.get(k), str) and conf[k]), None)
        except (OSError, ValueError, AttributeError, TypeError):
            conf = {}
    return key, None if key or not conf else shutil.which("tvly")


def _tvly(command, query, timeout):
    """Ask through the tvly command, which renews its own sign-in. The query goes in as input, so it is never read as an option."""
    try:
        p = subprocess.run([command, "search", "--json", "--max-results", "10", "-"], input=query, capture_output=True,
                           text=True, timeout=timeout, cwd=os.path.expanduser("~"))
    except subprocess.TimeoutExpired:
        raise TimeoutError("tvly") from None
    if p.returncode:
        slow = re.search(r"too many|rate.?limit|\b429\b", p.stdout + p.stderr, re.I)
        used_up = re.search(r"quota|credits?\b|usage limit|plan.{0,20}limit|\b43[23]\b|unauthori|\b401\b|log ?in\b", p.stdout + p.stderr, re.I)
        raise Refused(60 if slow else 600) if slow or used_up else OSError("tvly")
    return p.stdout


def tavily(query, timeout):
    key, command = _tavily_login()
    query = clip(query, 380)
    d = json.loads(_tvly(command, query, timeout) if command else
                   _call("https://api.tavily.com/search", timeout, {"Authorization": f"Bearer {key}"}, {"query": query, "max_results": 10}))
    return [search.cand(x["url"], x.get("title"), x.get("content"), via="web") for x in d.get("results", []) if x.get("url")]


def ddg(query, timeout):
    page = fetch.get("https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": clip(query, 380)}), timeout=timeout)
    if page.status != 200 or "anomaly-modal" in page.text:
        raise Refused(600)
    out = []
    for chunk in re.split(r'<div class="result results_links', page.text)[1:]:
        m = re.search(r'(?s)class="result__a" href="([^"]+)"[^>]*>(.*?)</a>', chunk)
        if not m or chunk.startswith("_ad") or "result--ad" in chunk[:200]:
            continue
        href = html.unescape(m[1])
        url = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).get("uddg", [href])[0]
        sn = re.search(r'(?s)class="result__snippet"[^>]*>(.*?)</a>', chunk)
        if "duckduckgo.com/y.js" not in url:
            out.append(search.cand(url, search._strip(m[2]), search._strip(sn[1]) if sn else "", via="web"))
    return out


def exa(query, timeout):
    """Exa's hosted MCP server, which its docs open to keyless use at a free rate limit."""
    raw = _call("https://mcp.exa.ai/mcp", timeout, {"Accept": "application/json, text/event-stream"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "web_search_exa", "arguments": {"query": clip(query, 380), "numResults": 10}}})
    lines = [x[5:] for x in raw.splitlines() if x.startswith("data:")] or [raw]
    msg = json.loads(lines[-1])
    res = msg.get("result") or {}
    text = "\n".join(c.get("text", "") for c in res.get("content", []))
    if msg.get("error") or res.get("isError"):
        raise Refused(120)
    out = []
    for part in re.split(r"(?m)^(?=Title: )", text):
        m = re.match(r"Title: (.*)\nURL: (\S+)", part)
        if m and "//exa.ai/" not in m[2]:
            day = re.search(r"(?m)^Published: (\d{4}-\d\d-\d\d)", part)
            body = re.split(r"(?m)^(?:Highlights|Text):", part, maxsplit=1)
            out.append(search.cand(m[2], m[1], " ".join(body[-1].split()) if len(body) > 1 else "", day and day[1], "web"))
    return out


def marginalia(query, timeout):
    """Independent index of small sites; its docs offer the shared key 'public', which is often over its limit."""
    d = json.loads(_call("https://api2.marginalia-search.com/search?" + urllib.parse.urlencode(
        {"query": condense(query, 6), "count": 10}), timeout, {"API-Key": "public"}))
    return [search.cand(x["url"], x.get("title"), x.get("description"), via="web") for x in d.get("results", [])]


def mwmbl(query, timeout):
    """Open-source, non-profit index with an open API."""
    d = json.loads(_call("https://api.mwmbl.org/api/v1/search/?" + urllib.parse.urlencode({"s": condense(query, 4)}), timeout))
    join = lambda v: "".join(p.get("value", "") for p in v or [])
    return [search.cand(x["url"], join(x.get("title")), join(x.get("extract")), via="web") for x in d if x.get("url")]


def cited(query, timeout):
    """The web pages that the best Wikipedia articles cite for this subject: sources a human picked."""
    out, want, end = [], set(tokens(query)), time.monotonic() + timeout
    for c in search.wikipedia(query)[:2]:
        left = end - time.monotonic()
        if left < 0.5:
            break
        for m in re.finditer(r"(?s)<cite\b[^>]*>(.*?)</cite>", fetch.get(c["url"], timeout=left).text):
            a = re.search(r'(?s)<a [^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', m[1])
            if a and not re.search(r"//(?:web\.archive|archive|doi|books\.google|www\.worldcat|search\.worldcat|\w+\.wikipedia)\.", a[1]):
                text = search._strip(m[1])
                out.append((-len(want & set(tokens(text))), len(out), search.cand(html.unescape(a[1]), search._strip(a[2]), text, via="web")))
    return [c for n, _, c in sorted(out, key=lambda x: x[:2])[:8] if n < 0]


class Engine:
    def __init__(self, fn, gap, timeout=4.0, at_once=1):
        self.fn, self.gap, self.timeout = fn, gap, timeout
        self.name, self.lock, self.next = fn.__name__, threading.BoundedSemaphore(at_once), 0.0

    def ask(self, query, left):
        """Candidates about the query, or [] when the engine is resting, busy, down or off topic."""
        start = time.monotonic()
        if time.time() < _rest().get(self.name, 0) or not self.lock.acquire(timeout=max(0.1, min(left, 3))):
            return []
        try:
            time.sleep(max(0.0, min(self.next - time.time(), self.gap)))
            left -= time.monotonic() - start
            if left < 0.4 or time.time() < _rest().get(self.name, 0):
                return []
            self.next = time.time() + self.gap
            return on_topic(query, self.fn(query, min(self.timeout, left)))
        except Refused as e:
            _rest(self.name, e.wait)
        except Exception:
            _rest(self.name, 20)
        finally:
            self.lock.release()
        return []


MAIN = [Engine(ddg, 2.0), Engine(exa, 1.0)]                  # take turns
BACKUP = [Engine(marginalia, 2.0, 3), Engine(mwmbl, 1.0, 3)]
LAST = Engine(cited, 0.0, 4)
_paid, _turn, _lock, _resting = Engine(tavily, 0.0, 4.5, at_once=6), [0], threading.Lock(), None
_stamp = 0


def _dir():
    d = os.path.join(fetch.CACHE_DIR, "search")
    os.makedirs(d, exist_ok=True)
    return d


def _write(path, data):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _rest(name=None, wait=0):
    """Which engines are to be left alone, and until when. Kept on disk, so a restart does not ask again too early."""
    global _resting, _stamp
    with _lock:
        path = os.path.join(_dir(), "resting.json")
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            stamp = 0
        if _resting is None or stamp != _stamp:          # also what another server on this machine learned
            _stamp = stamp
            try:
                _resting = {k: float(v) for k, v in json.load(open(path)).items()}
            except (OSError, ValueError, AttributeError):
                _resting = {}
        if name:
            _resting[name] = time.time() + wait
            _write(path, _resting)
            _stamp = -1
        return _resting


def on_topic(query, cands):
    """Some engines hand bots unrelated pages instead of an error; a result must share words with the query."""
    want = set(tokens(condense(query, 8)))
    need = 2 if len(want) >= 3 else 1
    return [c for c in cands if c["url"].startswith("http")
            and len(want & set(tokens(" ".join((c["title"], c["snippet"], re.sub(r"\W+", " ", c["url"])))))) >= need]


def _saved(query, age):
    try:
        d = json.load(open(_path(query), encoding="utf-8"))
        return d["results"] if time.time() - d["at"] < (min(age, WEAK) if age == FRESH and d.get("weak") else age) else []
    except (OSError, ValueError, KeyError):
        return []


def _path(query):
    kind = "tavily" if any(_tavily_login()) else "free"
    return os.path.join(_dir(), hashlib.sha256(f"{kind}\n{' '.join(query.split()).lower()}".encode()).hexdigest()[:32] + ".json")


def web(query, budget=6.5):
    got = _saved(query, FRESH)
    if got:
        return got
    end = time.monotonic() + budget
    paid = any(_tavily_login())
    if paid:
        got = _paid.ask(query, budget)
    weak = not got
    if len(got) < ENOUGH:
        with _lock:
            _turn[0] += 1
            n = _turn[0] % len(MAIN)
        seen = {c["url"] for c in got}
        for e in MAIN[n:] + MAIN[:n] + BACKUP + [LAST]:
            left = end - time.monotonic()
            if len(got) >= ENOUGH or left < 0.4:
                break
            new = e.ask(query, left)
            weak = weak and (paid or not (new and e in MAIN))      # ask Tavily again soon if it was down
            for c in new:
                if c["url"] not in seen:
                    seen.add(c["url"])
                    got.append(c)
    if got:
        _write(_path(query), {"at": time.time(), "weak": weak, "results": got})
        return got
    return _saved(query, STALE)
