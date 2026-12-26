"""Relevance scoring for slices and pages."""
import math
import re

import signals
from textutil import query_terms, sentences, tokens, wanted_part


_FILING = re.compile(r"for fiscal year (\d{4}) \(FY")


class Query:
    def __init__(self, text, extra=()):
        self.text = text or ""
        wanted = wanted_part(self.text)          # "..., not a release note" names what to avoid
        self.terms = (query_terms(wanted) or query_terms(self.text))[:40]
        shape = [t for t in self.terms if t not in ("row", "column", "entry", "entri")]     # how the answer is laid out, not what it is
        self.terms = shape if len(shape) >= 3 else self.terms
        self.extra = [t for t in extra if t not in self.terms]
        for pat, short in ((r"goals? for\b", "gf"), (r"goals? (?:against|conceded)", "ga"), (r"goal difference", "gd"), (r"(?:table|standings|group|league)\b.*\bpoints", "pts")):      # how tables head such columns
            if re.search(r"\b" + pat, self.text, re.I):
                self.terms.append(short)
        seq = [t for t in tokens(self.text)]
        self.pairs = {(a, b) for a, b in zip(seq, seq[1:]) if a in self.terms and b in self.terms}
        y = re.search(r"\b(?:FY|fiscal(?: year)?)\s?(20\d\d)\b", self.text, re.I) or re.search(r"\b(20\d\d)\b", self.text)
        self.year = y.group(1) if y else None
        self.dull = set()                               # words of the page's own title
        self.concerns = 0                               # how many of a profession's usual questions a page answers
        self.wants_date = bool(re.search(r"\b(?:when|years?|dates?|birth\w*|born|founded|opened|launch\w*|dedicat\w+|released?|history)\b", self.text, re.I))
        self.flow = bool(re.search(r"\b(?:revenue|sales|net income|earnings|expenses?|cash flows?|operating income|per share)\b", self.text, re.I))
        self.wants_number = bool(re.search(
            r"\b(how (many|much)|total|amount|number|price|cost|rate|limit|maximum|minimum|count|percent|millions?|"
            r"population|goals?|medals?|size|inventor(y|ies)|assets)\b", self.text, re.I))


def focus(query):
    """When a question quotes a claim, sentences are judged against the claim, not the question around it."""
    m = max(re.findall(r"[\"“]([^\"”]{25,})[\"”]", query or ""), key=len, default="")
    return Query(m) if len(m.split()) >= 5 else Query(query)


def idf(texts_tokens, terms):
    n = len(texts_tokens) or 1
    return {t: math.log(1 + n / (1 + sum(t in s for s in texts_tokens))) + 0.1 for t in terms}


def coverage(q, w, toks):
    """Weighted share of query terms present, plus a bonus for adjacent query words kept together."""
    if not q.terms:
        return 0.0
    s = set(toks)
    tot = sum(w.get(t, 1) for t in q.terms) or 1
    c = sum(w.get(t, 1) for t in q.terms if t in s) / tot
    if q.pairs and c:
        c += 0.25 * len(q.pairs & set(zip(toks, toks[1:]))) / len(q.pairs)
    return c


def best_sentence(q, w, text, limit=400):
    best, score = "", 0.0
    for s in sentences(text)[:limit]:
        t = tokens(s)
        if len(t) < 3:
            continue
        c = coverage(q, w, t) * (1 if len(t) < 60 else 0.8) * (0.9 if len(t) < 6 else 1)
        if c > score:
            best, score = s, c
    return best, score


_RULING = re.compile(r"\b(?:majority opinion|opinion of the court|per curiam|judgment of the court)\b", re.I)
_ASIDE = re.compile(r"\b(?:dissent\w*|concurr\w+|headnotes?|syllabus|arguments? of counsel)\b", re.I)
_HOLDS = re.compile(r"\bwe (?:therefore |now |also )?(?:hold|conclude|reverse|affirm)\b|\bour holding\b", re.I)


def asides(q, slices):
    """Parts of a court opinion that are not the ruling. They often repeat a claim word for word that the court rejected."""
    if _ASIDE.search(q.text) or not any(_RULING.search(s.title) for s in slices):
        return set()
    return {s.id for s in slices if _ASIDE.search(s.title)}


def score_slices(q, slices, dull=()):
    """[(score, slice, best sentence)] best first; stable for ties."""
    toks = []
    for s in slices:
        text = s.title + "\n" + s.content
        if s.words is None or s.words[0] != text:
            s.words = (text, tokens(text))
        toks.append(s.words[1])
    w = idf([set(t) for t in toks], q.terms)
    if any(t not in dull for t in q.terms):         # words of the page's own title tell its parts apart badly
        w = {t: v * (0.3 if t in dull else 1) for t, v in w.items()}
    aside, out = asides(q, slices), []
    ruling = aside or any(_RULING.search(s.title) for s in slices)
    for i, (s, t) in enumerate(zip(slices, toks)):
        c = coverage(q, w, t)
        body = s.content
        if s.kind == "table":                       # quote a data row, not the caption or header
            rows = [x for x in body.split("\n") if x.startswith("|")]
            body = "\n".join(rows[2:] if len(rows) > 2 else rows)
        sent, sc = best_sentence(q, w, body) if c else ("", 0.0)
        title = coverage(q, w, tokens(s.title))
        v = 0.45 * c + 0.4 * sc + 0.2 * title
        if s.kind == "table":
            v = 0.7 * c + 0.2 * sc + 0.2 * title + (0.18 if q.wants_number and c else 0)
        if s.boiler:
            v *= 0.35
        if s.ugc and signals.poses(s.content):      # a review or comment dressed up as an official notice
            v *= 0.35
        if s.id in aside:
            v *= 0.5
        elif ruling and c >= 0.3 and _HOLDS.search(s.content):
            v += 0.12
        if s.tokens < 6:
            v *= 0.6
        fy = _FILING.search(s.title)
        if fy:                                      # same line items every year: the year asked for decides
            v += (0.5 if q.year == fy.group(1) else 0) + (0.12 if "Balance sheet items" in s.title else -0.1 if "Other tagged" in s.title else 0)
            v += 0.15 if q.flow and "Full-year" in s.title else 0
        out.append((v, -i, s, sent))
    out.sort(key=lambda x: (-x[0], -x[1]))
    return [(v, s, sent) for v, _, s, sent in out], w
