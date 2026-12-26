"""Small passages cut from slices: the few table rows or sentences that answer a question.

An id names its slice and the part taken, such as t5~r3.7 (rows 3 and 7, with the header) or s12~4-6 (sentences 4 to 6), so /open
can rebuild the passage from the page alone, without knowing the question."""
import re

import rank
from textutil import clip, sentences, stem, tokens

ROOM, WHOLE, MAX_ROWS, KEEP = 650, 850, 5, 3
_NUM, _YEAR = re.compile(r"\d"), re.compile(r"\b1[5-9]\d\d\b|\b20\d\d\b")
_PLAIN = re.compile(r"^[\s$€£(]*-?[\d,.]+[\s%)]*$")
_BALANCE = re.compile(r"\bbalance sheets?\b|\bfinancial position\b", re.I)


_MONEY, _PRICE = re.compile(r"[$€£]\s?\d"), {stem(t) for t in "price pricing cost charge fee billing paid monthly minimum".split()}
_SIZE = re.compile(r"\b\d[\d,.]*\s?(?:[KMGT]i?B|ms|seconds?|minutes?|hours?|vCPUs?|requests?|million)\b", re.I)
_LIMIT = {stem(t) for t in "limit limits memory cpu quota timeout size maximum concurrency".split()}
_TERMS = re.compile(r"\bfree tier\b|\bfree (?:per|requests)|\bincluded per\b|\bminimum (?:charge|of)\b|\bper additional\b", re.I)
_RULE = re.compile(r"\b(?:cannot|must|may not|shall|no (?:state|official|person|one)|is (?:not |un)?(?:constitutional|entitled|required)|we (?:hold|conclude)|there is no)\b", re.I)


_EVENT = {"launch": r"launch\w*", "open": r"open(?:ed|ing|s)?|inaugurat\w+", "found": r"found(?:ed|ing|ation)|establish\w+", "dedicat": r"dedicat\w+",
          "releas": r"releas\w+", "complet": r"complet\w+", "sign": r"signed|signing", "establish": r"establish\w+|founded", "inaugurat": r"inaugurat\w+|opened"}


# "born 26 April 1917", "(April 26, 1917 – May 16, 2019)"
_LIFE = re.compile(r"\bborn\b[^.]{0,60}\d{4}|\b\d{4}\s?[–—-]\s?[^()\n]{0,30}\b\d{4}\)", re.I)


_NAMESAKE = re.compile(r"\bnamesakes?\b|\bnamed (?:after|for)\b|\bgave (?:his|her|its|their) name\b|\borigin of (?:the |its )?name\b", re.I)


def _named_for(text, q):
    """The text says that what the question is about was named for someone: "named after Simon Fraser", not "named after the river"."""
    for m in re.finditer(r"\b(?:re)?named\b[^.\n]{0,40}?\b(?:after|for|in (?:honou?r|memory) of)\s+(?:(?:the |its |a )?(?:[a-z-]+ ){0,4}[A-Z]|him\b|her\b)", text):
        before = set(tokens(text[max(0, m.start() - 160):m.start()]))
        if before & (set(q.terms) - {"name", "birth", "born", "year", "date"}):
            return True
    return False


def _states(q):
    """A test for sentences that state the asked event or version outright, or None. "At its launch in 2003" does; a report number does not."""
    out = []
    deeds = tokens(re.sub(r"(?i)\b(?:co-?)?founders?\b|\bopeners?\b", " ", q.text))
    event = [v for k, v in _EVENT.items() if any(t.startswith(k) for t in deeds)]
    if event and q.wants_date and "birth" not in q.terms:                          # both the deed and the year
        e, y = "(?:" + "|".join(event) + ")", r"\b(?:1[5-9]|20)\d\d\b"
        out.append(rf"\b{e}[^.\n]{{0,90}}{y}|{y}[^.\n]{{0,90}}\b{e}")
    if "version" in q.terms:
        out.append(r"\b(?:requires?|needs?|since|from|with|until|in|as of|before|than) (?:[A-Z]\w+ |version |release )+v?\d+\.\d+|\bversion: \d+\.\d+")
    return re.compile("|".join(out), re.I) if out else None


def _each(q):
    """"cost per secret" is answered by "$0.40 / secret", not by a free tier in dollars."""
    m = re.search(r"\b(?:prices?|costs?|fees?|charges?|rates?|pricing) (?:per|for (?:a|an|each|one|every)|of (?:a|an|each|one)) ([a-z]{3,})", q.text, re.I)
    return m and re.compile(r"[$€£]\s?[\d.,]+[^$€£\n|]{0,25}?(?:\bper|/)\s*(?:[\w-]+\s+){0,2}?" + re.escape(stem(m[1])), re.I)


def _kind(q):
    """How much more a sentence or row is worth when it holds the kind of value asked for."""
    terms, tests = set(q.terms), []
    if terms & _PRICE:
        tests += [_MONEY, _TERMS]
    if terms & _LIMIT:
        tests.append(_SIZE)
    nouns = [t for t in q.terms if len(t) > 3 and not t.isdigit()]
    if nouns and re.search(r"\b(?:how many|number of|count|total)\b|\b(?:accepted|received|sold|killed|employed|enrolled)\b", q.text, re.I):
        tests.append(re.compile(r"\b\d[\d,]*\s+(?:\w+\s+){0,2}?(?:" + "|".join(map(re.escape, nouns)) + r")\w*", re.I))      # "2,296 papers"
    states = _states(q)
    if states:
        tests.append(states)
    elif q.wants_date:
        tests.append(_YEAR)
    return lambda text: 1.3 if any(t.search(text) for t in tests) else 1.0


def units(content):
    """Sentences and lines in order, each with the number of the line it came from."""
    out = []
    for n, line in enumerate(content.split("\n")):
        for s in ([line] if line.startswith(("```", "    ", "- ")) and len(line) < 500 else sentences(line)):
            if s.strip():
                out.append((n, s))
    return out


def _join(us):
    out = ""
    for i, (n, s) in enumerate(us):
        out += ("" if not i else " " if us[i - 1][0] == n else "\n") + s
    return out


def _cells(row):
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))]


def table_parts(content):
    """(text before the table, header lines, data rows)"""
    lines = content.split("\n")
    first = next((i for i, x in enumerate(lines) if x.startswith("|")), len(lines))
    rows = [x for x in lines[first:] if x.startswith("|")]
    n = 2 if len(rows) > 1 and re.fullmatch(r"[|\s:-]+", rows[1]) else 0
    return "\n".join(lines[:first]), rows[:n], rows[n:]


def _context(rows):
    """Leading rows that only name the columns, such as years under an empty header."""
    out = []
    for i, r in enumerate(rows[:4]):
        cells = [c for c in _cells(r) if c]
        if cells and any(_PLAIN.match(c) and not re.fullmatch(r"(?:19|20)\d\d", c) for c in cells[1:]):
            break
        if len(cells) > 1 and any(re.search(r"(?<![\d.,])(?:19|20)\d\d(?!\d)", c) for c in cells):
            out.append(i)
    return out


def _pick_rows(q, s, rows, w):
    """Row numbers that name what the question asks for, best first, and how well the first one does."""
    terms, kind = set(q.terms), _kind(q)
    bags = [[tokens(c) for c in _cells(r)] for r in rows]
    have = [set(t for c in b for t in c) & terms for b in bags]
    local = rank.idf(have, q.terms)                     # a word in every row does not tell rows apart
    seq = " " + " ".join(tokens(q.text)) + " "
    def gain(i, left):
        b = bags[i]
        v = sum(local[t] * w.get(t, 1) for t in have[i] & left)
        if not v:
            return 0.0
        label = next((c for c in b if c), [])
        if label:
            fit = sum(t in terms for t in label) / len(label)
            v *= 0.45 + 0.55 * fit
            if len(label) <= 8 and f" {' '.join(label)} " in seq:
                v *= 1.7                                # the row is named word for word
        if label and label[0] == "total" and f" {' '.join(label)} " not in seq:
            v *= 0.3                                    # the sum of all rows is not the row asked for
        return v * kind(rows[i]) * (1 if any(_NUM.search(c) for c in rows[i].split("|")[2:]) else 0.6)
    got, left, top = [], set(terms), 0.0
    while len(got) < MAX_ROWS:
        i = max((i for i in range(len(rows)) if i not in got), key=lambda i: (gain(i, left), -i), default=None)
        v = gain(i, left) if i is not None else 0
        if v <= 0 or got and v < 0.42 * top:
            break
        top = top or v
        got.append(i)
        left -= {t for t in have[i] if local[t] >= 0.8 * max(local[x] for x in have[i])} if v else set()
    called = [i for i, b in enumerate(bags) if b and b[0] and not all(t.isdigit() for t in b[0]) and f" {' '.join(b[0])} " in seq]
    if len(got) >= 2 and 2 <= len(called) <= 6 and all(i in called for i in got):
        got = called                                    # several rows are asked for by name: all of those
    return got, top


def _sheet(content):
    """Whether a table is a balance sheet, not a note about one line of it."""
    flat = content.lower()
    return bool(re.search(r"\| *total assets\b", flat) and re.search(r"\| *total (?:current liabilities|liabilities and)\b", flat))


def _table(q, s, w, v):
    head, cols, rows = table_parts(s.content)
    small = len(rows) <= 4 and len(s.content) < 900
    got = list(range(len(rows))) if small else _pick_rows(q, s, rows, w)[0]
    if not got:
        return
    tot = sum(w.get(t, 1) for t in q.terms) or 1
    shown = set(tokens(" ".join([head, s.title, *cols[:1]] + [rows[i] for i in got])))
    named = sum(w.get(t, 1) for t in shown & set(q.terms)) / tot
    seq, named_row = " " + " ".join(tokens(q.text)) + " ", False
    names = " " + " | ".join(" ".join(tokens(x)) for x in re.findall(r"[A-Z][\w'’.-]+(?: (?:of |and |the )*[A-Z][\w'’.-]+)*", q.text)) + " "
    for i in got:                                       # "Total current assets" asked for by that very name
        label = next((tokens(c) for c in _cells(rows[i]) if re.search(r"[^\W\d]", c)), [])
        if set(label) <= q.dull:                        # the page's own subject names no row in particular
            continue
        if len(label) >= 2 and f" {' '.join(label)} " in seq:
            v += 0.06 * min(6, len(label))
        if label and f" {' '.join(label)} " in names and not named_row and (q.wants_number or re.search(r"\b(?:table|row|standings|ranking)s?\b", q.text, re.I)):
            named_row = True
            v += 0.4                                    # the row headed by the name asked about, not one that mentions it
    name = tokens(re.sub(r" \((?:rows|part) .*\)$", "", s.title).split(" > ")[-1].split(": ")[0])
    if len(name) >= 2 and f" {' '.join(name)} " in seq and not set(name) <= q.dull:
        v += 0.12                                       # the table under the very heading asked for
    if _BALANCE.search(q.text):
        if _sheet(s.content):
            v += 0.8                                    # the statement itself, not a note about one line of it
        elif not s.title.startswith("Figures tagged"):
            v -= 0.25
    seen = set(re.findall(r"\b(?:19|20)\d\d\b", " ".join([head, s.title, *cols, *rows[:3]])))
    if re.search(r"\bjan(?:uary|\.)? \d", q.text, re.I) and q.year:       # a year that ends in the first days of January carries the old number
        seen |= {q.year} if str(int(q.year) - 1) in seen else set()
    if q.year and seen and q.year not in seen:          # columns for other years
        v -= 0.5
    yield v + 0.75 * named, s.id if small else f"{s.id}~r{'.'.join(str(i) for i in sorted(got))}", None


def _text(q, s, w, v):
    name = set(tokens(re.sub(r" \(part \d+ of \d+\)$|^[\d.\s]+", "", s.title.split(" > ")[-1])))
    about = len(name) >= 2 and sum(t in q.terms and w.get(t, 0) > 0.5 for t in name) >= 0.6 * len(name)       # the section on just this
    if len(s.content) <= (1800 if about else WHOLE) and not s.title.startswith("Majority opinion"):
        best = max((rank.coverage(q, w, tokens(u)) for _, u in units(s.content)), default=0)
        many = _kind(q)(s.content)
        yield v + 0.5 * many * (0.55 * best + 0.45 * rank.coverage(q, w, tokens(s.content))), s.id, s.content
        return
    us = units(s.content)
    bags = [tokens(u) for _, u in us]
    each = [rank.coverage(q, w, b) if len(b) > 2 else 0 for b in bags]
    kind, ruling = _kind(q), s.title.startswith("Majority opinion")
    room = 420 if ruling else ROOM                      # a ruling is quoted by the sentence
    each = [e * kind(u) for e, (_, u) in zip(each, us)]
    if ruling:                                          # the court's own rule, not one it quotes or cites
        each = [e * (1.4 if _RULE.search(u) else 1) * (0.65 if "“" in u or len(re.findall(r"\bU\. ?S\.|\d d\b", u)) > 1 else 1) for e, (_, u) in zip(each, us)]
    best = []
    for i in range(len(us)):
        if not each[i] and i:
            continue
        a = b = i
        size = len(us[i][1])
        while True:                                     # grow towards the better neighbour while it fits
            opts = [(each[j] + 0.2 * (j > b), j == b + 1, j) for j in (a - 1, b + 1) if 0 <= j < len(us) and size + len(us[j][1]) <= room]
            if not opts or b - a >= 8:
                break
            grade, _, j = max(opts)
            if b - a >= 2 and grade - 0.2 * (j > b) < 0.25 * each[i]:
                break                                   # nothing near it adds to the point
            a, b, size = min(a, j), max(b, j), size + len(us[j][1])
        c = rank.coverage(q, w, [t for x in bags[a:b + 1] for t in x])
        best.append((0.55 * each[i] + 0.45 * c, a, b))
    best.sort(key=lambda x: (-x[0], x[1]))
    for name in re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", q.text):
        i = next((i for i, (_, u) in enumerate(us) if u.startswith(name) and len(u) < len(name) + 30), None)
        if i is not None:                               # the entry that defines the constant asked about
            b = i
            while b + 1 < len(us) and b - i < 8 and sum(len(u) for _, u in us[i:b + 2]) <= ROOM + 150 and not re.match(r"[A-Z][A-Z0-9]*_[A-Z0-9_]+ ?\(", us[b + 1][1]):
                b += 1
            yield v + 1.2, f"{s.id}~{i}-{b}", None
            return
    if best:
        top, a, b = best[0]
        yield v + 0.5 * top, f"{s.id}~{a}-{b}", None
        for x, c, d in best[1:]:
            if (c > b or d < a) and x > 0.8 * top:
                yield v + 0.5 * x - 0.1, f"{s.id}~{c}-{d}", None
                break


def cut(s, part):
    """The content of slice `s` that `part` names, or None."""
    m = re.fullmatch(r"r(\d+(?:\.\d+)*)", part)
    if m:
        head, cols, rows = table_parts(s.content)
        want = [int(i) for i in m.group(1).split(".")]
        if max(want) >= len(rows):
            return None
        keep = sorted(set(_context(rows)) | set(want))
        return _tidy(([clip(head, 160)] if head.strip() else []), cols + [rows[i] for i in keep])
    m = re.fullmatch(r"(\d+)-(\d+)", part)
    if m:
        us = units(s.content)[int(m[1]): int(m[2]) + 1]
        return _join(us) or None
    return None


def _tidy(head, rows):
    """Drop columns that are empty in the rows shown."""
    if len(rows) > 2 and re.fullmatch(r"[|\s:-]+", rows[1]):
        grid = [_cells(r) for r in [rows[0]] + rows[2:]]
        n = max(len(g) for g in grid)
        grid = [g + [""] * (n - len(g)) for g in grid]
        cols = [c for c in range(n) if any(g[c] for g in grid[1:])]
        if cols:
            line = lambda g: "| " + " | ".join(clip(g[c], 400).replace("|", "\\|") for c in cols) + " |"
            rows = [line(grid[0]), "|" + "---|" * len(cols)] + [line(g) for g in grid[1:]]
    return "\n".join(head + rows)


def find(slices, id):
    """(slice, content) for an id made here or by the slicer."""
    base, _, part = id.partition("~")
    if "," in id:                                       # several parts read together, each under its heading
        got = [find(slices, x) for x in id.split(",")]
        if not all(got):
            return None
        out, last = [], None
        for s, text in got:
            name = s.title.split(" > ")[-1]
            name = "" if name == last or text.startswith(name) else name
            out.append((clip(name, 90) + "\n" if name else "") + text)
            last = s.title.split(" > ")[-1]
        return got[0][0], "\n\n".join(out)
    for s in slices:
        if s.id == base:
            text = cut(s, part) if part else s.content
            return (s, text) if text else None
    return None


def _labels(text):
    return {" ".join(tokens(next((c for c in _cells(r) if re.search(r"[A-Za-z]{3}", c)), ""))) for r in table_parts(text)[2]} - {""}


def _together(out, slices):
    """All passages in one piece: a reader who opens only the first entry gets everything the page has on the question."""
    while len(out) > 1:
        ids = ",".join(x[2] for x in out)
        hit = find(slices, ids) if len(ids) <= 200 else None
        if hit:
            return [(out[0][0], out[0][1], ids, hit[1])]
        out = out[:-1]
    return out


_UNIT = re.compile(r"[$€£]\s?\d|\d[\d,.]*\s?(?:[KMGT]i?B?\b|ms\b|s\b|min\w*|sec\w*|hours?|days?|%|v?CPUs?)")


def _firm(text):
    """0..2: whether a statement gives a figure, and says what it applies to."""
    return bool(re.search(r"\d", text)) + bool(re.search(r"\d.*\bdefault\b|\bdefault\b.*\d", text, re.I)) + bool(re.search(r"\benforced\b|\beach\b.{0,60}\bother\b|\bto (?:en|de)crypt\b|\bencrypts?\b|\balways (?:provides?|encrypts?|encrypted|applies|uses?)\b|\b(?:requests?|invocations?|operations)\b|\bincluded\b.*\badditional\b", text, re.I))


def _concerns(query, slices, facets, title):
    """For a reader with a known profession: the best sentence or row on each thing that profession checks. [(score, slice, id, content)]"""
    dull = set(tokens(title))
    own = set(rank.Query(query).terms) & dull            # the product itself
    asked = set(rank.Query(query).terms) - dull
    n, found, n_first = len(slices) or 1, [], 0
    first = facets.index("") if "" in facets else len(facets)
    for f, pat in enumerate(facets):
        if not pat or f > first and (n_first >= 2 or len(found) >= 3):
            n_first = len(found)
            continue
        test, hits = re.compile(pat, re.I), []
        for pos, s in enumerate(slices):
            if s.boiler or s.id.startswith(("hidden-", "links")) or re.search(r"\bexamples?\b|\bchangelog\b", s.title, re.I):
                continue
            name = set(tokens(s.title.split(" > ")[-1]))
            base = 0.5 * (1 - pos / n) + 0.3 * bool(name & asked)
            if s.kind == "table":
                rows = table_parts(s.content)[2]
                label = [i for i, r in enumerate(rows) if test.search(r)]
                if label:
                    about = lambda i: test.search(rows[i]).start() <= rows[i].find("|", 2)      # the row on this, not one that mentions it
                    at = max(label, key=lambda i: (about(i), _firm(rows[i]), -i))
                    label.sort(key=lambda i: (not about(i), i))
                    few = sorted({at, *label[:2]}) if len(rows[at]) < 300 else [at]        # a price list is read by its first lines
                    if len(rows) <= 8 and len(label) == len(rows) and len(s.content) < 500:
                        few = range(len(rows))          # a small table on just this: its largest row matters as much as its first
                    hits.append((base + 0.1 + 0.25 * _firm(rows[at]) - 0.3 * (not _UNIT.search(rows[at]) and bool(re.search(r"\|\s*\d+\s*\|", rows[at]))), s, "r" + ".".join(map(str, few)), rows[at]))
                continue
            us = units(s.content)
            fits = [(_firm(u), -i) for i, (_, u) in enumerate(us) if len(u) < 700 and test.search(u)]
            if fits:
                firm, i = max(fits)
                i, u = -i, us[-i][1]
                a, b = max(0, i - 2), min(len(us) - 1, i + 1)
                while sum(len(x) for _, x in us[a:b + 1]) > 520 and b > a:
                    a, b = (a + 1, b) if a < i else (a, b - 1)
                while b + 1 < len(us) and (us[b + 1][1].startswith("- ") or u.rstrip().endswith(":") and len(us[b + 1][1]) < 120) and sum(len(x) for _, x in us[a:b + 2]) < 520:
                    b += 1                              # the rest of a short list belongs with it
                hits.append((base + (0.25 if f < first else 0.1) * firm + 0.2 * bool(own & set(tokens(u))) + 0.3 * (len(asked & set(tokens(" ".join(x for _, x in us[max(0, i - 5):i + 1])))) > 0), s, f"{a}-{b}", u))
        if hits:
            found.append((f, max(hits, key=lambda h: h[0])))
    out, plain = [], sum(not _UNIT.search(x) and bool(re.search(r"\|\s*\d+\s*\|", x)) for _, (*_, x) in found)     # "| 32 |": of what?
    for f, (v, s, part, _) in found:
        same = next((k for k, x in enumerate(out) if x[1] is s and part[0] == "r" and "~r" in x[2]), None)
        if same is not None:                            # another row of a table already chosen
            rows = sorted({int(i) for i in (out[same][2].split("~r")[1] + "." + part[1:]).split(".")})[:8]
            i = f"{s.id}~r{'.'.join(map(str, rows))}"
            out[same] = (out[same][0] + v, s, i, find([s], i)[1])
        elif not any(x[1] is s and x[2].endswith(part) for x in out):
            i = f"{s.id}~{part}"
            hit = find([s], i)
            if hit and not any(hit[1] in x[3] or x[3] in hit[1] for x in out):
                out.append((v, s, i, hit[1]))
    return out, sum(1 if f < first else 0.15 for f, _ in found) - plain


def _counted(q):
    """A test for sentences that give the count asked for in the question's own words: "2,296 papers accepted to the Main Conference"."""
    if not re.search(r"\b(?:how many|number of|count|total)\b|\b(?:accepted|received|sold|killed|employed|enrolled|submitted|registered)\b", q.text, re.I):
        return None
    content = lambda t: [x for x in tokens(t) if x not in _SMALL and not x[:1].isdigit()]
    asked = content(q.text)
    runs = {tuple(asked[i:i + 3]) for i in range(len(asked) - 2)}
    def test(u):
        """How many of the question's word triples the sentence repeats, 0 when it gives no count or only a part of one."""
        if re.search(r"\b(?:of|among) (?:these|those|them|which)\b", u, re.I) or not re.search(r"(?<![\d.,-])(?!(?:19|20)\d\d\b)\d[\d,]*(?![\d.,]*\d|[-/%])", u):
            return 0
        got = content(u)
        return sum(tuple(got[i:i + 3]) in runs for i in range(len(got) - 2))
    return test


_SMALL = {stem(x) for x in "a an the of to at in on for by from with and or is are was were be been as".split()}
_SINCE = re.compile(r"\b(?i:starting (?:with|in|from)|beginning (?:with|in)|since|as of|(?:new|added|introduced|available) (?:in|since|from|with)|requires?|supported (?:since|from|in))"
                    r" (?:[A-Z][\w+#]*\s|version\s|release\s){1,3}v?(\d+(?:\.\d+)+)")


def _versions(q, slices):
    """[(slice, id, content)]: for "which version ...", the sentences that best state each version, in page order. At most two each, five in all."""
    best, plain = {}, rank.idf([set(tokens(s.content)) for s in slices], q.terms)
    for n, s in enumerate(slices):
        if s.boiler or s.kind != "section" or s.id.startswith(("top", "hidden-", "links", "timeline")):
            continue
        for i, (_, u) in enumerate(units(s.content)):
            for m in _SINCE.finditer(u) if len(u) < 420 else ():
                v = rank.coverage(q, plain, tokens(u))
                if v > 0.12:
                    best.setdefault(m[1], []).append((v, n, i, s))
    tops = sorted((sorted(x, key=lambda x: (-x[0], x[1], x[2]))[:2] for x in best.values()), key=lambda x: -x[0][0])[:3]
    tops = [x for x in tops if x[0][0] >= 0.5 * tops[0][0][0]]
    got = ([x[0] for x in tops] + sorted((x[1] for x in tops if len(x) > 1 and x[1][0] >= 0.35 * x[0][0]), key=lambda x: -x[0]))[:5]
    out = []
    for _, n, i, s in sorted(got, key=lambda x: (x[1], x[2])):
        hit = find([s], f"{s.id}~{i}-{i}")
        if hit and all(hit[1] != o[2] for o in out):
            out.append((s, f"{s.id}~{i}-{i}", hit[1]))
    return out


_BACK = re.compile(r"(?:references|external links|see also|further reading|bibliography|citations|footnotes|works cited|table of contents|contents)", re.I)


def _row_found(q, best):
    """The table row that was asked for by name is the answer: anything beside it only makes the reader look twice."""
    _, s, i, c = best
    if s.kind != "table" or "~r" not in i:
        return False
    asked = set(tokens(q.text))
    head, cols, rows = table_parts(c)
    for r in rows:
        cells = [set(tokens(x)) for x in _cells(r)[:3]]
        if any(x and x <= asked and not all(t.isdigit() for t in x) for x in cells) and len(asked & set(tokens(" ".join([head, s.title, *cols])))) >= 2:
            return True
    return False


_COUNT = {w: str(i + 1) for i, w in enumerate("one two three four five six seven eight nine ten".split())}
_SPELLED = re.compile(r"\b(" + "|".join(_COUNT) + r") (thousand|million|billion)\b", re.I)


def _in_digits(out, slices):
    """A figure spelled out in the first piece ("one million requests") is followed by the page's own line that gives it in digits."""
    said = next((u for _, u in units(out[0][3]) if _SPELLED.search(u)), "") if out else ""
    m = _SPELLED.search(said)
    if not m:
        return out
    digits = re.compile(rf"\b{_COUNT[m[1].lower()]} ?{m[2]}\b", re.I)
    if any(digits.search(x[3]) for x in out):
        return out
    want, best = set(rank.Query(said[max(0, m.start() - 60):m.end() + 60]).terms), None
    for s in slices:
        if s.boiler or s.kind == "table" or not digits.search(s.content):
            continue
        for i, (_, u) in enumerate(units(s.content)):
            v = len(want & set(tokens(u)))
            if len(u) < 300 and digits.search(u) and v >= 4 and (not best or v > best[0]):
                best = (v, s, f"{s.id}~{i}-{i}")
    return out[:1] + [(out[0][0], best[1], best[2], find([best[1]], best[2])[1])] + out[1:] if best else out


def _price_of_one(q, out, shown, w):
    """For "cost per secret", the line that states the price of one comes first."""
    each = _each(q)
    if not out or not each or each.search(out[0][3]):
        return out
    hits = []
    for s in shown:
        if s.boiler or s.id.startswith(("top", "timeline")) or not each.search(s.content):
            continue
        if s.kind == "table":
            hits += [(0.8 + 0.2 * rank.coverage(q, w, tokens(r)), s, f"{s.id}~r{i}") for i, r in enumerate(table_parts(s.content)[2]) if each.search(r) or not i and each.search(s.content.split("\n")[0])]
        else:
            hits += [(0.8 + rank.coverage(q, w, tokens(u)), s, f"{s.id}~{i}-{i}") for i, (_, u) in enumerate(units(s.content)) if len(u) < 500 and each.search(u)]
    if hits:                                        # the page states the price of one: that comes first
        _, s, i = max(hits, key=lambda x: x[0])
        out = [(out[0][0], s, i, (find([s], i) or (s, ""))[1])] + out[:1]
    return out


def pick(query, slices, keep=KEEP, extra=(), title="", facets=()):
    """[(score, slice, id, content)] best first: few, short and different from each other."""
    if facets:
        got, n = _concerns(query, slices, facets, title)
        if got:
            q = rank.Query(query)
            q.concerns = n
            got = _in_digits(_price_of_one(q, got, slices, {}), slices)
            return _together(got, slices) if keep > 2 else got, [(0.4 + 0.3 * n + 0.3 * min(1.5, got[0][0]), got[0][1], got[0][3])], q
    q = rank.focus(query)
    for t in extra:                                     # what this reader cares about, when the question does not say
        if t not in q.terms:
            q.terms.append(t)
    whole = [s for s in slices if not s.boiler and s.id != "top"]
    talk = [s for s in whole if s.ugc] if re.search(r"\b(?:reviews?|repl(?:y|ies)|comments?|answers?)\b", query, re.I) else []
    if talk and sum(len(s.content) for s in talk) < 6000 and len(",".join(s.id for s in talk)) <= 200:
        ranked, _ = rank.score_slices(q, talk)          # what people wrote was asked for: all of it, in order
        return [(1.0, talk[0], ",".join(s.id for s in talk), find(slices, ",".join(s.id for s in talk))[1])], ranked or [(1.0, talk[0], "")], q
    if len(whole) > 1 and sum(len(s.content) for s in whole) < 2000 and all(s.kind != "table" or s.content.count("\n") < 14 for s in whole):
        ids = ",".join(s.id for s in whole)             # a short page is its own best passage
        if len(ids) <= 200:
            q = rank.focus(query)
            ranked, _ = rank.score_slices(q, whole)
            return [(ranked[0][0], ranked[0][1], ids, find(slices, ids)[1])], ranked, q
    dull = q.dull = set(tokens(title))
    shown = [s for s in slices if not s.id.startswith(("hidden-", "links"))]
    if not _BACK.search(query):                         # lists of sources and links hold many words of the question but no answer
        shown = [s for s in shown if not _BACK.fullmatch(re.sub(r" \(part \d+ of \d+\)$", "", s.title).split(" > ")[-1].strip())] or shown
    ranked, w = rank.score_slices(q, shown or slices, dull)
    if any(t not in dull for t in q.terms):
        q.pairs = {p for p in q.pairs if not (p[0] in dull and p[1] in dull)}
    cands = []
    place = {id(s): n / (len(slices) or 1) for n, s in enumerate(slices)}
    kind = _kind(q)
    sheets = [x for x in ranked[40:] if x[1].kind == "table" and _sheet(x[1].content)] if _BALANCE.search(query) else []
    for v, s, _ in ranked[:40] + sheets:
        if v <= 0:
            continue
        if extra:                                       # a reader's general interest: the page's main part, with actual values
            v += 0.25 * (1 - place[id(s)]) + 0.15 * (kind(s.content) > 1) + 0.2 * bool(_TERMS.search(s.content)) * (kind(s.content) > 1)
            v -= 0.3 * bool(re.search(r"\bexamples?\b", s.title, re.I))
            name = set(tokens(re.sub(r" \(part \d+ of \d+\)$", "", s.title).split(" > ")[-1]))
            v += 0.35 * bool(name and name <= set(tokens(query)))       # the section on the very product, not a sibling of it
        if s.id == "top":                               # what the page is, and when it was published
            v += 0.35 * (q.wants_date and bool(_YEAR.search(s.content))) - 0.1
        cands += [(x, s, i, c) for x, i, c in (_table if s.kind == "table" else _text)(q, s, w, v)]
    states = _states(q)
    if states:
        cands = [(x + 0.35 * bool(states.search(c or (find([s], i) or (s, ""))[1])), s, i, c) for x, s, i, c in cands]
    cands.sort(key=lambda x: -x[0])
    if re.search(r"\b(?:table|row|standings|ranking)s?\b", query, re.I):
        keep = 1                                        # one row of one table is asked for
    out, seen, room = [], [], 1500
    tot, told = sum(w.values()) or 1, set()
    table = lambda p: p[1].kind == "table"
    pool = [(x, s, i, c or (find([s], i) or (s, ""))[1]) for x, s, i, c in cands[:24]]
    pool = [(x, s, i, c, set(tokens(c + " " + s.title))) for x, s, i, c in pool if c]
    all_ = list(pool)
    while pool and not (out and _row_found(q, out[0])) and len(out) < keep + 2 * (bool(out) and out[0][1].title.startswith("Majority opinion")):
        gain = lambda p: p[0] + 0.5 * bool(out) * sum(w.get(t, 0) for t in p[4] - told if t in q.terms) / tot      # what the others left unsaid
        best = max(pool, key=gain)
        pool.remove(best)
        x, s, i, c, bag = best
        fresh = sum(w.get(t, 0) for t in bag - told if t in q.terms) / tot
        if out and gain(best) < 0.6 * out[0][0]:
            break
        if out and fresh < 0.12 and (table(out[0]) or x < 0.85 * out[0][0]):
            continue                                    # says nothing new about the question
        if s.kind == "table" and any(o[1].kind == "table" and _labels(c) & _labels(o[3]) for o in out):
            continue                                    # a second table on the same rows only adds conflicting figures
        if len(bag) < 2 or any(len(bag & b) > 0.8 * min(len(bag), len(b)) for b in seen) or out and len(c) > room:
            continue
        seen.append(bag)
        told |= bag
        room -= len(c)
        out.append((x, s, i, c))
    if states and out and not any(states.search(o[3]) for o in out):
        hit = next((p for p in all_ if states.search(p[3]) and p[0] > 0.3 * out[0][0]), None)
        if hit:                                         # the page does state it: that comes first
            out = [hit[:4]] + out[:1]
    count = _counted(q)
    if count and out and not table(out[0]):
        said = []
        for s in shown:
            if s.kind == "section" and not s.boiler and s.id != "top":
                us = units(s.content)
                for i, (_, u) in enumerate(us):
                    j = next((j for j in (i, i + 1) if j < len(us) and len(" ".join(x for _, x in us[i:j + 1])) < 420 and count(" ".join(x for _, x in us[i:j + 1]))), None)
                    if j is not None and not any(x is s and a <= i <= b for x, a, b in said):
                        said.append((s, i, j))
        if 0 < len(said) <= 6:                          # the page states it: those sentences, not the paragraphs around the topic
            said.sort(key=lambda x: -count(find([x[0]], f"{x[0].id}~{x[1]}-{x[2]}")[1]))
            out = [(out[0][0], s, f"{s.id}~{i}-{j}", find([s], f"{s.id}~{i}-{j}")[1]) for s, i, j in said[:3]]
    if "version" in q.terms and not re.search(r"\d+\.\d+", query) and not (out and table(out[0])):
        said = _versions(q, shown)
        if len(said) >= 2:                              # one statement for each version, then whatever else was best
            new = [(out[0][0] if out else 0.5, *x) for x in said]
            out = new + [o for o in out if o[1].id != "top" and not any(o[1] is x[1] for x in new)][:1]
    if not out and ranked:
        s = ranked[0][1]
        us = units(s.content)
        i = s.id if len(s.content) <= WHOLE or s.kind != "section" else f"{s.id}~0-{min(3, len(us) - 1)}"
        if s.kind == "table" and len(s.content) > 900:
            i = f"{s.id}~r" + ".".join(str(n) for n in range(min(5, len(table_parts(s.content)[2]))))
        out = [(0.0, s, i, (find([s], i) or (s, s.content))[1])]
    if {"birth", "born"} & set(q.terms) and not any(_LIFE.search(o[3]) for o in out[:1]):
        lead = [x for x in slices[:12] if not x.boiler and x.kind == "section" and _LIFE.search(x.content)]
        top = next((x for x in lead if any(len(u) > 60 and _LIFE.search(u) for _, u in units(x.content))), None)
        if top:                                         # a person's dates stand in the opening lines
            i = next((n for n, (_, u) in enumerate(units(top.content)) if len(u) > 60 and _LIFE.search(u)), 0)
            i = "top" if top.id == "top" else f"{top.id}~{max(0, i - 1)}-{i + 1}"
            out = [(out[0][0] + 0.1 if out else 0.5, top, i, (find([top], i) or (0, top.content))[1])] + [o for o in out if o[1] is not top][:1]
    if out and _NAMESAKE.search(query) and not any(_named_for(o[3], q) for o in out):
        hits = []
        for s in shown:
            if s.boiler or s.id.startswith(("top", "timeline")):
                continue
            if s.kind == "table":
                rows = table_parts(s.content)[2]
                hits += [(1.0, s, f"{s.id}~r{i}") for i, r in enumerate(rows) if re.match(r"\W*(?:etymology|named (?:after|for)|namesake|eponym)\b", r, re.I) and len(rows) < 60]
            else:
                hits += [(rank.coverage(q, w, tokens(u)), s, f"{s.id}~{i}-{i}") for i, (_, u) in enumerate(units(s.content)) if len(u) < 500 and _named_for(u, q)]
        if hits:                                        # the page says who the name comes from
            _, s, i = max(hits, key=lambda x: x[0])
            c = (find([s], i) or (s, ""))[1]
            out = out[:1] + [(0.9 * out[0][0], s, i, c)] + ([] if "birth" in q.terms else out[1:2])
    out = _price_of_one(q, out, shown, w)
    return _together(out, slices), ranked, q
