"""Tokenising, sentence splitting and date parsing shared by every module."""
import datetime as dt
import functools
import re
import unicodedata

STOP = set("""a an and are as at be been but by can did do does for from had has have how i if in into is it its
me my no not of on or our please so than that the their them then there these they this to was we were what when
where which who whom whose will with would you your give answer use using per vs find page tell about any""".split())
_WORD = re.compile(r"[a-z0-9]+(?:[.'’][a-z0-9]+)*", re.I)
ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e\u202a-\u202e\u2066-\u2069]")


_SAME = {"born": "birth", "birthplace": "birth", "founded": "found", "founding": "found", "established": "found", "founder": "founder",
         "opening": "open", "opened": "open", "dedicated": "dedication", "designed": "architect", "designer": "architect",
         "standings": "rank", "standing": "rank", "ranking": "rank", "rankings": "rank", "ranked": "rank",
         "indigent": "poor", "attorney": "lawyer", "counsel": "lawyer",
         "supplied": "provide", "supply": "provide"}


@functools.lru_cache(200_000)
def stem(w):
    w = w.lower().replace("’", "'")
    w = _SAME.get(w, w)
    if w.endswith("'s"):
        w = w[:-2]
    if len(w) > 6 and w.endswith(("ics", "ical")):      # politics, political, politic; statistics, statistical
        w = w[:-1] if w.endswith("ics") else w[:-2]
    if len(w) > 4 and not w[0].isdigit():
        for suf, rep in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("ly", ""), ("es", "e"), ("s", "")):
            if w.endswith(suf) and len(w) - len(suf) >= 3 and not (suf == "s" and w.endswith(("ss", "us", "is"))):
                w = w[: len(w) - len(suf)] + rep
                break
        if len(w) > 4 and w.endswith("e"):
            w = w[:-1]
        if len(w) > 4 and w[-1] == w[-2] and w[-1] not in "sl":
            w = w[:-1]
    return w


_V = re.compile(r"\b[vV](?=\d+(?:\.\d+)*\b)")                 # "v20" and "20" name the same version


def plain(text):
    """Família and Familia are the same word."""
    return text if text.isascii() else "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def tokens(text):
    return [stem(w) for w in _WORD.findall(_V.sub("", plain(text)))]


def query_terms(text):
    """Distinct content stems in order; falls back to every word for all-stopword queries."""
    seen, out = set(), []
    words = _WORD.findall(_V.sub("", plain(text)))
    for w in words:
        s = stem(w)
        if w.lower() in STOP or s in seen or (len(s) < 2 and not s.isdigit()):
            continue
        seen.add(s)
        out.append(s)
    return out or list(dict.fromkeys(stem(w) for w in words))


_CHAT = set("""answer cite quote state report identify start follow label resolve calculate compute separate each amount amounts
label exact sentence supported contradicted filing brief claim cites overall listed called official does backs back most
rather instead only both either find found name names named year years number numbers respectively calendar difference""".split())


_UNWANTED = re.compile(r",\s*(?:and\s+)?(?:not|rather than|instead of|excluding)\b[^,.;?!]*|(?:^|(?<=[.?!]))\s*do not use\b[^.?!]*", re.I)


def wanted_part(query):
    """The question without what it says to avoid: "..., not a release note"."""
    return _UNWANTED.sub(" ", query)


def condense(query, limit=9):
    """Search words for a long question: names and numbers first, then the other content words, in reading order."""
    query = wanted_part(query)
    words = re.findall(r"[^\W_][\w.'’&-]*", query)
    if len(words) <= min(11, limit):
        return query
    keep, seen = [], set()
    first = {m.end() for m in re.finditer(r"(?:^|[.?!:]\s+)(?=\w)", query)}
    pos = 0
    for i, w in enumerate(words):
        pos = query.index(w, pos)
        w2 = re.sub(r"['’]s$|[.'’-]+$", "", w)
        low = w2.lower()
        if low not in seen and low not in STOP and low not in _CHAT and (len(w2) > 2 or w2[:1].isdigit() or w2.isupper()):
            seen.add(low)
            strong = (w2[0].isupper() and pos not in first) or any(c.isdigit() for c in w2)
            keep.append((not strong, i, w2))
        pos += len(w)
    return " ".join(w for _, _, w in sorted(sorted(keep)[:limit], key=lambda x: x[1]))


_ABBR = re.compile(r"(?:\b(?:v|vs|no|nos|mr|mrs|ms|dr|st|inc|co|corp|ltd|u\.s|e\.g|i\.e|cir|id|cf|sec|art|jr|sr|supp|ed|al"
                   r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|[a-z])\.)$", re.I)


def sentences(text):
    out = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        start = 0
        for m in re.finditer(r"[.!?][\"'”’)\]]*\s+(?=[\"'“‘(\[]?[A-Z0-9])", line):
            head = line[start:m.end()].strip()
            if _ABBR.search(head):
                continue
            out.append(head)
            start = m.end()
        if line[start:].strip():
            out.append(line[start:].strip())
    return out


def clip(s, n):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


MONTHS = {m: i + 1 for i, m in enumerate(
    "january february march april may june july august september october november december".split())}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9
_MON = r"(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)"
DATE_RE = re.compile(
    rf"\b(\d{{4}})-(\d{{2}})-(\d{{2}})(?!\d)|\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\.?,?\s+(\d{{4}})\b"
    rf"|\b{_MON}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)


def _mk(y, m, d):
    try:
        return dt.date(int(y), int(m), int(d))
    except ValueError:
        return None


def find_dates(text):
    """[(date, start, end)] for every full date in text."""
    out = []
    for m in DATE_RE.finditer(text):
        g = m.groups()
        if g[0]:
            d = _mk(g[0], g[1], g[2])
        elif g[3]:
            d = _mk(g[5], MONTHS[g[4].lower()], g[3])
        else:
            d = _mk(g[8], MONTHS[g[6].lower()], g[7])
        if d and 1700 < d.year < 2200:
            out.append((d, m.start(), m.end()))
    return out


def parse_date(text):
    text = str(text or "")
    found = find_dates(text)
    if found:
        return found[0][0]
    m = re.search(r"\b(20\d\d|19\d\d)[/.](\d{1,2})[/.](\d{1,2})\b", text)
    return _mk(*m.groups()) if m else None
