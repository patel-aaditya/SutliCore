"""Candidate sources beyond plain web search: the benchmark's site search and public primary records."""
import concurrent.futures as cf
import html
import json
import re
import urllib.parse

import fetch
import nobel
import parse
import releases
import sec
import search
import trust
from search import cand, safe
from textutil import parse_date, query_terms, stem, tokens

_URLKEY, _TITLEKEY = ("url", "link", "href", "permalink", "uri", "path"), ("title", "name", "heading", "headline", "subject")
_TEXTKEY = ("snippet", "summary", "description", "excerpt", "text", "content", "body", "abstract")
_NEXTKEY = ("next", "next_url", "nextUrl", "next_page", "nextPage", "next_page_url", "nextPageUrl")


def _fill(url, q, name=None):
    e = urllib.parse.quote_plus(q)
    if re.search(r"\{\w*\}|%7B\w*%7D|%s", url):
        return re.sub(r"\{\w*\}|%7B\w*%7D|%s", lambda m: e, url)
    p = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    names = [k for k, _ in pairs]
    key = name or next((k for k in names if k.lower() in ("q", "query", "search", "s", "term", "keywords", "text")), None) or \
        next((k for k, v in pairs if not v), None) or "q"
    pairs = [(k, v) for k, v in pairs if k != key] + [(key, q)]
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(pairs), ""))


def _json_items(data, base):
    """(items, next url or page token holder) from any JSON shape that lists linked records."""
    best, nxt = [], None
    stack = [data]
    while stack:
        d = stack.pop()
        if isinstance(d, dict):
            for k in _NEXTKEY:
                v = d.get(k)
                if isinstance(v, dict):
                    v = v.get("href") or v.get("url")
                if isinstance(v, (str, int)) and not isinstance(v, bool) and v:
                    nxt = nxt or v
            stack.extend(d.values())
        elif isinstance(d, list):
            got = []
            for x in d:
                if isinstance(x, str) and re.match(r"https?://", x):
                    got.append(cand(x, via="site"))
                if not isinstance(x, dict):
                    continue
                src = {**x, **x["_source"]} if isinstance(x.get("_source"), dict) else x
                u = next((src[k] for k in _URLKEY if isinstance(src.get(k), str)), None)
                if u:
                    date = next((parse_date(v) for k, v in src.items() if re.search("date|time|publish|updat", k, re.I) and isinstance(v, str) and parse_date(v)), None)
                    got.append(cand(urllib.parse.urljoin(base, u), next((str(src[k]) for k in _TITLEKEY if src.get(k)), ""),
                                    search._strip(next((str(src[k]) for k in _TEXTKEY if src.get(k)), "")), date and date.isoformat(), "site"))
            if len(got) > len(best):
                best = got
            stack.extend(x for x in d if isinstance(x, (dict, list)))
    return best, nxt


def _html_items(page):
    p = parse.parse(page.text)
    host = fetch.host_of(page.final_url)
    here = urllib.parse.urlsplit(page.final_url)
    out, nxt = [], None
    for href, text, rel, boiler in p.links:
        u = urllib.parse.urljoin(page.final_url, href)
        s = urllib.parse.urlsplit(u)
        if s.scheme not in ("http", "https"):
            continue
        if "next" in rel or re.fullmatch(r"\W*(?:next|older|more)(?: page| results)?\W*", text, re.I):
            nxt = nxt or u
            continue
        if boiler or not text or s.path == here.path or s.path in ("", "/") or re.fullmatch(r"\W*(?:\d+|prev\w*|first|last|home)\W*", text, re.I):
            continue
        if fetch.host_of(u) == host or not fetch.TEST_SITE.search(host):
            out.append(cand(u, text, via="site"))
    nxt = nxt or next((h for h, r, _ in p.alternates if r == "next"), None)
    return out, nxt, p.search_box or None


def _xml_items(text, base):
    out = []
    for m in re.finditer(r"(?s)<(item|entry|url)\b.*?</\1>", text):
        x = m.group(0)
        link = re.search(r"<link[^>]*href=[\"']([^\"']+)", x) or re.search(r"(?s)<(?:link|loc)>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</", x)
        if link:
            g = lambda t: search._strip(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"(?s)<{t}[^>]*>(.*?)</{t}>", x) or [0, ""])[1]))
            d = parse_date(g("updated") or g("pubDate") or g("published") or g("lastmod"))
            out.append(cand(urllib.parse.urljoin(base, html.unescape(link.group(1).strip())), g("title"), g("description") or g("summary"), d and d.isoformat(), "site"))
    return out


def _site_page(url, account):
    page = fetch.get(url, account=account, timeout=6)
    if page.status != 200:
        return [], None, None
    text = page.text.lstrip()
    if text[:1] in "{[":
        items, nxt = _json_items(json.loads(text), page.final_url)
        if isinstance(nxt, int) or nxt and not re.match(r"https?:|[/?]", nxt):       # a page number or cursor
            s = urllib.parse.urlsplit(url)
            k = "page" if str(nxt).isdigit() else "cursor"
            pairs = [(a, b) for a, b in urllib.parse.parse_qsl(s.query, keep_blank_values=True) if a != k] + [(k, str(nxt))]
            nxt = "?" + urllib.parse.urlencode(pairs)
        return items, nxt and urllib.parse.urljoin(url, nxt), None
    if text.startswith("<?xml") or re.match(r"<(?:rss|feed|urlset)\b", text):
        return _xml_items(text, page.final_url), None, None
    items, nxt, box = _html_items(page)
    return items, nxt and urllib.parse.urljoin(page.final_url, nxt), box


def site_search(search_url, query, account=None, max_pages=5):
    """Query a site's own search in several phrasings and follow its pagination."""
    terms = query_terms(query)
    words = [w for w in re.findall(r"[\w'’.-]+", query) if w.lower().strip(".") and tokens(w) and tokens(w)[0] in terms]
    asks = list(dict.fromkeys([query, " ".join(words[:8]), " ".join(words[:3])]))
    out, seen = [], set()

    def take(items):
        n = 0
        for c in items:
            k = c["url"].split("#")[0]
            if k not in seen and k.startswith("http"):
                seen.add(k)
                out.append(c)
                n += 1
        return n

    def run(url):
        got, box = [], None
        for _ in range(max_pages):
            try:
                items, nxt, b = _site_page(url, account)
            except (fetch.FetchError, ValueError):
                break
            box = box or b
            got += items
            if not nxt or not items or nxt == url or fetch.host_of(nxt) != fetch.host_of(url):
                break
            url = nxt
        return got, box

    fs = [search.INNER.submit(run, _fill(search_url, a)) for a in asks]
    cf.wait(fs, timeout=5)
    box = None
    for f in fs:
        if f.done() and not f.exception():
            take(f.result()[0])
            box = box or f.result()[1]
    if len(out) < 4 and len(words) > 3:                 # a strict search wants every word: ask for the topic alone
        take(run(_fill(search_url, " ".join(words[:2])))[0])
    if not out:                                         # wrong parameter name, or the endpoint wants single words
        tries = [_fill(search_url, words[0] if words else query, n) for n in dict.fromkeys([box or "q", "query", "s", "search"])]
        tries += [_fill(search_url, w) for w in sorted(words, key=len, reverse=True)[:3]] + [search_url]
        fs = [search.INNER.submit(run, u) for u in dict.fromkeys(tries)]
        cf.wait(fs, timeout=3)
        for f in fs:
            if f.done() and not f.exception():
                take(f.result()[0])
    return out[:60]


# ---------------------------------------------------------------- public primary records

_REPORTERS = {"us": "us", "fed": "f", "f": "f", "f2d": "f2d", "f3d": "f3d", "fsupp": "f-supp", "fsupp2d": "f-supp-2d", "fsupp3d": "f-supp-3d", "sct": "s-ct"}
CITE = re.compile(r"\b(\d{1,4})\s+(U\.\s?S\.|S\.\s?Ct\.|F\.\s?(?:Supp\.\s?)?(?:2d|3d)?|US|F2d|F3d)\s+(\d{1,5})\b")


def case_urls(text):
    out = []
    for v, rep, pg in CITE.findall(text):
        slug = _REPORTERS.get(re.sub(r"[^a-z0-9]", "", rep.lower()))
        if slug:
            out.append(f"https://static.case.law/{slug}/{v}/html/{int(pg):04d}-01.html")
    return list(dict.fromkeys(out))[:3]


def cases(query):
    name = re.search(r"[A-Z][\w.'’ ]*? v\.? [A-Z][\w.'’]*(?: [A-Z][\w.'’]*)*", query)
    return [{**cand(u, (name.group(0) if name else "Court opinion") + " (full opinion, Caselaw Access Project)", via="primary"), "sure": 0.9} for u in case_urls(query)]


def rfcs(query):
    return [{**cand(f"https://www.rfc-editor.org/rfc/rfc{n}.html", f"RFC {n}", via="primary"), "sure": 0.9}
            for n in dict.fromkeys(re.findall(r"\bRFC[\s-]?(\d{3,5})\b", query, re.I))][:3]


def peps(query):
    nums, via, sure = re.findall(r"\bPEP[\s-]?(\d{1,4})\b", query, re.I), "primary", 0.9
    if not nums and not (re.search(r"\bpython\b", query, re.I) and re.search(r"\b(?:peps?|proposals?)\b|\baccepted\b", query, re.I)):
        return []
    data = json.loads(fetch.get("https://peps.python.org/api/peps.json", timeout=5).text)
    if not nums:
        q = set(query_terms(query)) - {"python", "pep", "proposal", "accept", "enhancement"}
        w = {}
        titles = {n: set(tokens(d["title"])) for n, d in data.items()}
        for t in q:
            w[t] = 1 / (1 + sum(t in s for s in titles.values()))
        done = re.search(r"\baccepted\b|\bfinal\b", query, re.I)
        gone = () if re.search(r"\b(?:superseded|rejected|withdrawn|deferred|original|earlier)\b", query, re.I) else ("Superseded", "Rejected", "Withdrawn", "Deferred")
        scored = sorted(((len(q & s) + 0.9 * len(q & s) / (len(s) or 1) + any(x in query for x in re.findall(r"\w+ [^\w\s,.–-]+ \w+", data[n]["title"])) - 1.5 * bool(done and data[n]["status"] not in ("Accepted", "Final", "Active") or data[n]["status"] in gone), sum(w[t] for t in q & s), n)
                         for n, s in titles.items()), reverse=True)
        clear = scored[0][0] >= 3 and scored[0][0] > scored[1][0] + 0.1       # one title names what the question describes
        nums, via = [n for k, v, n in scored[:1 if clear else 5] if v > 0 and k >= 2], "primary" if clear else "guess"
        sure = 0.9 if clear else 0
    return [{**cand(f"https://peps.python.org/pep-{int(n):04d}/", f"PEP {n} – {data[str(int(n))]['title']}",
                    f"Status: {data[str(int(n))]['status']}", via=via), "sure": sure} for n in nums if str(int(n)) in data]


# Published page indexes of common projects, so official pages can be found without a search engine.
# {p} is the product name after the vendor name. Entries ending in llms.txt are indexes made for agents.
_INDEX = [
    (r"cloudflare", ["https://developers.cloudflare.com/{p}/llms.txt", "https://developers.cloudflare.com/llms.txt"]),
    (r"aws|amazon web services|(?-i:Amazon(?= [A-Z]))", ["https://aws.amazon.com/{p}/pricing/", "https://docs.aws.amazon.com/llms.txt"]),
    (r"google cloud|gcp", ["https://cloud.google.com/{p}/pricing", "https://docs.cloud.google.com/{p}/docs", "https://docs.cloud.google.com/{p}/docs/resources"]),
    (r"azure", ["https://azure.microsoft.com/en-us/pricing/details/{p}/", "https://learn.microsoft.com/en-us/azure/{p}/toc.json", "https://learn.microsoft.com/en-us/azure/azure-{p}/toc.json", "https://learn.microsoft.com/en-us/azure/storage/{p}s/toc.json", "https://learn.microsoft.com/en-us/azure/{p}/"]),
    (r"vercel", ["https://vercel.com/llms.txt"]), (r"stripe", ["https://docs.stripe.com/llms.txt"]),
    (r"supabase", ["https://supabase.com/llms.txt"]), (r"netlify", ["https://docs.netlify.com/llms.txt"]),
    (r"anthropic|claude", ["https://platform.claude.com/llms.txt"]), (r"openai", ["https://platform.openai.com/llms.txt"]),
    (r"digitalocean", ["https://docs.digitalocean.com/llms.txt"]), (r"fly\.io", ["https://fly.io/docs/"]),
    (r"kubernetes|k8s", ["https://kubernetes.io/releases/", "https://kubernetes.io/docs/concepts/"]),
    (r"docker", ["https://docs.docker.com/llms.txt"]), (r"terraform", ["https://developer.hashicorp.com/terraform/docs"]),
    (r"postgres\w*", ["https://www.postgresql.org/docs/{v}/bookindex.html", "https://www.postgresql.org/docs/{v}/index.html", "https://www.postgresql.org/support/versioning/"]),
    (r"sqlite", ["https://www.sqlite.org/changes.html", "https://www.sqlite.org/chronology.html", "https://www.sqlite.org/docs.html"]),
    (r"mysql", ["https://dev.mysql.com/doc/relnotes/mysql/8.4/en/"]), (r"redis", ["https://redis.io/docs/latest/"]),
    (r"django", ["https://docs.djangoproject.com/en/dev/releases/", "https://www.djangoproject.com/download/", "https://www.djangoproject.com/weblog/"]),
    (r"ruby", ["https://www.ruby-lang.org/en/downloads/releases/", "https://www.ruby-lang.org/en/news/"]),
    (r"go(?:lang)?(?= (?:\d|release|version|feature|programming|language|lang|series|blog|stable))|golang", ["https://go.dev/doc/devel/release", "https://go.dev/blog/all"]),
    (r"python", ["https://docs.python.org/3/contents.html", "https://www.python.org/downloads/", "https://devguide.python.org/versions/"]),
    (r"node(?:\.?js)", ["https://nodejs.org/en/about/previous-releases", "https://nodejs.org/api/index.html"]),
    (r"rust", ["https://doc.rust-lang.org/beta/releases.html", "https://blog.rust-lang.org/"]),
    (r"php", ["https://www.php.net/releases/", "https://www.php.net/supported-versions.php"]),
    (r"react", ["https://react.dev/versions", "https://react.dev/blog"]), (r"next\.?js", ["https://nextjs.org/docs/llms.txt"]),
    (r"java|openjdk", ["https://openjdk.org/projects/jdk/"]), (r"linux kernel", ["https://www.kernel.org/"]),
    (r"ubuntu", ["https://releases.ubuntu.com/"]), (r"debian", ["https://www.debian.org/releases/"]),
    (r"iana|http status codes?|character sets?|charsets?|mibenum|port numbers?", ["https://www.iana.org/protocols"]),
    (r"acl|emnlp|naacl|eacl|anthology", ["https://aclanthology.org/venues/{a}/", "https://aclanthology.org/"]),
    (r"nobel", ["https://www.nobelprize.org/prizes/{n}/", "https://www.nobelprize.org/prizes/lists/all-nobel-prizes/"]),
]


trust._vendors[:] = [(re.compile(rf"\b(?:{p})\b", re.I), {trust.site(urllib.parse.urlsplit(u).hostname) for u in us}) for p, us in _INDEX]


def _links_of(url):
    """[(url, text)] listed by an index page, Markdown or HTML."""
    page = fetch.get(url, timeout=5)
    if page.status != 200:
        return []
    if url.endswith("/toc.json"):
        out, todo = [], [json.loads(page.text)]
        while todo:
            x = todo.pop()
            if isinstance(x, list):
                todo += x[::-1]
            elif isinstance(x, dict):
                if x.get("href") and x.get("toc_title"):
                    out.append((urllib.parse.urljoin(url, x["href"]), x["toc_title"]))
                todo += [x.get("children") or [], x.get("items") or []]
        return [(u, t) for u, t in out if u.startswith(url[:-8]) and "?" not in u]      # this product's own pages
    if url.endswith(".txt") or page.ctype.startswith("text/plain"):
        got = re.findall(r"\[([^\]]+)\]\((https?://[^)\s]+)\)(?::\s*([^\n]*))?", page.text)
        out = [(u, t + (" - " + d[:160] if d else "")) for t, u, d in got]
        for line in page.text.split("\n"):           # "- [Guide](...): text [llms.txt](nested index)"
            m = re.search(r"\[([^\]]+)\]\(.*\]\((https?://[^)\s]+llms\.txt)\)", line)
            if m:
                out.append((m.group(2), m.group(1)))
        return out
    p = parse.parse(page.text)
    slug = lambda u: re.sub(r"[-_/]+", " ", urllib.parse.urlsplit(u).path).strip()
    links = [(urllib.parse.urljoin(page.final_url, h).split("#")[0], t) for h, t, _, _ in p.links if t]
    return [(u, slug(u) if re.fullmatch(r"\W*(?:read |learn |see )?(?:more|here|link|details|next)\W*", t, re.I) else t) for u, t in links]


def _human(u):
    """The page a person would open, for an index that lists Markdown copies."""
    if "docs.aws.amazon.com" in u:
        return re.sub(r"\.md$", ".html", u)
    return re.sub(r"(?:/index)?\.md$", "/", u)


def _short(p, title):
    """"sqs" is what "Amazon Simple Queue Service Developer Guide" spells out."""
    return len(p) >= 3 and p.upper() in "".join(re.findall(r"\b[A-Z]", title))


_OCCASION = set(tokens("launch production review readiness evaluation assessment check audit"))


def docs(query, who=None):
    jobs, vendor, scope = [], set(), set()
    for pat, urls in _INDEX:
        m = re.search(rf"\b(?:{pat})\b", query, re.I)
        if not m:
            continue
        vendor |= set(tokens(m.group(0)))
        rest = [w for w in re.findall(r"[A-Za-z][\w-]*", query[m.end():])[:3]]
        prods = ["-".join(rest[:n]).lower() for n in (1, 2) if len(rest) >= n] or [""]
        if any("{p}" in u for u in urls):
            scope |= {p for p in prods if p}
        ver = re.search(r"\b(\d{1,2})\b", query[m.end():m.end() + 12])
        nobel = re.search(r"\b(physics|chemistry|medicine|literature|peace)\b", query, re.I)
        for u in urls:
            for p in prods if "{p}" in u else [""]:
                if "{p}" in u and not p or "{n}" in u and not nobel:
                    continue
                jobs.append(u.replace("{p}", p).replace("{v}", ver.group(1) if ver else "current").replace("{a}", m.group(0).lower())
                            .replace("{n}", nobel.group(1).lower() if nobel else ""))
    if not jobs:
        return []
    jobs = list(dict.fromkeys(jobs))[:10]
    want = query_terms(query)
    role = who.terms if who else set()
    if role:                                            # "launch review" is why the reader asks, not what the page is about
        want = [w for w in want if w not in _OCCASION] or want
    listed = dict(zip(jobs, search.gather([(_links_of, u) for u in jobs], 5)))
    nested = []
    for u, links in listed.items():                     # an index of indexes: open the ones the query names
        subs = [(len(set(want) & set(tokens(t.split(" - ")[0]))) + 4 * bool(scope & set(urllib.parse.urlsplit(l).path.lower().split("/")) or any(_short(p, t.split(" - ")[0]) for p in scope)) + ("guide" in t.lower() or "/dg/" in l), l) for l, t in links if l.endswith("llms.txt")]
        nested += [l for n, l in sorted(subs, reverse=True)[:2] if n >= 1]
    pages = [u for u in jobs if not u.endswith((".txt", ".json")) and listed.get(u)]
    if nested:
        extra = [u for u in dict.fromkeys(nested) if u not in listed][:3]
        listed.update(zip(extra, search.gather([(_links_of, u) for u in extra], 4)))
    if pages and not nested and not role:           # a manual's contents page may list chapters only: look inside the likeliest ones
        fits = lambda t: len([x for x in tokens(re.sub(r"^[\d.]+", "", t)) if x in want and x not in vendor])
        seq = f" {' '.join(tokens(query))} "
        exact = any(len(n) > 1 and f" {' '.join(n)} " in seq for u in pages for _, t in listed[u] for n in [tokens(re.sub(r"^[\d.]+", "", t))])
        subs = {}
        for u in pages:
            for l, t in listed[u]:
                name = tokens(re.sub(r"^[\d.]+", "", t))
                if 0 < fits(t) and len(name) <= 3 and l not in listed and urllib.parse.urlsplit(l).netloc == urllib.parse.urlsplit(u).netloc:
                    subs[l] = max(subs.get(l, 0), fits(t) / len(name))
        if not exact and subs:
            extra = sorted(subs, key=lambda l: (-subs[l], l))[:4]
            listed.update(zip(extra, search.gather([(_links_of, u) for u in extra], 3)))
    scored, df, bag = {}, {}, {}
    topic, asked = set(want) - vendor, set(re.findall(r"20\d\d", query))
    roots = {u for u in jobs if re.search(r"//[^/]+/(?:llms\.txt)?$", u)}
    for src, links in listed.items():
        for l, t in links:
            if l in bag:                            # an index lists a page under several headings: keep the one asked for
                if len(set(want) & set(tokens(t))) > len(set(want) & set(tokens(bag[l][0]))):
                    bag[l] = (t, bag[l][1] | set(tokens(t)))
                continue
            words = set(tokens(t + " " + urllib.parse.urlsplit(l).path))
            if scope and not l.endswith("llms.txt") and not src.endswith("/toc.json") and not scope & set(urllib.parse.urlsplit(l).path.lower().split("/")) \
                    and not {stem(p) for p in scope} & set(tokens(t)):
                continue                            # another product of the same vendor
            if not scope and src in roots and topic and not (topic - _OCCASION or role or topic) & words:
                continue                            # a vendor-wide index: the page must name the topic
            bag[l] = (t, set(tokens(t + " " + re.sub(r"[/_.-]", " ", urllib.parse.urlsplit(l).path))))
    for t in set(want) | role:
        df[t] = sum(t in b for _, b in bag.values())
    first = lambda l: re.split(r"[-_.]", urllib.parse.urlsplit(l).path.rstrip("/").rsplit("/", 1)[-1])[0].lower()
    family = {}
    for l in bag if role else ():
        family[first(l)] = family.get(first(l), 0) + 1
    for l, (t, b) in bag.items():
        if l.endswith((".txt", ".xml", ".zip", ".pdf.gz")) or len(t) < 2:
            continue
        v = sum(1 / (1 + df[x]) ** 0.5 for x in want if x in b) + 1.2 * sum(1 / (1 + df[x]) ** 0.5 for x in role if x in b)
        if v > 0:
            name = tokens(t.split(" - ")[0])
            if scope & set(urllib.parse.urlsplit(l).path.lower().split("/")):
                v *= 1.4
            years = set(re.findall(r"20\d\d", f"{t} {l}"))
            if years and asked:
                v *= 1.6 if years & asked else 0.5
            v *= 0.4 + len([x for x in name if x in role or x in want]) / (len(name) or 1)      # "Limits" beats "Rate limiting binding"
            if len(name) > 1 and " ".join(name) in " ".join(tokens(query)):
                v *= 1.5                                # the question says the page's very title
            if role:                                    # and a page on the whole concern beats one on a single feature
                slug = tokens(re.sub(r"[/_.-]", " ", urllib.parse.urlsplit(l).path.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]))
                v *= 0.4 + len([x for x in slug if x in role or x in want]) / (len(slug) or 1)
                if family[first(l)] >= 4 and stem(first(l)) not in role | set(want):
                    v *= 0.6                            # one of a feature's own pages
            u = _human(l)
            scored[u] = max(scored.get(u, (0, ""))[0], v), t
    top = sorted(scored.items(), key=lambda x: -x[1][0])[:12 if role else 8]
    out = [cand(u, t.split(" - ")[0], t, via="docs") for u, (v, t) in top]
    vol = next((m.group(1) for c in out for m in [re.match(r"https://aclanthology\.org/volumes/([\w.-]+)/", c["url"])] if m), None)
    if vol and re.search(r"front ?matter|accept|preface|chairs?|statistics|how many", query, re.I):
        out.insert(0, cand(f"https://aclanthology.org/{vol}.0.pdf", "Front matter of the proceedings", "Preface, message from the program chairs, committees, accepted papers", via="docs"))
    index = [cand(u, "", "", via="docs") for u in pages[:4]]
    if role:                                        # an index page is only a lead when it is about the reader's concern
        fits = [c for c in index if {stem(x) for x in re.findall(r"[a-z]+", c["url"].lower())} & role]
        return fits + out + [c for c in index if c not in fits]
    if re.search(r"\b(?:releases?|released|versions?|newest|latest|dates?|shipped|series|stable)\b", query, re.I):
        return index + out                          # release history lives on the index page itself
    return out[:2] + index + out[2:]


def w3c(query):
    return [{**cand(f"https://www.w3.org/TR/WCAG{a}{b}/", f"Web Content Accessibility Guidelines (WCAG) {a}.{b}", via="primary"), "sure": 0.9}
            for a, b in dict.fromkeys(re.findall(r"\bWCAG[\s-]?(\d)\.(\d)\b", query, re.I))][:2]


def primary(query):
    """Known public records the query names by citation, number or filing."""
    out = []
    for group in search.gather([(cases, query), (rfcs, query), (w3c, query), (peps, query), (sec.candidates, query),
                               (releases.candidates, query), (releases.proceedings, query), (nobel.candidates, query)], 7):
        out += group
    return out
