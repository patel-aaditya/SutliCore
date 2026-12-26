"""Candidate sources for /find."""
import concurrent.futures as cf
import html
import itertools
import json
import re
import threading
import time
import urllib.parse

import fetch
from textutil import STOP, clip, condense

# Two pools: a source running in OUTER may wait for lookups in INNER, never for its own pool.
OUTER = cf.ThreadPoolExecutor(96, thread_name_prefix="source")
INNER = cf.ThreadPoolExecutor(96, thread_name_prefix="lookup")


def _strip(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", s or "")).split())


def cand(url, title="", snippet="", date=None, via=""):
    return {"url": url, "title": clip(title, 200), "snippet": clip(snippet, 600), "date": date, "via": via}


_wiki, _wiki_next = threading.Lock(), [0.0]


def _wiki_search(ask):
    """One request at a time. When asked to slow down, wait once and ask again."""
    url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": clip(ask, 280), "format": "json", "srlimit": 6})
    for _ in range(2):
        with _wiki:
            wait = _wiki_next[0] - time.time()
            if wait > 2.5:
                return []
            time.sleep(max(0.0, wait))
            page = fetch.get(url, timeout=4)
            after = page.headers.get("retry-after") or ""
            fresh = time.time() - page.at < 5
            if fresh or page.status != 200:
                _wiki_next[0] = time.time() + (0.25 if page.status == 200 else min(int(after), 60) if after.isdigit() else 2)
        if page.status == 200:
            return json.loads(page.text).get("query", {}).get("search", [])
    return []


def wikipedia(query):
    """Every word must match there, so ask with the main words and again with the names alone, then drop words."""
    asks = list(dict.fromkeys([condense(query, 7), condense(query, 4)]))
    lists = [_wiki_search(a) for a in asks]
    words = asks[-1].split()
    while not any(lists) and len(words) > 1:
        words = words[:-1]
        lists = [_wiki_search(" ".join(words))]
    found = {}
    for row in itertools.zip_longest(*lists):
        for x in row:
            if x and not re.match(r"(?:Talk|User|Draft|Template|Portal|Category|File|Wikipedia)(?: talk)?:", x["title"]):
                found.setdefault(x["title"], x)
    return [cand("https://en.wikipedia.org/wiki/" + urllib.parse.quote(t.replace(" ", "_"), safe="(),:'!/"),
                 t + " - Wikipedia", _strip(x.get("snippet")), via="wikipedia") for t, x in list(found.items())[:9]]


def safe(fn, *a):
    """A failing source contributes nothing; it never breaks the search."""
    try:
        return fn(*a) or []
    except Exception:
        return []


_NAMED_THING = re.compile(r"\bnamesake (?:of|for) ([\w' -]{3,40}?)(?=\s+(?:and|with|birth|born|date|biography|who)\b|[,?.]|$)"
                          r"|\b(?:who|whom) (?:is |was )?((?:the )?[\w' -]{3,40}?) (?:is |was )?named (?:after|for)\b", re.I)


def titled(query):
    """Wikipedia articles whose exact title stands in the question."""
    words = re.findall(r"[^\s,;:?!\"“”()]+", query)[:24]
    names = []
    for n in range(min(8, len(words)), 0, -1):
        for i in range(len(words) - n + 1):
            part = words[i:i + n]
            if (n > 1 or len(words) < 4) and (part[0][:1].isupper() or part[0][:1].isdigit()) and part[-1].lower() not in STOP and len(" ".join(part)) > 4:
                names.append(re.sub(r"['’]s$", "", " ".join(part)).rstrip("."))
    m = _NAMED_THING.search(query)                      # "namesake of the unit volt": a common noun is the title here
    thing = re.sub(r"^(?:(?:the|a|an|si|unit|element|word|term|called)\s+)+", "", (m[1] or m[2]).strip(), flags=re.I) if m else ""
    if thing:
        names.insert(0, thing[:1].upper() + thing[1:])
    names = list(dict.fromkeys(names))[:50]
    if not names:
        return []
    page = fetch.get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "format": "json", "redirects": 1, "prop": "info|pageprops", "ppprop": "disambiguation", "titles": "|".join(names)}), timeout=4)
    if page.status != 200:                              # throttled: the article address of a proper name is easy to guess, and a wrong one is only a 404
        proper = [n for n in names if len(n.split()) >= 2 and all(x[:1].isupper() or x.lower() in STOP for x in n.split())]
        return [cand("https://en.wikipedia.org/wiki/" + urllib.parse.quote(n.replace(" ", "_"), safe="/:(),'!*"), n, via="wikipedia") for n in proper[:2]]
    data = json.loads(page.text).get("query", {})
    moved = {x["from"]: x["to"] for k in ("normalized", "redirects") for x in data.get(k, [])}
    real = {p["title"] for p in data.get("pages", {}).values() if "missing" not in p and "pageprops" not in p and p.get("length", 0) > 2500}
    out = []
    for n in names:                                     # longest names first
        t = moved.get(n, n)
        t = moved.get(t, t)
        if t in real and t not in out:
            out.append(t)
    return [{**cand("https://en.wikipedia.org/wiki/" + urllib.parse.quote(t.replace(" ", "_"), safe="/:(),'!*"), t, via="wikipedia"), "titled": 1} for t in out[:4]]


def gather(jobs, timeout, enough=None, soft=None, pool=None):
    """Run [(fn, args...)] in parallel and keep what finishes in time, in job order.
    After `soft` seconds, stop waiting as soon as `enough` items are in."""
    fs = [(pool or INNER).submit(safe, *j) for j in jobs]
    end = time.monotonic() + timeout
    left = set(fs)
    if soft:
        _, left = cf.wait(fs, timeout=soft)
        while left and time.monotonic() < end and sum(len(f.result()) for f in fs if f.done()) < enough:
            _, left = cf.wait(left, timeout=min(0.5, max(0.01, end - time.monotonic())), return_when=cf.FIRST_COMPLETED)
    else:
        cf.wait(fs, timeout=timeout)
    return [f.result() if f.done() else [] for f in fs]
