"""Release series of well-known projects: which one is newest, which came before it, and the official page that says so."""
import concurrent.futures as cf
import datetime as dt
import json
import re
import urllib.parse

import dates
import fetch
from search import cand
from textutil import find_dates

_POOL = cf.ThreadPoolExecutor(8, thread_name_prefix="releases")


def _get(url):
    page = fetch.get(url, timeout=6)
    return page.text if page.status == 200 else ""


def _plain(html):
    return " ".join(re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]+>", " ", html).split())


def _rows(url, pattern, page):
    """{version: (date, official page)} from an index that lists versions with dates."""
    out = {}
    for m in re.finditer(pattern, _get(url), re.S):
        g = m.groupdict()
        found = find_dates(g["d"].replace("Sept.", "Sep."))
        if found:
            v = tuple(int(x) for x in g["v"].split("."))
            link = urllib.parse.urljoin(url, g["u"]) if g.get("u") else page(v, found[0][0])
            out.setdefault(v, (found[0][0], link))
    return out


def _go():
    return _rows("https://go.dev/doc/devel/release", r"go(?P<v>1\.\d+)(?:\.0)? \(released (?P<d>[\d-]+)\)", lambda v, d: f"https://go.dev/blog/go{v[0]}.{v[1]}")


def _ruby():
    return _rows("https://www.ruby-lang.org/en/downloads/releases/", r"<td>Ruby (?P<v>\d+\.\d+)\.0</td>\s*<td>(?P<d>[\d-]+)</td>.{0,300}?href=\"(?P<u>/en/news/[^\"]+)\"", None)


def _sqlite():
    return _rows("https://www.sqlite.org/chronology.html", r"(?P<d>\d{4}-\d\d-\d\d)(?:(?!\d{4}-\d\d-\d\d).){0,200}?(?P<u>releaselog/3_\d+(?:_0)?\.html)\">(?P<v>3\.\d+)(?:\.0)?<", None)


def _python():
    return _rows("https://www.python.org/downloads/", r"Python (?P<v>3\.\d+)\.0</a></span>\s*<span class=\"release-date\">(?P<d>[^<]+)<",
                 lambda v, d: f"https://www.python.org/downloads/release/python-{v[0]}{v[1]}0/")


def _rust():
    posts = _POOL.submit(_get, "https://blog.rust-lang.org/releases/")
    def post(v, d):                                     # the blog's own link for that day: the first ones are named otherwise
        m = re.search(rf"href=\"?(?:https://blog\.rust-lang\.org)?(/{d:%Y/%m/%d}/Rust-[\d.]+?(?:\.html|/)?)[\"\s>]", posts.result())
        return urllib.parse.urljoin("https://blog.rust-lang.org/", m[1] if m else f"/{d:%Y/%m/%d}/Rust-{v[0]}.{v[1]}.0/")
    return _rows("https://doc.rust-lang.org/stable/releases.html", r"Version (?P<v>1\.\d+)\.0 \((?P<d>[\d-]+)\)", post)


def _postgres():
    return _rows("https://www.postgresql.org/support/versioning/", r"<td[^>]*>(?P<v>\d{2})</td>\s*<td[^>]*>[\d.]+</td>\s*<td[^>]*>\w+</td>\s*<td[^>]*>(?P<d>[^<]+)<",
                 lambda v, d: f"https://www.postgresql.org/docs/release/{v[0]}.0/")


def _node():
    out = {}
    for x in json.loads(_get("https://nodejs.org/dist/index.json") or "[]"):
        v = re.fullmatch(r"v(\d+)\.0\.0", x["version"])
        if v:
            out[(int(v[1]),)] = (dt.date.fromisoformat(x["date"]), "https://nodejs.org/en/about/previous-releases")
    return out


def _django():
    base = "https://docs.djangoproject.com/en/"
    seen = {tuple(int(x) for x in v.split(".")) for v in re.findall(r"href=\"(?:[^\"]*/)?(\d+\.\d+)/\"", _get(base + "dev/releases/"))}
    vs = sorted((v for v in seen if v >= (2, 0)), reverse=True)[:9]
    def one(v):
        n = f"{v[0]}.{v[1]}"
        for u in (f"{base}{n}/releases/{n}/", f"{base}dev/releases/{n}/"):
            text = _plain(_get(u))
            i = text.find(f"Django {n} release notes", 200)
            head = text[max(0, text.find("Welcome to Django") - 200): text.find("Welcome to Django")] or text[i:i + 200]
            when = find_dates(head)
            if when and not re.search(r"expected|under development", head, re.I):
                return v, (when[-1][0], u)
        return None
    return dict(x for x in _POOL.map(one, vs) if x)


# name in the query, the series, which versions are long-term support, the index page
_PROJECTS = [
    (r"go(?:lang)?(?= (?:\d|release|version|feature|programming|language|lang|series|minor|major|stable|first|initial))|golang", "Go", _go, None, "https://go.dev/doc/devel/release"),
    (r"ruby(?! on)", "Ruby", _ruby, None, "https://www.ruby-lang.org/en/downloads/releases/"),
    (r"sqlite", "SQLite", _sqlite, None, "https://www.sqlite.org/chronology.html"),
    (r"django", "Django", _django, lambda v: v[1] == 2, "https://www.djangoproject.com/download/"),
    (r"python", "Python", _python, None, "https://www.python.org/downloads/"),
    (r"rust", "Rust", _rust, None, "https://doc.rust-lang.org/stable/releases.html"),
    (r"postgres\w*", "PostgreSQL", _postgres, None, "https://www.postgresql.org/support/versioning/"),
    (r"node\.?js", "Node.js", _node, lambda v: v[0] % 2 == 0, "https://nodejs.org/en/about/previous-releases"),
]
_ASKS = re.compile(r"\b(?:series|feature|minor|major|lts|long[- ]term|initial|first|original|branch)\b", re.I)
_WHEN = re.compile(r"\b(?:release[sd]?|stable|shipped?|dates?|newest|latest|announce\w*|version)\b", re.I)
_EARLIER = re.compile(r"\b(?:previous|prior|preceding|earlier|second|penultimate|one before|before (?:it|that|the))\b", re.I)


def candidates(query):
    whole = re.search(r"\breleas|\bannounc|\bshipped\b", query, re.I) and re.search(r"(?i:[a-z]) v?(\d{1,2})\b(?!\.\d|(?i: (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)))", query)
    if not (_WHEN.search(query) and (_ASKS.search(query) or whole or re.search(r"[A-Za-z] v?\d+\.\d+\b(?!\.\d)", query))) or re.search(r"\b(?:PEP|proposal)\b", query, re.I):
        return []
    for pat, name, load, lts, index in _PROJECTS:
        if not re.search(rf"\b(?:{pat})\b", query, re.I):
            continue
        rows = load()
        if not rows:
            return []
        day = dates.as_of(query) or dates.today()
        vs = sorted((v for v, (d, _) in rows.items() if d <= day), reverse=True)
        if lts and re.search(r"\blts\b|long[- ]term", query, re.I):
            vs = [v for v in vs if lts(v)]
        named = [v for v in vs if (re.search(rf"\b{v[0]}\.{v[1]}\b", query) if len(v) > 1 else whole and int(whole[1]) == v[0])] if not re.search(r"newest|latest|recent", query, re.I) else []
        if not named and not _ASKS.search(query) and re.search(r"[A-Za-z] v?\d+\b", query):
            return []                                   # a version this index does not list: say nothing rather than name another
        both = re.search(r"\btwo\b|\bboth\b|\band the (?:one|previous|prior|preceding|earlier)\b", query, re.I)
        pick = named or (vs[1:2] if _EARLIER.search(query) and not both else vs[:2] if both else vs[:1])
        out = []
        for i, v in enumerate(pick[:2]):
            d, u = rows[v]
            n = ".".join(map(str, v))
            out.append({**cand(u, f"{name} {n} release", f"{name} {n} was first released on {d.isoformat()}.", d.isoformat(), "primary"), "sure": 1 - 0.1 * i})
        return out + ([{**cand(index, f"{name} releases", "", via="primary"), "sure": 0.6}] if out and index != out[0]["url"] else [])
    return []


def proceedings(query):
    """Front matter of a computational linguistics conference: the newest edition, the one before, or the year named."""
    m = re.search(r"\b(ACL|EMNLP|NAACL|EACL)\b", query)
    if not m or not re.search(r"front ?matter|accept|proceedings|preface|submissions", query, re.I):
        return []
    v = m.group(1).lower()
    years = sorted({int(y) for y in re.findall(rf"/events/{v}-(20\d\d)", _get(f"https://aclanthology.org/venues/{v}/"))}, reverse=True)
    day = dates.as_of(query)
    years = [y for y in years if not day or y <= day.year]
    named = [y for y in years if re.search(rf"\b{y}\b", query)] if not day else []
    pick = named or (years[1:2] if _EARLIER.search(query) else years[:1])
    vol = {"acl": "acl-long", "emnlp": "emnlp-main"}.get(v, f"{v}-long")
    return [{**cand(f"https://aclanthology.org/{y}.{vol}.0.pdf", f"Front matter of the {m.group(1)} {y} proceedings", "", f"{y}-01-01", "primary"), "sure": 1.0} for y in pick[:2]]
