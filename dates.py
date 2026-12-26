"""Page dates, supersession notices and a timeline of dated changes."""
import datetime as dt
import re

import fetch
from textutil import clip, find_dates, parse_date, sentences

CHANGE = re.compile(
    r"\b(?:amend(?:s|ed|ing|ment)?|suspend(?:s|ed|ing)?|suspension|repeal(?:s|ed)?|revok(?:es|ed)|supersed(?:es|ed)|replac(?:es|ed|ing)|"
    r"deprecated|obsolete[sd]?|withdrawn|reinstat(?:es|ed)|effective|in force|into force|takes? effect|took effect|applies|apply|"
    r"until|expires?|expired|lifted|stay(?:s|ed)? of|no longer|with effect from|from|sunset|retired|end[- ]of[- ]life|postponed|deferred)\b", re.I)
_LINK = re.compile(r"\b(?:amend(?:s|ed|ing|ment)?|suspend(?:s|ed|ing)?|suspension|repeal(?:s|ed)?|revok(?:es|ed)|supersed(?:es|ed)|"
                   r"replac(?:es|ed|ing)|updates|corrects|withdraws|extends|postpones)\b", re.I)
_SELF_OLD = re.compile(
    r"\b(?:this|the) (?:[\w-]+ ){0,3}(?:page|document|version|article|policy|guide|post|release|documentation|notice|section|api|standard|specification|schedule|rule|order)s?\b[^.]{0,40}"
    r"\b(?:outdated|out of date|deprecated|superseded|replaced|archived|no longer (?:maintained|current|supported|in force|applies|updated|valid)|obsolete|withdrawn|unsupported)\b"
    r"|^\W*(?:\w+:? )?(?:superseded|replaced|obsoleted)[ -]by\b|\b(?:it|this(?: [\w-]+){0,3}) (?:has been|was|is) (?:superseded|replaced|deprecated|withdrawn|repealed)\b"
    r"|\bthis (?:page |documentation )?is (?:for )?an? (?:old|older|archived|unsupported|previous) (?:version|release|copy)\b"
    r"|\b(?:newer|more recent|current|latest) version (?:of this (?:page|document|article|policy) )?is (?:available|here|at)\b", re.I)


def today():
    return dt.date.today()


def _ld(data, key, depth=0):
    if depth > 6:
        return
    if isinstance(data, dict):
        if key in data:
            yield data[key]
        for v in data.values():
            yield from _ld(v, key, depth + 1)
    elif isinstance(data, list):
        for v in data:
            yield from _ld(v, key, depth + 1)


def page_date(p, page):
    """(best date or None, first published or None). Weak evidence such as a fresh Last-Modified is ignored."""
    limit = today() + dt.timedelta(days=1)
    ok = lambda d: d if d and dt.date(1700, 1, 1) < d <= limit else None
    pub, mod = [], []
    for d in p.jsonld:
        mod += [ok(parse_date(x)) for x in _ld(d, "dateModified")][:1]
        pub += [ok(parse_date(x)) for x in _ld(d, "datePublished")][:1]
    for k, v in p.meta.items():
        if re.search(r"modif|updated|revised", k):
            mod.append(ok(parse_date(v)))
        elif re.search(r"publish|(?:^|[.:_-])date|created|issued", k):
            pub.append(ok(parse_date(v)))
    for v, blob, ugc in p.times[:12]:
        if not ugc:
            (mod if re.search(r"updat|modif", blob, re.I) else pub).append(ok(parse_date(v)))
    text = [b.text for b in p.blocks if b.type != "table" and not b.ugc]
    for t in text[:40] + text[-12:]:
        for m in re.finditer(r"\b(?:last )?(updated|modified|reviewed|revised|amended|published|posted|issued|dated|decided|filed|released|date)\b(?: on| by [\w .&]{2,40}?)?\s*[:,\-–]?\s*", t[:1500], re.I):
            f = find_dates(t[m.end():m.end() + 24])
            if f and f[0][1] <= 1:
                (mod if re.match(r"updat|modif|review|revis|amend", m.group(1), re.I) else pub).append(ok(f[0][0]))
    m = re.search(r"/(20\d\d)[/-](\d\d)[/-](\d\d)(?:[/_-]|$)", page.final_url)
    if m:
        pub.append(ok(parse_date("-".join(m.groups()))))
    pub, mod = [d for d in pub if d], [d for d in mod if d]
    best = max(mod) if mod else (pub[0] if pub else None)
    if best and pub and best < pub[0]:
        best = pub[0]
    if not best and page.headers.get("last-modified") and "case.law" not in page.final_url:
        try:
            d = dt.datetime.strptime(page.headers["last-modified"][:25].strip(), "%a, %d %b %Y %H:%M:%S").date()
            best = d if (today() - d).days > 2 else None
        except ValueError:
            pass
    return best, (pub[0] if pub else None)


def outdated_notice(p):
    """A sentence near the top of the page saying the page itself is old."""
    seen = 0
    for b in p.blocks:
        if b.type == "table" or b.ugc or b.quote:
            continue
        for s in sentences(b.text[:1200]):
            if len(s) < 400 and _SELF_OLD.search(s):
                return s
        seen += len(b.text)
        if seen > 1500:
            return None
    return None


def timeline(p):
    """[(date, sentence)] for sentences that tie a change of status to a date, oldest first."""
    out, seen = [], set()
    for b in p.blocks:
        if b.ugc or b.boiler or b.type == "code":
            continue
        for t in ([" | ".join(c for c in r if c) for r in b.rows] if b.type == "table" else sentences(b.text)):
            if len(t) > 600 or t in seen or not CHANGE.search(t):
                continue
            ds = find_dates(t)
            if ds:
                seen.add(t)
                out.append((ds[0][0], t, [d for d, _, _ in ds]))
        if len(out) > 400:
            break
    out.sort(key=lambda x: x[0])
    return out


_START = re.compile(r"\b(?:from|effective(?: from| on)?|with effect from|in force (?:from|on)|into force on|takes? effect(?: on| from)?|on (?:and|or) after|after|starting|beginning(?: on)?|commencing(?: on)?)\s*(?:midnight on\s*)?$", re.I)
_END = re.compile(r"\b(?:until|till|to|through|before|expires?(?: on)?|ends?(?: on)?|up to(?: and including)?|and)\s*$", re.I)


def interval(sentence):
    """(start, end) that a sentence says it applies for; either side may be None."""
    start = end = None
    for d, a, _ in find_dates(sentence):
        lead = sentence[:a]
        if _START.search(lead) and not start:
            start = d
        elif _END.search(lead) and not end:
            end = d
    return start, end


def status_on(sentence, day):
    """'future', 'ended', 'in force' or '' for a sentence on a given day."""
    a, b = interval(sentence)
    if a and a > day:
        return "future"
    if b and b < day:
        return "ended"
    return "in force" if a else ""


def covers(sentence, day):
    """True when the sentence names both ends of a period that contains the day."""
    a, b = interval(sentence)
    return bool(a and b and a <= day <= b)


def as_of(query):
    ds = find_dates(query or "")
    return ds[-1][0] if ds else None


def relates(a_doc, b_doc, link_urls):
    """Sentence in A that says it changes B, or None. A must link to B or name it."""
    from textutil import query_terms, tokens
    name = set(query_terms(re.split(r" [|–—-] ", b_doc.title)[0]))
    hit = b_doc.page.url in link_urls or b_doc.page.final_url in link_urls
    for b in a_doc.parsed.blocks:
        if b.type in ("table", "code") or b.ugc or b.boiler:
            continue
        for s in sentences(b.text):
            if _LINK.search(s) and not re.search(r"\b(?:was|were|been|is|are|as)\s+(?:amended|suspended|superseded|replaced|repealed) by\b", s, re.I):
                got = len(name & set(tokens(s))) / (len(name) or 1)
                if len(name) >= 2 and got >= 0.7 or hit and got >= 0.3:
                    return clip(s, 200)
    return None
