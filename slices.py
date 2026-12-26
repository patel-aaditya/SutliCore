"""Blocks -> small addressable slices with ids that never depend on the query."""
import re

from textutil import clip

MAX_CHARS, MIN_CHARS, TABLE_CHARS = 1800, 90, 24000       # passages.py cuts these down to the part asked for


class Slice:
    __slots__ = ("id", "kind", "title", "content", "ugc", "quote", "boiler", "path", "words")

    def __init__(self, id, kind, title, content, ugc=False, quote=False, boiler=False, path=""):
        self.id, self.kind, self.title, self.content = id, kind, title, content
        self.ugc, self.quote, self.boiler, self.path = ugc, quote, boiler, path
        self.words = None                           # (text, its tokens), filled in on first use

    @property
    def tokens(self):
        return (len(self.content) + 3) // 4


def _md(row):
    return "| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in row) + " |"


# "From", "$25", "/ month" on three lines is one price
_PAIR = re.compile(r"^- ([^\n:]{2,40}):\n- (?!.{0,40}:$)", re.M)               # a term and its value, listed one under the other
_SPLIT_PRICE = re.compile(r"((?:^|(?<=\n))(?:from|starting at|only)(?=\n+[$€£]\s?\d)|(?:^|(?<=\n))(?:from |starting at |only )?[$€£]\s?\d[\d,.]*(?=\n+(?:/|per\b)))\n+", re.I)


def _split_text(t, limit):
    """Cut an over-long paragraph at sentence ends without changing any character inside a sentence."""
    out, start = [], 0
    while len(t) - start > limit:
        cut = max(t.rfind(s, start + limit // 2, start + limit) for s in (". ", ".” ", "\n", "; "))
        cut = start + limit if cut < 0 else cut + 1
        out.append(t[start:cut].strip())
        start = cut
    out.append(t[start:].strip())
    return [x for x in out if x]


def table_chunks(b):
    """[(first label, last label, markdown)]; every chunk repeats the header rows."""
    width = max(len(r) for r in b.rows)
    rows = [r + [""] * (width - len(r)) for r in b.rows]
    for r in rows:                                  # filings print "$", "(" and ")" in cells of their own
        for c in range(width - 1):
            if r[c].strip() in ("$", "€", "£", "(", "$("):
                j = next((j for j in range(c + 1, min(width, c + 3)) if r[j].strip()), None)
                if j is not None:
                    r[j], r[c] = r[c].strip() + r[j].strip(), ""
        for c in range(1, width):
            if r[c].strip() in (")", "%", ")%"):
                j = next((j for j in range(c - 1, max(-1, c - 3), -1) if r[j].strip()), None)
                if j is not None:
                    r[j], r[c] = r[j].strip() + r[c].strip(), ""
    keep = [c for c in range(width) if any(r[c].strip() for r in rows)] or [0]
    rows = [[r[c] for c in keep] for r in rows]
    n = max(1, min(b.head, 3)) if len(rows) > 1 else 0
    head, body = rows[:n], rows[n:]
    if n > 1:                                       # flatten multi-row headers into one line
        merged = []
        for c in range(len(keep)):
            parts = list(dict.fromkeys(r[c].strip() for r in head if r[c].strip()))
            merged.append(" / ".join(parts))
        head = [merged]
    top = "\n".join([_md(h) for h in head] + (["|" + " --- |" * len(keep)] if head else []))
    out, cur, size = [], [], len(top)
    for r in body or [[]]:
        line = _md(r) if r else ""
        if cur and size + len(line) > TABLE_CHARS:
            out.append(cur)
            cur, size = [], len(top)
        cur.append((r, line))
        size += len(line) + 1
    out.append(cur)
    label = lambda r: next((c.strip() for c in r if c.strip()), "")
    return [(label(c[0][0]), label(c[-1][0]), (top + "\n" + "\n".join(x[1] for x in c)).strip()) for c in out]


def build(parsed):
    slices, used = [], {}
    path, sec, count = [], [], {"n": 0}

    def add(kind, title, content, blk, base=""):
        count["n"] += 1
        sid = base or f"s{count['n']}"
        k = used.get(sid, 0)
        used[sid] = k + 1
        slices.append(Slice(sid if not k else f"{sid}-{k + 1}", kind, title, content, blk.ugc, blk.quote, blk.boiler,
                            " > ".join(t for _, t in path)))

    def here(blk):
        t = " > ".join(x for _, x in path[-3:]) or parsed.h1 or parsed.title or "Page text"
        if blk.opinion:
            t = {"majority": "Majority opinion", "head-matter": "Syllabus and headnotes (not the opinion)"}.get(
                blk.opinion, blk.opinion.replace("-", " ").capitalize() + " opinion") + (f" > {path[-1][1]}" if path and blk.opinion != "head-matter" else "")
        return ("User-submitted: " if blk.ugc else "") + clip(t, 150)

    def flush():
        if not sec:
            return
        parts, size, first = [], 0, sec[0]
        chunks = []
        for b in sec:
            text = ("- " + b.text) if b.type == "li" else f"```\n{b.text}\n```" if b.type == "code" else \
                f"> {b.text}" if b.quote and b.type != "li" else b.text
            for t in (_split_text(text, MAX_CHARS) if len(text) > MAX_CHARS else [text]):
                if parts and size + len(t) > MAX_CHARS:
                    label = parts.pop() if len(parts) > 1 and len(parts[-1]) < 80 and parts[-1].rstrip()[-1:] == ":" else ""
                    chunks.append(parts)                # a label goes with what it introduces
                    parts, size = [label] * bool(label), len(label)
                parts.append(t)
                size += len(t) + 1
        chunks.append(parts)
        title = here(first)
        for i, c in enumerate(chunks):
            add("section", title + (f" (part {i + 1} of {len(chunks)})" if len(chunks) > 1 else ""), _SPLIT_PRICE.sub(r"\1 ", _SPLIT_PRICE.sub(r"\1 ", _PAIR.sub(r"- \1: ", "\n".join(c)))), first)
        sec.clear()

    for b in parsed.blocks:
        if b.type == "heading":
            small = sum(len(x.text) for x in sec) < MIN_CHARS and path and path[-1][0] < b.level and len(path) > 1
            if not small:
                flush()
            else:                                   # a stub section reads better joined to its first child
                pass
            while path and path[-1][0] >= b.level:
                path.pop()
            path.append((b.level, clip(b.text, 90)))
        elif b.type in ("table", "chart"):
            lead = sec[-1].text if sec and len(sec[-1].text) < 200 else ""
            flush()
            if b.type == "chart":
                add("chart", clip((here(b) + ": " if path else "") + (b.caption or "chart"), 180), b.text, b)
                continue
            chunks = table_chunks(b)
            cap = clip(b.caption or (lead if lead.endswith(":") else ""), 110)
            title = here(b) + (f": {cap}" if cap and cap not in here(b) else "")
            for i, (lo, hi, md) in enumerate(chunks):
                t = title + (f" (rows {clip(lo, 25)} to {clip(hi, 25)})" if len(chunks) > 1 else "")
                add("table", t, (b.caption + "\n" if b.caption else "") + md, b, f"t{count['n'] + 1}")
        else:
            if sec and (sec[-1].ugc != b.ugc or sec[-1].opinion != b.opinion or sec[-1].boiler != b.boiler):
                flush()
            sec.append(b)
    flush()
    return slices
