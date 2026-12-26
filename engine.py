"""The three calls: find, inspect, open."""
import concurrent.futures as cf
import json
import re
import threading
import time
import urllib.parse
from collections import OrderedDict

import dates
import fetch
import parse
import passages
import pdf
import rank
import search
import sec
import signals
import slices as slicer
import sources
import trust
import web
import work
from roles import Role
from textutil import clip, condense, find_dates, sentences, tokens

PAGES = cf.ThreadPoolExecutor(96, thread_name_prefix="pages")
PARTS = cf.ThreadPoolExecutor(48, thread_name_prefix="parts")     # stylesheets and alternates that a page load waits for
_docs, _lock = OrderedDict(), threading.Lock()


class EngineError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Doc:
    def __init__(self, page, parsed, slices):
        self.url, self.page, self.parsed, self.slices = page.url, page, parsed, slices
        self.title = parsed.title or parsed.h1 or page.url
        self.date = self.published = self.state = self.facts = None
        self.warnings, self.timeline = [], []


def _plain_md(t):
    """Markdown without its marks: "[environment variables](x.md)" -> "environment variables"."""
    t = re.sub(r"<a name=[^>]*></a>|<!--.*?-->", "", t, flags=re.S)
    t = re.sub(r"!?\[([^\[\]]*)\]\((?:<[^>]*>|[^()\s]*(?:\([^()\s]*\))?[^()\s]*)(?:\s+\"[^\"]*\")?\)", lambda m: m[1].strip(), t)
    return re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", re.sub(r"<br\s*/?>", " ", t))


def _md_lines(raw):
    """The tables and list items of one Markdown paragraph as blocks, or None when it is plain text."""
    lines = raw.split("\n")
    if len(lines) >= 3 and lines[0].lstrip().startswith("|") and re.fullmatch(r"[|\s:-]+", lines[1]):
        rows = [passages._cells(x) for x in lines if x.lstrip().startswith("|")]
        return [parse.Block("table", "", rows=[rows[0]] + rows[2:], head=1)]
    if not re.match(r"\s*(?:[-+*]|\d+\.)\s", raw):
        return None
    out = []
    for x in lines:
        m = re.match(r"\s*(?:[-+*]|\d+\.)\s+(.*)", x)
        if m or not out:
            out.append(m[1] if m else x.strip())
        else:
            out[-1] += " " + x.strip()
    return [parse.Block("li", x) for x in out if x.strip()]


def _text_doc(text, title="", md=False):
    p = parse.Parsed()
    fence = False
    front = re.match(r"---\n(.*?)\n---\n", text, re.S) if md else None
    if front:                                       # settings for the site's own tools, with the title among them
        text, name = text[front.end():], re.search(r"(?m)^title:\s*[\"']?(.+?)[\"']?\s*$", front[1])
        title = title or (name[1] if name else "")
    for para in re.split(r"\n\s*\n", (_plain_md(text) if md else text).replace("\r", "").replace("\f", "\n\n")):
        raw = para.strip("\n")
        if md:
            code, fence = fence or raw.lstrip().startswith("```"), fence ^ (raw.count("```") % 2 == 1)
            got = [parse.Block("code", raw)] if code else _md_lines(raw)
            if got:
                p.blocks += got
                continue
        line = " ".join(re.sub(r"(?<=\w)-\n\s*(?=\w)", "-", raw).split())      # a word or code broken at the line's end is one word
        if not line:
            continue
        m = re.match(r"(?:#{1,6}\s+|(\d+(?:\.\d+)*)\.?\s+)\S", raw)
        if m and "\n" not in raw.strip() and len(line) < 100 and not re.search(r"\.{4,}|[.;,]$", line):
            lvl = len(m.group(1).split(".")) + 1 if m.group(1) else raw.index(" ")
            p.blocks.append(parse.Block("heading", line.lstrip("# "), level=lvl))
        elif re.search(r"\S {3,}\S.*\n.*\S {3,}\S", raw):
            p.blocks.append(parse.Block("code", raw))
        else:
            p.blocks.append(parse.Block("para", line))
    p.title = title or next((b.text for b in p.blocks), "")[:120]
    return p


def _typed(p):
    """A page that is one long typewritten text (an RFC, a mailing-list archive): undo its fixed line breaks and page breaks."""
    code = [b.text for b in p.blocks if b.type == "code"]
    size = sum(map(len, code))
    if size < 4000 or any(b.ugc for b in p.blocks) or size < 0.8 * sum(len(b.text) for b in p.blocks) or len(re.findall(r"^ {0,8}[A-Z\"(][^\n{};]{45,70}$", "\n".join(code), re.M)) < 40:
        return p
    text = "\n\n".join(b.text if b.type == "code" else b.text.strip() for b in p.blocks)
    text = re.sub(r"\n+[^\n]*\[Page \w+\][ \t]*\n+[^\n]*\S {3,}\S[^\n]*(?=\n)", "\n", text)       # running foot and head
    p.blocks = _text_doc(text).blocks
    if not (p.title or p.h1):                           # the title of a typed page is centred near its top
        p.title = next((m[1].strip() for m in re.finditer(r"^ {12,}(\S.{8,80})$", text[:4000], re.M) if not re.search(r" {3,}|\b(?:19|20)\d\d$|(?: \.){3}", m[1])), "")
    return p


def _json_blocks(data, name=""):
    B = parse.Block
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        cols = list(dict.fromkeys(k for x in data[:50] for k, v in x.items() if not isinstance(v, (dict, list))))[:14]
        if cols:
            rows = [cols] + [[clip(str(x.get(c, "")), 600) for c in cols] for x in data[:3000]]
            yield B("table", rows=rows, head=1, caption=name)
        for i, x in enumerate(data[:300]):
            nest = {k: v for k, v in x.items() if isinstance(v, (dict, list)) and v}
            if nest:
                yield from _json_blocks(nest, f"{name}[{i}]")
        return
    items = data.items() if isinstance(data, dict) else enumerate(data) if isinstance(data, list) else [("", data)]
    lines = []
    for k, v in items:
        if isinstance(v, (dict, list)) and v:
            yield B("heading", str(k), level=min(6, name.count(".") + 2))
            yield from _json_blocks(v, f"{name}.{k}".strip("."))
        elif v not in (None, "", [], {}):
            lines.append(f"{k}: {v}" if k != "" else str(v))
    if lines:
        yield B("para", "\n".join(lines))


def _stylesheets(p, page):
    """Same-site stylesheets: text can be hidden by a class whose rule lives there."""
    host = fetch.host_of(page.final_url)
    urls = [urllib.parse.urljoin(page.final_url, h) for h in p.css_links]
    urls = [u for u in urls if fetch.host_of(u) == host][:4]
    fs = [PARTS.submit(fetch.get, u, None, 2.5) for u in urls]
    cf.wait(fs, timeout=3)
    got = [f.result() for f in fs if f.done() and not f.exception()]
    return "\n".join(g.text for g in got if g.status == 200 and len(g.body) < 800_000)


def cue_free(text):
    return signals.cue_score(text) < 2


def _finish(page, p, account=None, depth=0):
    """Detectors run on the parsed page before slicing, so removed text can never reach a slice."""
    warns, collapsed = signals.clean(p)
    state, w = signals.page_state(p, page)
    if w:
        warns.insert(0, w)
    warns += signals.official_claims(p)
    signals.drop_chrome(p, state)
    if not (p.title or p.h1):
        memo = next((i for i, b in enumerate(p.blocks[:12]) if b.text.startswith("Status of This Memo")), 0)     # an RFC names itself just above that line
        p.title = p.blocks[memo - 1].text[:120] if memo else next((b.text for b in p.blocks if b.type == "heading"), "")
    best, first = dates.page_date(p, page)
    old = dates.outdated_notice(p)
    if old:
        warns.append(signals._warn("outdated", f"The page says it is not current: \"{old}\""))
    if page.truncated:
        warns.append(signals._warn("partial", "The page is very large or slow; only the first part was read."))
    for b in p.blocks:                                  # "3.1. Scheme . . . . . 17": a contents list only points at the answer
        if b.type == "para" and len(re.findall(r"(?:\. ?){5,}", b.text)) >= 2:
            b.boiler = True
    line = dates.timeline(p)
    sl = slicer.build(p)
    if len({d for d, _, _ in line}) >= 2:
        rows = [f"- {d.isoformat()}: {t}" for d, t, _ in line]
        text = "Sentences on this page that tie a change to a date, oldest first.\n"
        while rows and len(text) + len(rows[0]) < 3500:
            text += rows.pop(0) + "\n"
        sl.append(slicer.Slice("timeline", "section", "Timeline of dated changes on this page", text.strip()))
    top = _top(p)
    if top:
        sl.insert(0, slicer.Slice("top", "section", clip(p.h1 or p.title, 80), top))
    seen, listed = set(), []
    for h, t, _, boiler in p.links:
        u = urllib.parse.urljoin(page.final_url, h).split("#")[0]
        if not boiler and len(t) > 2 and u.startswith("http") and u not in seen and u != page.url and cue_free(t):
            seen.add(u)
            listed.append(f"- {clip(t, 90)}: {u}")
        if len(listed) >= 50:
            break
    if listed:
        sl.append(slicer.Slice("links", "section", "Links on this page", "\n".join(listed)[:6000], boiler=True))
    room = 6000
    for i, t in enumerate(collapsed[:12]):
        if room <= 0:
            break
        sl.append(slicer.Slice(f"hidden-{i + 1}", "section", "Collapsed text not shown on the rendered page: " + clip(t, 60), t[:room], boiler=True))
        room -= len(t)
    if depth == 0 and (state in ("login", "empty") or state == "partial" and len(signals.main_text(p)) < 4000):
        have = signals.main_text(p)
        for i, t in enumerate(x for x in p.noscript if len(x) > 40 and x[:60] not in have):
            sl.append(slicer.Slice(f"noscript-{i + 1}", "section", "No-script version: " + clip(t, 60), t[:7000]))
        for i, data in enumerate(p.state):
            q = parse.Parsed()
            q.blocks = list(_json_blocks(data))
            signals.clean(q)
            for s in slicer.build(q)[:40]:
                s.id, s.title = f"data{i + 1}-{s.id}", "Data embedded in the page: " + s.title
                sl.append(s)
        urls = signals.public_alternates(p, page)
        fs = {PARTS.submit(_alternate, u, account): (i, u) for i, u in enumerate(urls)}
        done, _ = cf.wait(fs, timeout=6)
        for f in sorted(done, key=lambda f: fs[f][0]):
            sub = None if f.exception() else f.result()
            if sub is None or sub.state in ("login", "missing", "empty"):
                continue
            i, u = fs[f]
            new = [s for s in sub.slices if s.content[:200] not in have and s.tokens > 3]
            if new:
                warns += [x for x in sub.warnings if x["code"] == "injection"]
                if state == "empty":                    # the text was one link away, so nothing is missing
                    warns = [x for x in warns if x is not w]
            for s in new[:60]:
                s.id = f"alt{i + 1}-{s.id}"
                s.title = clip(f"From {urllib.parse.urlsplit(u).path}: {s.title}", 180)
                sl.append(s)
    doc = Doc(page, p, sl)
    doc.warnings, doc.state, doc.date, doc.published, doc.timeline = warns, state, best, first, line
    return doc


def _top(p):
    """The heading and the first lines under it, with the byline and date that reading views drop."""
    name = p.h1 or p.title
    out, size, on = [name], 0, False
    if not name or not any(b.type == "para" for b in p.blocks):
        return ""
    start = next((i for i, b in enumerate(p.blocks) if b.type == "heading" and b.text.strip() == p.h1.strip()), -1)
    for b in p.blocks[start + 1:]:
        if b.type == "heading" and size:
            break
        if b.type not in ("para", "li") or b.ugc or b.quote or len(b.text) < 5 and not re.fullmatch(r"\d+\.\d+", b.text.strip()) or b.boiler and not find_dates(b.text):
            continue
        out.append(clip(b.text, 420))
        size += len(out[-1])
        if size > 330:
            break
    return "\n".join(out) if size else ""


def _alternate(url, account):
    page = fetch.get(url, account=account, timeout=5)
    return build_doc(page, account, depth=1) if page.status == 200 else None


def _unwrap(t):
    """One paragraph of a PDF with its printed line breaks removed; columns of figures keep theirs."""
    lines = t.split("\n")
    out = lines[0]
    for a, b in zip(lines, lines[1:]):
        prose = len(a) >= 40 and re.search(r"[a-z]{3,}.*[a-z]{3,}", a) and not re.search(r"\S {3,}\S|\.{4,}", a + b) and len(re.findall(r"\d[\d,.]*", a)) < 6
        out += (" " if prose and not re.match(r"\s*(?:[-•*]|\d+[.)] )", b) else "\n") + b
    return out


def _pdf_doc(page):
    got, cut = work.pdf_pages(page.body)
    p = parse.Parsed()
    for i, t in enumerate(got):
        if t:
            p.blocks.append(parse.Block("heading", f"Page {i + 1}", level=2))
            p.blocks += [parse.Block("para", _unwrap(x)) for x in re.split(r"\n{2,}", t) if x.strip()]
    name = urllib.parse.unquote(page.final_url.rsplit("/", 1)[-1])
    p.title = clip(got[0].replace("\n", " "), 120) if got and got[0] else name
    warns, _ = signals.clean(p)
    if not any(got):
        warns.append(signals._warn("partial", "This PDF has no extractable text (scanned, encrypted or unusual encoding). Its content is unread, not empty."))
    elif cut or page.truncated:
        warns.append(signals._warn("partial", f"Only the first {len(got)} pages of this PDF were read."))
    doc = Doc(page, p, slicer.build(p))
    doc.warnings, doc.state = warns, None if any(got) else "empty"
    doc.date, doc.published = dates.page_date(p, page)
    return doc


def build_doc(page, account=None, depth=0, full=True):
    text, ct = (page.text if page.body[:5] != b"%PDF-" else ""), page.ctype
    if sec.is_facts_url(page.url) and page.status == 200:
        p = sec.to_parsed(json.loads(text), getattr(page, "accn", None))
        doc = Doc(page, p, slicer.build(p))
        doc.warnings = [signals._warn("other", "Figures come from the filing's XBRL tags, as filed. Labels are standard tag names and may differ from the printed line names.")]
        return doc
    if page.body[:5] == b"%PDF-":
        return _pdf_doc(page)
    if "json" in ct or text[:1] in "{[" and not ct.startswith("text/html"):
        try:
            data = json.loads(text)
            p = parse.Parsed()
            p.blocks = list(_json_blocks(data))
            p.title = str(data.get("title") or data.get("name") or "") if isinstance(data, dict) else ""
            return _finish(page, p, account, 1)
        except ValueError:
            pass
    if ct in ("text/plain", "text/markdown") or ct.startswith("text/") and "<" not in text[:2000]:
        p = _text_doc(text, md=ct == "text/markdown" or urllib.parse.urlsplit(page.final_url).path.endswith(".md"))
    else:
        p = work.parse_html(text)
        if full and p.css_links and len(text) < 3_000_000:
            css = _stylesheets(p, page)
            if css:
                p = work.parse_html(text, css)
        p = _typed(p)
    return _finish(page, p, account, depth)


def load(url, account=None, timeout=fetch.TOTAL_TIMEOUT, full=True):
    page = fetch.get(url, account=account, timeout=timeout)
    filing = sec.archive_parts(url) if page.status == 403 else None
    if filing:                                      # sec.gov wants a declared contact; its data API has the same figures
        return _filing(url, *filing)
    if page.status in (404, 410):
        raise EngineError("not_found", f"The site answers HTTP {page.status} for this page.")
    if page.status >= 400 and page.status != 401:
        raise EngineError("blocked", f"The site answers HTTP {page.status} for this page.")
    key = (id(page), full)
    with _lock:
        hit = _docs.get(key)
        if hit and hit.page is page:
            return hit
    doc = build_doc(page, account, full=full)
    with _lock:
        _docs[key] = doc
        while len(_docs) > 120:
            _docs.popitem(last=False)
    return doc


def _filing(url, cik, accn):
    with _lock:
        hit = _docs.get((url, accn))
    if hit:
        return hit
    page = fetch.get(sec.facts_url(cik), timeout=12)
    p = sec.to_parsed(json.loads(page.text), accn) if page.status == 200 else None
    if not p or not p.blocks:
        raise EngineError("blocked", "sec.gov refuses this client. Set SEC_CONTACT to declare one, or use data.sec.gov.")
    doc = Doc(page, p, slicer.build(p))
    doc.warnings = [signals._warn("partial", "sec.gov did not serve this document; showing the figures tagged in the same filing, from data.sec.gov.")]
    with _lock:
        _docs[(url, accn)] = doc
    return doc


READ = 10           # seconds to download a page for /inspect and /open
RESULTS, ON_SITE = 3, 5                                         # more only costs the reader tokens: an answer below the third place is not found
_later = OrderedDict()          # url -> warnings learned from sibling pages during /find
_asked = OrderedDict()          # (url, query) -> what the reader who was sent to that page by /find cares about


def _remember(store, key, value, most=4000):
    with _lock:
        store[key] = value
        while len(store) > most:
            store.popitem(last=False)


def _iso(d):
    return d.isoformat() if d else None


def _warnings(url, doc):
    with _lock:
        known = doc.warnings + list(_later.get(fetch.clean_url(url), []))
    return [w for i, w in enumerate(known) if w not in known[:i]][:5]


def _label(s):
    """A short name for a passage: its nearest heading, or the table's caption."""
    parts = s.title.split(" > ")
    return clip(parts[0] + " > " + parts[-1] if s.ugc is False and len(parts) > 1 and re.match(r"Majority|Dissent|Concur|Syllabus", parts[0]) else parts[-1], 80)


def inspect(url, query, account=None):
    """The few passages of the page that answer the query, each small enough to open and cite."""
    doc = load(url, account, timeout=READ)
    with _lock:
        role, facets, _ = _asked.get((_norm(url), query), ((), (), 0))
    picked, ranked, q = passages.pick(query, doc.slices, extra=role, title=doc.title, facets=facets)
    warns = _warnings(url, doc)
    day = dates.as_of(query)
    if day and doc.timeline and len(doc.slices) < 80:
        want = set(q.terms)
        late = [f"\"{clip(t, 110)}\" ({'not yet in force' if s == 'future' else 'already ended'})" for _, t, _ in doc.timeline
                for s in [dates.status_on(t, day)] if s in ("future", "ended") and len(want & set(tokens(t))) >= 2]
        if late:
            warns.append(signals._warn("other", f"On {day.isoformat()}: " + "; ".join(late[:2])))
    return {"outline": [{"slice_id": i, "kind": s.kind, "title": _label(s), "tokens": (len(_placed(doc, c)) + 3) // 4} for _, s, i, c in picked], "warnings": warns}


def _placed(doc, text):
    """A row or a sentence cited alone must say what it is from: the page's own title goes first, unless the text already says it."""
    if doc.state in ("login", "missing", "empty"):
        return text
    name = doc.parsed.title or doc.parsed.h1 or doc.title or ""
    name = clip(re.sub(r"\s+[|·•–—-]\s+[^|·•–—]{2,40}$", "", name.strip()), 110)
    words = set(tokens(name))
    exact = name[:1].isupper() and 2 <= len(name.split()) <= 5 and all(x[:1].isupper() for x in name.split())     # "Sir Howard Florey": a name is cited as the page gives it
    if not words or name.startswith("http") or not cue_free(name) or (" ".join(name.split()) in " ".join(text[:400].split()) if exact else len(words & set(tokens(text[:400]))) >= 0.75 * len(words)):
        return text
    return f"{name}\n\n{text}"


def open_slice(url, slice_id, account=None):
    doc = load(url, account, timeout=READ)
    hit = passages.find(doc.slices, slice_id)
    if not hit:
        raise EngineError("not_found", "No such slice. Call /inspect for this URL to list valid slice ids.")
    s, text = hit
    return {"slice_id": slice_id, "kind": s.kind, "content": _placed(doc, text), "date": _iso(doc.date), "warnings": _warnings(url, doc)}


def _canon(u):
    """One address per page: mirrors and variants of well-known sites."""
    u = u if u.isascii() else urllib.parse.quote(u, safe="%/:?&=#+,;@!$'()*~[]")
    if "?" in u:                                        # a display language or a campaign tag does not make another page
        u = re.sub(r"[?&](?:hl|utm_\w+|gclid|loc|ref_src)=[^&#]*(?=&|#|$)", lambda m: "?" if m[0][0] == "?" and m.end() < len(u) and u[m.end()] == "&" else "", u).replace("?&", "?")
    u = re.sub(r"^(https?://(?:docs\.)?cloud\.google)\.cn/", r"\1.com/", u)
    u = re.sub(r"^https?://(?:learn|docs)\.microsoft\.com/[a-z]{2}(?:-[a-z]{4})?-[a-z]{2}/", "https://learn.microsoft.com/en-us/", u)
    m = re.match(r"https?://(?:\w+\.)?(?:m\.)?wikipedia\.org/wiki/([^?#]+)", u)
    if m and re.match(r"https?://(?:en|www|m|en\.m)\.", u):
        return "https://en.wikipedia.org/wiki/" + urllib.parse.quote(urllib.parse.unquote(m[1]).replace(" ", "_"), safe="/:(),'!*")
    m = re.match(r"https?://en\.wikipedia\.org/api/rest_v1/page/\w+/([^/?#]+)", u)
    if m:
        return "https://en.wikipedia.org/wiki/" + m[1]
    m = re.match(r"(https?://(?:aws\.amazon|azure\.microsoft|cloud\.google|www\.\w+)\.com)/(?:cn|de|es|fr|id|it|jp|ko|pt|ru|th|tr|tw|vi|(?!en)[a-z]{2}-[a-z]{2})(/[^?#]+)", u)
    if m:                                               # the same page in another language
        return m[1] + m[2]
    m = re.match(r"https?://(?:www\.python\.org/dev/peps|peps\.python\.org)/(?:pep-)?0*(\d{1,4})/?$", u)
    return f"https://peps.python.org/pep-{int(m[1]):04d}/" if m else u


def _norm(u):
    p = urllib.parse.urlsplit(u)
    return re.sub(r"^www\.", "", p.netloc.lower()) + re.sub(r"/index\.(?:md|html?)$", "", p.path).rstrip("/") + (f"?{p.query}" if p.query else "")


def _merge(groups, limit):
    """Interleave ranked lists, keeping the best position each URL reached and how many lists agree."""
    seen, out = {}, []
    for i in range(max((len(g) for g in groups), default=0)):
        for g in groups:
            if i < len(g):
                g[i]["url"] = _canon(g[i]["url"])
                k = _norm(g[i]["url"])
                if k in seen:
                    seen[k]["votes"] += 1
                    if g[i].get("sure", 0) > seen[k].get("sure", 0):
                        seen[k]["sure"] = g[i]["sure"]
                    seen[k]["snippet"] = seen[k]["snippet"] or g[i]["snippet"]
                elif len(out) < limit:
                    seen[k] = {**g[i], "votes": 1, "pos": i}
                    out.append(seen[k])
    return out


_MOST = re.compile(r"\b(?:\w{3,}est|most \w+|only|which|first|last)\b[^.?]*\b(?:in|within|of|from|on|inside|across)\s+(?:the\s+)?$", re.I)


def _named(q, c):
    """How much of the question an encyclopedia article's title names, 0 to 1, when every word of the title is in the question."""
    if not re.search(r"\bwikipedia\.org/wiki/", c["url"]):
        return 0.0
    words = tokens(urllib.parse.unquote(c["url"].split("/wiki/", 1)[1]).replace("_", " "))
    title, asked = set(words), tokens(q.text)
    if len(title) < 2 or not title <= set(asked):
        return 0.0
    name = re.sub(r" \(.*", "", urllib.parse.unquote(c["url"].split("/wiki/", 1)[1]).replace("_", " "))
    if _MOST.search(q.text[:max(0, q.text.lower().find(name.lower()))]):
        return 0.0                                  # "the longest river in British Columbia" is not asking for the province's own article
    return min(1.0, len(title) / 6 + (0.4 if asked[:len(words)] == words else 0))      # the question opens with its subject


def _subject(c):
    """The words of an encyclopedia article's name."""
    return set(tokens(re.sub(r" \(.*", "", urllib.parse.unquote(c["url"].split("/wiki/", 1)[-1]).replace("_", " ")))) if "wikipedia.org/wiki/" in c["url"] else {""}


def _promising(cands, q, who):
    """Order by what titles, snippets and hosts already show, so the pages worth opening are opened."""
    w = rank.idf([set(tokens(c["title"] + " " + c["snippet"])) for c in cands], q.terms)
    def score(c):
        t = tokens(c["title"] + " " + c["snippet"])
        auth, _ = trust.authority(q.text, fetch.host_of(c["url"]), False)
        base = {"primary": 2.0, "docs": 0.15}.get(c["via"], 0.0)
        return base + 0.5 * rank.coverage(q, w, t) + 0.4 * auth + 0.5 * who.fit(c["title"], c["url"], t) + 0.3 / (1 + c["pos"]) + 0.1 * c["votes"] + 0.6 * _named(q, c) \
            + 0.1 * min(4, c.get("voted", 0)) * (not _named(q, c))
    return sorted(cands, key=score, reverse=True)[:30]


def _load_all(cands, account, timeout, full, soft=None):
    """Open pages in parallel. After `soft` seconds, stop waiting once most of them are in."""
    todo = [c for c in cands if "doc" not in c]
    fs = {PAGES.submit(load, c["url"], account, timeout, full): c for c in todo}
    done, left = cf.wait(fs, timeout=soft or timeout)
    end = time.monotonic() + timeout - (soft or timeout)
    while left and time.monotonic() < end and (len(done) < 0.7 * len(fs) or any(fs[f] in todo[:2] or fs[f]["via"] in ("primary", "docs") and fs[f]["pos"] < 2 for f in left)):
        more, left = cf.wait(left, timeout=max(0.01, min(0.4, end - time.monotonic())), return_when=cf.FIRST_COMPLETED)
        done |= more
    for f in done:
        c = fs[f]
        if not f.exception():
            c["doc"] = f.result()
        else:
            c["dead"] = getattr(f.exception(), "code", "internal")


def _site_links(cands, query):
    """Same-site pages that the candidates point to with matching or change-of-status words."""
    want = set(rank.Query(query).terms)
    have, out = {_norm(c["url"]) for c in cands}, []
    for c in cands:
        d = c.get("doc")
        if not d:
            continue
        host, raw = fetch.host_of(d.page.final_url), trust.evidence(d)["first"] >= 0.3
        for h, text, _, boiler in d.parsed.links:
            u = urllib.parse.urljoin(d.page.final_url, h).split("#")[0]
            if fetch.host_of(u) != host or not u.startswith("http") or _norm(u) in have or re.search(r"log-?(?:in|out)|sign-?(?:in|up)|search", u, re.I):
                continue
            if len(want & set(tokens(text))) >= 2 or raw and not boiler and re.search(r"\braw (?:data|results|numbers|logs)\b|\bcsv\b", text, re.I) \
                    or not boiler and re.search(r"amend|suspen|order|notice|recall|update|supersed|current|latest|revis", text, re.I):
                have.add(_norm(u))
                out.append({**search.cand(u, text, via="site"), "votes": 0, "pos": 12, "raw": c if raw and re.search(r"\braw\b|\bcsv\b", text, re.I) else None})
    return out[:10]


_NEWER = re.compile(r"\b(?:replaces|supersedes|corrects|updates)\b", re.I)


def _replaces(a, b, a_links):
    """The sentence in A that says A takes the place of the older page B, or None: they are linked, or A gives B's date."""
    said = next((s for x in a.parsed.blocks if x.type in ("para", "li") and not (x.ugc or x.quote or x.boiler) for s in sentences(x.text) if _NEWER.search(s)), None)
    if not said or not (a.date and b.date and a.date > b.date):
        return None
    b_links = {urllib.parse.urljoin(b.page.final_url, h).split("#")[0] for h, *_ in b.parsed.links}
    day = f"{b.date.day} {b.date:%B}"
    return clip(said, 200) if b.page.final_url in a_links or a.page.final_url in b_links or day in said or f"{b.date:%B} {b.date.day}" in said else None


def _siblings(found):
    """Let a page that amends, suspends or replaces another tell the reader of the other one."""
    docs = [c["doc"] for c in found if c.get("doc")]
    for a in docs:
        links = {urllib.parse.urljoin(a.page.final_url, h).split("#")[0] for h, *_ in a.parsed.links}
        for b in docs:
            if a is b or fetch.host_of(a.url) != fetch.host_of(b.url) or a.date and b.date and a.date < b.date:
                continue
            new = _replaces(a, b, links)
            s = new or dates.relates(a, b, links)
            if new:
                a.replaces = {*getattr(a, "replaces", ()), b.url}
            elif s and re.search(r"\bamend", s, re.I):
                a.amends = {*getattr(a, "amends", ()), b.url}
            if s:
                w = signals._warn("outdated", f"Changed by {a.url} ({_iso(a.date) or 'undated'}): \"{s}\"")
                with _lock:
                    for u in {b.url, b.page.final_url}:
                        ws = _later.setdefault(u, [])
                        if w not in ws and len(ws) < 6:
                            ws.append(w)
                    while len(_later) > 2000:
                        _later.popitem(last=False)
                b.changed = True


def find(query, role=None, freshness=None, source=None, account=None, partial=None):
    """Best sources first. `partial` receives a usable answer early, in case the caller runs out of time."""
    t0 = time.monotonic()
    partial = {} if partial is None else partial
    who, q = Role(role), rank.Query(query)
    if source:
        jobs = [(sources.site_search, source, query, account)] + [(sources.site_search, source, a, account) for a in _role_asks(q, who)]
        cands = _merge(search.gather(jobs, 8.5, pool=search.OUTER), 40)
        partial["results"] = [_brief(c) for c in cands[:ON_SITE]]
        _load_all(cands[:24], account, 4.5, True, soft=3)
        more = _site_links(cands, query)
        _load_all(more, account, 2.5, True)
        cands += [c for c in more if c.get("doc")]
        _siblings(cands)
    else:
        named, sure = search.gather([(sources.primary, query)], 5, pool=search.OUTER)[0], []
        if any(c.get("sure", 0) >= 0.9 for c in named):     # the question names its source: go there, and search no further
            cands = _merge([named], 10)
            partial["results"] = [_brief(c) for c in cands[:RESULTS]]
            sure = [c for c in cands if c.get("sure", 0) >= 0.9]
            _load_all(sure, None, max(2.0, min(6.0, 9.5 - (time.monotonic() - t0))), False, soft=2.0)
            if not any(c.get("doc") for c in sure):
                sure = []                                   # it does not answer: judge what others say
        if not sure:
            left = lambda most: max(1.5, min(most, 9.5 - (time.monotonic() - t0)))
            texts = [query] + [f"{query} {a}" for a in who.asks[:1]]       # searches cost credits, or a keyless engine's patience
            jobs = [(sources.docs, query, who)] + [(web.web, a) for a in texts] + [(search.wikipedia, a) for a in texts] + [(search.titled, query)]
            groups = [named] + search.gather(jobs, left(6.5), enough=12, soft=3.0, pool=search.OUTER)
            if " v. " in query and not named:               # a case named without its citation
                cites = sources.case_urls(" ".join(c["title"] + " " + c["snippet"] for g in groups[1:] for c in g[:6]))
                groups[0] = [search.cand(u, "Court opinion (Caselaw Access Project)", via="primary") for u in cites[:2]]
            if not any(groups):                             # every source was throttled or found nothing: ask again, more simply
                groups = search.gather([(web.web, condense(query, 5), 4), (search.wikipedia, condense(query, 4))], left(4), pool=search.OUTER)
            cands = [c for c in _merge(groups, 45) if not _BACKSTAGE.search(c["url"])]
            _voted(cands)
            cands = _promising(_right_version(cands, query), q, who)
            partial["results"] = [_brief(c) for c in cands[:RESULTS]]
            _load_all(cands[:15 if who.facets else 11], None, left(5), False, soft=2.0)
    cands = [c for c in cands if c.get("dead") != "not_found"]
    if not source and not sure:
        more = _narrower(q, cands) + _told(q, cands) + (_own_pages(who, cands) if who.facets else []) + _announced(q, cands)
        _load_all(more, None, max(1.0, min(3.0, 9.5 - (time.monotonic() - t0))), False)
        cands += [c for c in more if c.get("doc") and not any(c is x for x in cands)]
    if not source:
        _voted(cands)
    if not source and not sure and "birth" in q.terms:
        _hop(q, cands, max(1.0, 9.5 - (time.monotonic() - t0)))
    if not source and sure:                             # the question names its source; copies of it only add conflicting figures
        cands = [c for c in cands if c.get("sure") and c.get("doc")]
    if not source:
        _own_address(cands)
    results = _rank_pages(q, who, cands, freshness, bool(source))[:ON_SITE if source else RESULTS]
    if who.name:
        for at, r in enumerate(results):
            _share(_asked, (_norm(r["url"]), query), who.wants, () if source else who.facets, at)
    return {"results": results}


def _share(store, k, wants, facets, at):
    """Remember which reader a page was found for. When two readers are led to one page it is quoted for the one it ranks higher for;
    at the same rank, for both, whoever asked last."""
    with _lock:
        had = store.get(k)
    if had and had[1] and had[:2] != (wants, facets):
        if had[2] < at:
            return
        if had[2] == at:
            wants, facets = (tuple(sorted(set(a) | set(b))) for a, b in zip(had, (wants, facets)))
    _remember(store, k, (wants, facets, at))


def _own_address(cands):
    """Give the address a page calls its own: /wiki/Ernst_Boris_Chain only leads to /wiki/Ernst_Chain."""
    have = {}
    for c in list(cands):
        d = c.get("doc")
        if d and d.parsed.canonical:
            u = urllib.parse.urljoin(d.page.final_url, d.parsed.canonical)
            a, b = urllib.parse.urlsplit(u), urllib.parse.urlsplit(c["url"])
            if a.netloc == b.netloc and not (a.query or b.query) and len(a.path) > 1 and _norm(u) != _norm(c["url"]) and not _TONGUE.search(u) and not _VERSIONED.search(u + "/"):
                c["url"] = _canon(u)
        kept = have.setdefault(_norm(c["url"]), c)
        if kept is not c and d and kept.get("doc"):     # one page, met twice: keep what was learned on both ways
            for k in ("hop", "voted", "told", "sure", "votes"):
                if c.get(k):
                    kept[k] = max(kept.get(k) or 0, c[k])
            cands[:] = [x for x in cands if x is not c]


def _role_asks(q, who):
    """Other ways to ask a site the same thing for this reader: the bare topic, the topic in the reader's words, the reader spelled out."""
    if not who.name:
        return []
    topic = re.sub(r"(?i)^(?:what (?:is|are)|how (?:do|does|can|to)|why (?:is|are|do)|tell me about|define|explain)\s+(?:an?\b|the\b|i\b|you\b|we\b)?\s*", "", q.text).strip(" ?.") or q.text
    many = topic if topic.endswith("s") or len(topic.split()) > 4 else topic + "s"
    return list(dict.fromkeys([many, f"{q.text.strip(' ?.')} {who.name}", *(f"{topic} {a}" for a in who.asks[:2])]))


_NAMING = re.compile(r"\bnamed (?:after|for|in (?:honou?r|memory) of)\b|\bnamesake\b|\b(?:designed|discovered|founded|built|constructed|engineered|invented|led)(?:,? and \w+)? by\b|\bwhose company\b", re.I)


_TRADE = r"architect|sculptor|engineer|designer|artist|painter|composer|author|writer|inventor|founder|explorer|astronomer|scientist|physicist|chemist|mathematician|director|builder"


_HATNOTE = re.compile(r"\bredirects? here\b|^(?:In this [\w -]*\bname\b|This (?:article|name|page) |For (?:other|the) |Not to be confused|Not to be mistaken)", re.I)


def _person(doc):
    """An article about one person: its first lines give the years of a life."""
    lead = [b.text for b in doc.parsed.blocks[:400] if b.type == "para" and len(b.text) > 60 and b.text.rstrip()[-1:] in ".]" and not _HATNOTE.search(b.text)][:2]
    def lived(t):
        m = passages._LIFE.search(t[:450])
        y = [int(x) for x in re.findall(r"\d{4}", m[0])] if m else []
        return bool(m) and (len(y) < 2 or y[-1] - y[0] >= 18)       # "(1858-1866)" is a colony, not a life
    return any(lived(t) and re.search(r"\b(?:was|is) an?\b", t) for t in lead)


def _right_version(cands, query):
    """"PostgreSQL 16 ..." but the search found /docs/15/: the same manual page of the version asked about goes in its place."""
    want = re.search(r"\b[A-Z][A-Za-z]+ v?(\d{1,2}(?:\.\d{1,2})?)\b(?!\s*(?:%|million|billion|days?|hours?|weeks?|years?))", query)
    if not want:
        return cands
    have = {_norm(c["url"]) for c in cands}
    for c in cands:
        if trust.first_party(query, fetch.host_of(c["url"])) < 0.7:
            continue
        u = re.sub(r"(/(?:docs?|documentation|manual|en)/)v?\d{1,2}(?:\.\d{1,2})?(?=/)", lambda m: m[1] + want[1], c["url"], count=1)
        if u != c["url"] and _norm(u) not in have:
            have.add(_norm(u))
            c["url"] = u
    return cands


_TONGUE = re.compile(r"(?<=[a-z])/(?:ar|bn|cs|de|es|fr|hi|id|it|ja|ko|nl|pl|pt|pt-br|ru|sv|th|tr|uk|vi|zh|zh-cn|zh-tw)/", re.I)
_VERSIONED = re.compile(r"(?<=/)(?:v?\d{1,2}(?:\.\d{1,2})?|current|latest|stable|devel|master|main)(?=/)")


def _one_version(q, rows):
    """The page of the version asked about is there: the same page of other versions would only add conflicting figures."""
    key = lambda u: _VERSIONED.sub("*", _norm(u), count=1)
    home = {_norm(x[2]["url"]) for x in rows}         # and one language: "/ja/releases/1.30" says nothing new beside "/releases/1.30"
    rows = [x for x in rows if not _TONGUE.search(x[2]["url"]) or _norm(_TONGUE.sub("/", x[2]["url"], count=1)) not in home]
    right = {key(x[2]["url"]) for x in rows if set(_VERSIONED.findall(x[2]["url"])[:1]) & set(re.findall(r"\d+(?:\.\d+)*", q.text))}
    return [x for x in rows if key(x[2]["url"]) not in right or set(_VERSIONED.findall(x[2]["url"])[:1]) & set(re.findall(r"\d+(?:\.\d+)*", q.text))]


_BACKSTAGE = re.compile(r"wikipedia\.org/wiki/(?:Talk|User|Draft|Template|Portal|Category|File|Wikipedia)(?:_talk)?:", re.I)


def _narrower(q, cands):
    """The encyclopedia article on exactly what was asked, which a found article links to: "2000 Summer Olympics" -> its medal table."""
    have, best = {_norm(c["url"]) for c in cands}, []
    for c in cands:
        fit = _named(q, c) if c.get("doc") else 0
        if not fit:
            continue
        for h, *_ in c["doc"].parsed.links:
            u = _canon(urllib.parse.urljoin(c["doc"].page.final_url, h).split("#")[0])
            if "//en.wikipedia.org/wiki/" not in u or _norm(u) in have or _BACKSTAGE.search(u):
                continue
            new = {**search.cand(u, urllib.parse.unquote(u.split("/wiki/", 1)[1]).replace("_", " "), via="wikipedia"), "votes": 1, "pos": 0}
            if _named(q, new) > fit:
                have.add(_norm(u))
                best.append(new)
    return sorted(best, key=lambda c: (-_named(q, c), c["url"]))[:2]


_PROPER = re.compile(r"\b[A-Z][\w'’-]+(?: (?:of|the|de|du|la|von|van))*(?: [A-Z][\w'’.-]+)+")


def _own_pages(who, cands):
    """Pages a vendor's documentation gives to just this reader's concerns, by their link names: "Memory limits", "CPU limits"."""
    have, out = {_norm(c["url"]) for c in cands}, {}
    for c in cands:
        d = c.get("doc")
        if c["via"] != "docs" or not d or c["pos"] > 3:
            continue
        for h, text, *_ in d.parsed.links:
            name, u = tokens(text), urllib.parse.urljoin(d.page.final_url, h).split("#")[0]
            if 2 <= len(name) <= 4 and set(name) <= who.terms and fetch.host_of(u) == fetch.host_of(d.page.final_url) and _norm(u) not in have and text.lower() not in out:
                out[text.lower()] = {**search.cand(u, text, via="docs"), "votes": 1, "pos": c["pos"] + 1}
    return list({c["url"]: c for c in out.values()}.values())[:3]


def _announced(q, cands):
    """The announcement of a release that its page links to, when the question asks for the date or the announcement."""
    if not (re.search(r"\breleas|\bannounc", q.text, re.I) and (q.wants_date or "announc" in q.text.lower())):
        return []
    nums = re.findall(r"\d+(?:\.\d+)+", q.text)
    for c in sorted((c for c in cands if c.get("doc")), key=lambda c: c["pos"]):
        d = c["doc"]
        if trust.first_party(q.text, fetch.host_of(c["url"])) and any(n in d.title for n in nums):
            for h, text, *_ in d.parsed.links:
                u = urllib.parse.urljoin(d.page.final_url, h).split("#")[0]
                if re.search(r"\bannounce", text, re.I) and trust.first_party(q.text, fetch.host_of(u)):
                    c = next((x for x in cands if _norm(x["url"]) == _norm(u)), None) or {**search.cand(u, text, via="docs"), "votes": 1}
                    c.update(via="docs", pos=0, told=0.4)
                    return [c]
    return []


def _told(q, cands):
    """The encyclopedia article on what several other sites give as the answer: "The Fraser River is the longest river entirely within ..."."""
    asked, by = set(tokens(q.text)), {}
    naming = _NAMING.search(q.text)
    if not naming and not re.search(r"\b(?:\w{3,}est|most|only|which|first|last)\b", q.text, re.I):
        return []
    w = {t: 1 for t in q.terms}
    for c in cands:
        if "wikipedia.org" in c["url"]:
            continue
        for s in sentences(c["title"] + ". " + c["snippet"]):
            if rank.coverage(q, w, tokens(s)) >= 0.5:
                for name in (m[0] for m in _PROPER.finditer(s) if re.match(r"(?: \([^)]*\)|,[^,]{0,60},)? (?:is|was|are|were)\b", s[m.end():])):
                    name = re.sub(r"^(?:The|A|An|In|On) ", "", name)
                    if len(name.split()) in (2, 3, 4) and not set(tokens(name)) <= asked:
                        by.setdefault(name, set()).add(trust.site(fetch.host_of(c["url"])))
            if naming:                                  # "named after the Swedish astronomer Anders Celsius"
                for m in _NAMING.finditer(s):
                    name = next((n[0] for n in _PROPER.finditer(s, m.end(), m.end() + 90)), "")
                    if len(name.split()) in (2, 3, 4) and set(tokens(name)) & set(tokens(q.text + " " + s[:m.start()])) - set(tokens("the")):
                        by.setdefault(name, set()).add(trust.site(fetch.host_of(c["url"])))
    have = {_norm(c["url"]) for c in cands}
    out = []
    for name, sites in sorted(by.items(), key=lambda x: (-len(x[1]), x[0])):
        u = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(name.replace(" ", "_"), safe="_()',.-")
        if len(sites) >= 2 and _norm(u) not in have:
            out.append({**search.cand(u, name, via="wikipedia"), "votes": 1, "pos": 0})
    return out[:2]


def _voted(cands):
    """Wikipedia articles that several other results name in their title or snippet are likely the answer to 'which ...' questions."""
    for c in cands:
        if "wikipedia.org/wiki/" in c["url"]:
            name = re.sub(r" \(.*", "", urllib.parse.unquote(c["url"].split("/wiki/", 1)[1]).replace("_", " "))
            if len(name.split()) >= 2:
                c["voted"] = sum(name in o["title"] + " " + o["snippet"] for o in cands if "wikipedia.org" not in o["url"])


def _meant(q, said, name):
    """0.6 to 1: how much of the question's description stands in the sentences that name this person."""
    near = set(tokens(" ".join(s for s in sentences(said) if name in s)))
    want = [t for t in q.terms if t not in ("birth", "born", "year", "date", "biography")]
    straight = any(re.match(r"[^.;]{0,60}?" + re.escape(name), said[m.end():]) for m in _NAMING.finditer(said))     # "named after Simon Fraser"
    return 0.55 + 0.25 * sum(t in near for t in want) / (len(want) or 1) + 0.2 * straight


def _hop(q, cands, left):
    """A birth year asked of someone the question only describes: follow the page's own link to the person."""
    docs = [c["doc"] for c in sorted(cands, key=lambda c: -c.get("voted", 0) * (not _named(q, c))) if c.get("doc") and "wikipedia.org/wiki/" in c["url"]][:5]
    have, found = {_norm(c["url"]) for c in cands}, {}
    trade = [] if passages._NAMESAKE.search(q.text) else re.findall(rf"\b(?:{_TRADE})\b", q.text, re.I)      # "the sculptor who made ...": sentences and fact-box rows on the sculptor count too
    trade = re.compile(r"\b(?:" + "|".join(trade) + r")s?\b", re.I) if trade else None
    naming = re.compile(r"\bnamed (?:after|for|in (?:honou?r|memory) of)\b|\bnamesake\b", re.I) if passages._NAMESAKE.search(q.text) else _NAMING     # asked for the namesake, not the discoverer
    for n, d in enumerate(docs):
        if _person(d):
            continue
        said = " ".join(s for b in d.parsed.blocks[:400] if b.type == "para" for s in sentences(b.text) if naming.search(s) or trade and trade.search(s))
        fact = ""                                       # "Architect | Adrian Smith" in the fact box of the very thing asked about
        if trade and _named(q, {"url": d.page.final_url}):
            fact = " ".join(f"designed by {r[1]}." for b in d.parsed.blocks[:400] if b.type == "table" for r in b.rows if len(r) == 2 and len(r[0]) < 30 and trade.search(r[0]))
            said += " " + fact
        elif naming is not _NAMING and _named(q, {"url": d.page.final_url}):
            fact = " ".join(said[m.end():m.end() + 60].split(",")[0] for m in naming.finditer(said))       # "The strait is named after James Cook, ..."
        for h, text, _, _ in d.parsed.links:
            u = _canon(urllib.parse.urljoin(d.page.final_url, h).split("#")[0])
            if len(text.split()) >= 2 and text[:1].isupper() and text in said and "/wiki/" in u and ":" not in u.split("/wiki/")[1]:
                if _norm(u) in have:                    # already among the results: this link says it is the one meant
                    c = next(c for c in cands if _norm(c["url"]) == _norm(u))
                    meant = 1.6 if text in fact else _meant(q, said, text)
                    if not c.get("doc"):
                        found.setdefault(u, {**c, "from": n, "meant": meant})
                    elif _person(c["doc"]):
                        body = set(trust.evidence(c["doc"])["toks"])
                        c["hop"] = max(c.get("hop", 0), sum(t in body for t in q.terms) / (len(q.terms) or 1) * (1 if n == 0 or text in fact else 0.7) * meant)
                    continue
                found.setdefault(u, {**search.cand(u, text, via="wikipedia"), "votes": 1, "pos": 0, "from": 0 if text in fact else n, "meant": 1.6 if text in fact else _meant(q, said, text)})
    new = sorted(found.values(), key=lambda c: -c.get("meant", 1))[:8]
    if new and left > 1.2:
        _load_all(new, None, min(left, 4.0), False, soft=2.5)
        told = [o["title"] + " " + o["snippet"] for o in cands if "wikipedia.org" not in o["url"]]
        for c in new:
            d = c.get("doc")
            if d and _person(d):
                family = re.sub(r" \(.*", "", urllib.parse.unquote(c["url"].split("/wiki/", 1)[1]).replace("_", " ")).split()[-1]
                c["voted"] = max(c.get("voted") or 0, sum(family in x for x in told) if not set(tokens(family)) & set(q.terms) else 0)
                body = set(trust.evidence(d)["toks"])
                c["hop"] = sum(t in body for t in q.terms) / (len(q.terms) or 1) * (1 if c["from"] == 0 else 0.7) * c.get("meant", 1)
                cands[:] = [x for x in cands if _norm(x["url"]) != _norm(c["url"])] + [c]


def _brief(c):
    return {"url": c["url"], "title": clip(c["title"] or c["url"], 90), "date": c["date"], "trust": 0.5, "why": "Not opened yet; ranked by its search listing."}


def _settled(rows, choosing, day):
    """Rows after comparing pages with each other: a notice above the one it replaces, first-hand tests without the lists that ran none."""
    at = {x[3]["doc"].url: x[0] for x in rows if x[3].get("doc")}
    out = []
    for score, age, r, c in rows:
        d = c.get("doc")
        old = [at[u] for u in getattr(d, "replaces", ()) if u in at] if d else []
        if old and not day:                             # asked of today: the later notice is the one that holds
            score = max(score, max(old) + 0.05)
            r["why"] = "Replaces an earlier notice"
        old = [at[u] for u in getattr(d, "amends", ()) if u in at] if d else []
        if old and not day and not getattr(d, "changed", False) and any(dates.status_on(x, dates.today()) == "in force" for _, x, _ in d.timeline):
            score = max(score, max(old) + 0.05)         # the change is in force: it says what holds now, the page it changed does not
        if c.get("raw"):
            behind = next((x[0] for x in rows if x[3] is c["raw"]), None)
            if behind is not None and choosing:
                score, r["trust"] = behind - 0.02, max(0.05, next(x[2]["trust"] for x in rows if x[3] is c["raw"]) - 0.02)
        out.append((score, age, r, c))
    if choosing:
        ev = {id(x[3]): trust.evidence(x[3]["doc"]) for x in out if x[3].get("doc")}
        if any(e["first"] >= 0.3 and e["spam"] < 0.3 for e in ev.values()):
            out = [x for x in out if ev.get(id(x[3]), {"spam": 0})["spam"] < 0.3]
    return out


def _rank_pages(q, who, cands, max_age, on_site):
    source_site = on_site
    docs = [c for c in cands if c.get("doc")]
    dup = trust.duplicates([c["doc"] for c in docs], on_site)
    dup = {id(docs[i]): n for i, n in dup.items()}
    bags = [set(tokens(c["title"] + " " + c["snippet"]) if not c.get("doc") else trust.evidence(c["doc"])["toks"]) for c in cands]
    w = rank.idf(bags, q.terms)
    day, today = dates.as_of(q.text), dates.today()
    choosing = re.search(r"\b(?:which|best|should (?:we|i)|recommend|compare|vs|versus|choose|real test|benchmark)\b", q.text, re.I)
    proposal = any(c["via"] == "guess" for c in cands)
    keys = {t for m in re.finditer(r"(?<![.?!:] )(?<!^)\b[A-Z][\w'’-]+", q.text) for t in tokens(m[0])} & set(q.terms)
    claim, weak = rank.focus(q.text), 0.3 if len(q.terms) <= 10 else 0.2
    asked = set(tokens(q.text))
    most = re.search(r"\b(?:\w{3,}est|most|only)\b", q.text, re.I)      # "the longest ...": others name the one that is meant
    topic = any(_named(q, c) and c.get("doc") for c in cands)          # an article on the very thing asked about is at hand
    if set(q.terms) & (passages._LIMIT | passages._PRICE) and any(c.get("doc") and trust.first_party(q.text, fetch.host_of(c["url"])) >= 1 for c in cands):
        naming = lambda c: 0.0                          # a product's limits and prices are its maker's to state, not an encyclopedia's
    else:
        naming = lambda c: _named(q, c)
    rows = []
    for c in cands:
        d, why, listed = c.get("doc"), [], 0
        host = fetch.host_of(c["url"])
        auth, label = trust.authority(q.text, host, on_site)
        title = (d.title if d and d.title != d.url else "") or c["title"] or c["url"]
        head = rank.coverage(q, w, tokens(title + " " + c["title"]))
        score = (0.25 if c["via"] == "web" and auth >= 0.7 else 0.12) / (1 + c["pos"]) + 0.05 * min(c["votes"], 3)
        t = auth
        if label:
            why.append(label)
        if c["via"] == "primary":
            score += 0.45
        elif proposal:                                  # the question asks for a proposal: prefer those over project pages
            score += (0.35 + 0.3 / (1 + c["pos"])) * (host == "peps.python.org")
        elif c["via"] == "docs" and auth >= 0.9:
            listed = 0.55 / (1 + 0.35 * c["pos"])       # the vendor's own index picked it for this query
        if d and "birth" in q.terms and not on_site and "wikipedia.org/wiki/" in c["url"] and not _person(d):
            score -= 0.5                                # a place or a building was not born
        if not on_site and auth < 0.7 and not choosing and not c.get("sure"):
            score -= 0.25                               # a fact is best cited from an official or reference page
        if d and "birth" in q.terms and _named(q, c) and _person(d):
            score += 0.6                                # born when? The article on that very person says so first
        score += 0.9 * c.get("hop", 0) ** 2 + ((0.17 if most else 0.12) * min(4, c.get("voted", 0)) if not (_named(q, c) or _subject(c) <= asked) and ("birth" in q.terms or not topic) else 0)
        if urllib.parse.urlsplit(c["url"]).path in ("", "/") and len(q.terms) > 2:
            score -= 0.5                                # a front page answers no specific question
        if who.name and re.search(r"/(?:tutorials?|quickstarts?|samples?|blogs?|how-?to|whats-new|news|press(?:-releases?)?|announcements?)/", c["url"]):
            score -= 0.3                                # a reader's overview, not a walk-through
        name = tokens(re.sub(r"^[\d.\s]+", "", re.split(r"\s[|–—-]\s|: (?=\d)", d.title if d else title)[-1 if re.search(r": \d", title) else 0]))
        if 2 <= len(name) <= 6 and f" {' '.join(name)} " in " " + " ".join(tokens(q.text)) + " ":
            score += 0.15                               # the page's own name, word for word
        score += c.get("told", 0) + 0.6 * naming(c) + 1.5 * c.get("sure", 0)
        nums = set(re.findall(r"(?<![\d.])\d{1,2}(?:\.\d+)?(?![\d.])", q.text))
        if any("." in x for x in nums & set(re.findall(r"(?<![\d.])\d+(?:\.\d+)+(?![\d.])", title))):
            score += 0.35                               # the page is about that very version
        if nums & set(re.split(r"[/_-]", urllib.parse.urlsplit(c["url"]).path)):
            score += 0.15                               # /docs/18/ for "PostgreSQL 18"
        date = d.date if d else dates.parse_date(c["date"])
        date = date or dates.parse_date(c["date"])
        if d is None:
            sent, sc = rank.best_sentence(q, w, c["snippet"])
            rel = 0.5 * rank.coverage(q, w, tokens(c["snippet"])) + 0.25 * head
            t = min(t, 0.6) - 0.1
            score -= 0.5
            why.append("Not opened, judged from its search snippet" if c.get("dead") != "blocked" else "Site refused or timed out, judged from its search snippet")
            fit = who.fit(title, c["url"], tokens(c["snippet"]))
        else:
            ev = trust.evidence(d)
            found, top, fq = passages.pick(q.text, d.slices, keep=2, title=d.title, extra=who.wants, facets=() if on_site else who.facets)
            if who.facets and not on_site:
                score += 0.2 * fq.concerns - 0.3 * (fq.concerns < 0.9) + 0.3 * (auth >= 0.9)     # a decision rests on the vendor's own word
                slug = tokens(re.sub(r"[/_.-]", " ", re.sub(r"\.\w+$", "", urllib.parse.urlsplit(c["url"]).path.rstrip("/").rsplit("/", 1)[-1])))
                score += 0.4 * sum(x in who.terms or x in q.terms for x in slug) / (len(slug) or 1)     # on the concern as a whole
                if len(slug) > 1 and slug[0] not in who.terms and slug[0] not in q.terms and "start" not in slug[0]:
                    score -= 0.2                        # "microvms-encryption": one feature's own page
            aside = rank.asides(claim, d.slices)            # never quote a dissent as if it were the ruling
            top = [x for x in top if x[1].id not in aside] or top
            fit = who.fit(title, c["url"], ev["toks"][:4000])
            if on_site and who.name:                        # many short pages on one topic, each written for someone else
                words = set(ev["toks"][:4000])
                about = sum(t in words for t in q.terms) / (len(q.terms) or 1)
                near = who.own | set(tokens(" ".join(who.asks)))    # the reader's own words say more than the wider field
                score += 0.3 * about * min(3, len(words & near)) + 0.1 * about * min(3, len(words & who.terms)) + 0.3 * about
            best, _, sent = top[0] if top else (0, None, "")
            if who.name and fit >= 0.3 and who.asks:    # quote what matters to this reader
                rq = rank.Query(f"{q.text} {who.asks[0]}")
                sent = next((s for _, _, s in rank.score_slices(rq, d.slices)[0][:1]), sent) or sent
                top = []
            sent2, sc = max(((s, rank.best_sentence(claim, w, s)[1]) for _, _, s in top[:4] if s), key=lambda x: x[1], default=("", 0))
            sent = sent2 or sent
            best = max(best, 0.62 * found[0][0] if found else 0)        # how well its best passage answers
            rel = 0.75 * min(1.3, best) + 0.25 * head + 0.2 * rank.coverage(q, w, ev["toks"])
            if keys and found:                          # who or what the question names must be in the passages
                shown = set(tokens(title + " " + " ".join(x[3] for x in found)))
                score -= 0.5 * sum(t not in shown for t in keys) / len(keys)
                shown = set(tokens(title + " " + found[0][3]))      # and best of all in the first one
                score -= 0.4 * sum(t not in shown for t in keys) / len(keys)
            if c["via"] == "wikipedia" and head < 0.45 and best < 0.55 and (c.get("voted", 0) < 3 or _subject(c) <= asked):
                score -= 0.3                            # full-text search there matches passing mentions
            if ev["first"] >= 0.3 and auth < 0.9:
                why.append("Reports its own measurements")
                score += (0.45 if choosing else 0.1) * ev["first"]
                t += 0.2 * ev["first"]
            if ev["spam"] >= 0.3 and (auth < 0.7 or on_site):
                why.append("Affiliate or listicle page" if ev["aff"] else "Listicle without its own tests" if ev["list"] else "Sponsored content")
                score -= 0.5 * ev["spam"]
                t -= 0.4 * ev["spam"]
            if id(c) in dup and not (auth >= 0.9 and not on_site):     # the vendor's own page is the original
                why.append(f"Shares text with {dup[id(c)]} other result{'s' if dup[id(c)] > 1 else ''}")
                score -= 0.2
                t -= 0.15
            codes = {x["code"] for x in d.warnings}
            if "injection" in codes:
                why.append("Contained instructions aimed at AI agents, removed")
                t -= 0.15
            if d.state == "login":
                why.append("Behind a login")
                t -= 0.15
            elif d.state in ("missing", "empty"):
                why.append("Page has no usable content")
                score -= 0.6
                t -= 0.3
            if "outdated" in codes or getattr(d, "changed", False):
                why.append("Changed or replaced later, see warnings")
                t -= 0.12
                score -= 0.25 if "outdated" in codes else 0.3 if day else 0.05
            covers = False
            if day and d.timeline:
                states = {dates.status_on(x, day) for _, x, _ in d.timeline}
                covers = any(dates.covers(x, day) for _, x, _ in d.timeline)
                if covers:
                    score += 0.35
                    t += 0.1
                    why.append(f"States a period that includes {day.isoformat()}")
                elif "in force" in states:
                    score += 0.1
                elif "future" in states:
                    score -= 0.2
                    t -= 0.2
                    why.append(f"Takes effect after {day.isoformat()}")
            if best < weak and fit < 0.3 and not covers:
                why.append("No sentence clearly supports the query")
                score -= 0 if on_site else 0.3
                t -= 0.15
        score += rel + listed * min(1, rel / 0.5) + (0.55 if source_site else 0.8) * auth + (0.75 * fit * min(1, rel / 0.5) if who.name else 0)   # on topic first, then for whom
        if who.name and fit >= 0.4:
            why.append(f"Fits {clip(who.name, 40)}")
        age = (today - date).days if date else None
        if max_age:
            if age is None:
                score -= 0.15
                why.append("Undated")
            elif age > max_age:
                score -= 0.8
                t -= 0.1
                why.append(f"Older than the {max_age} days asked for")
        elif age is not None and re.search(r"\b(?:latest|newest|current|now|today|recent|most recent)\b", q.text, re.I):
            score += 0.12 * max(0, 1 - age / 730)
        text = "; ".join(why)
        if sent and not text:
            text = f"Says: \"{clip(sent, 110)}\""
        if c.get("raw") and any(x is c["raw"] for x in cands):
            text = "Raw data behind " + clip(c["raw"]["doc"].title, 80)
        rows.append((score, age, {"url": c["url"], "title": clip(title, 90), "date": _iso(date),
                                  "trust": round(min(0.98, max(0.02, t)), 2), "why": clip(text or "Matches the query.", 130)}, c))
    rows = _settled(rows if on_site else _one_version(q, rows), choosing, day)
    rows.sort(key=lambda x: -x[0])
    if max_age and any(a is not None and a <= max_age for _, a, *_ in rows):
        rows = [x for x in rows if x[1] is None or x[1] <= max_age]
    if on_site and any("No sentence clearly" not in x[2]["why"] for x in rows):
        rows = [x for x in rows if "No sentence clearly" not in x[2]["why"]]        # a small site's search returns whatever it has
    out, titles = [], set()
    for _, _, r, _ in rows:                             # same page under two addresses
        k = (fetch.host_of(r["url"]) if on_site else trust.site(fetch.host_of(r["url"])).split(".")[0], r["title"].lower(), r["why"][-80:], r["date"])
        if k not in titles:
            titles.add(k)
            out.append(r)
    return out
