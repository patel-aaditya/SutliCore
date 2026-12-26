"""HTML -> structured blocks, keeping what a human sees apart from what is hidden."""
import html
import json
import re
from html.parser import HTMLParser

VOID = set("area base br col embed hr img input link meta param source track wbr".split())
BLOCK = set("""address article aside blockquote body dd details dialog div dl dt fieldset figcaption figure footer form
h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section summary table ul tr td th thead tbody tfoot caption html
option legend center""".split())
CLOSES = {"li": {"li"}, "p": {"p"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "tr": {"tr", "td", "th"},
          "td": {"td", "th"}, "th": {"td", "th"}, "option": {"option"}, "tbody": {"thead", "tbody", "tr", "td", "th"},
          "tfoot": {"tbody", "tr", "td", "th"}, "thead": {"caption"}}
SCOPE = {"li": {"ul", "ol", "menu"}, "tr": {"table"}, "td": {"table", "tr"}, "th": {"table", "tr"}, "dt": {"dl"},
         "dd": {"dl"}, "option": {"select"}, "tbody": {"table"}, "tfoot": {"table"}, "thead": {"table"},
         "p": BLOCK - {"p"}}


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs or {}, [], parent

    def iter(self, *tags):
        stack = [self]
        while stack:
            n = stack.pop()
            if not tags or n.tag in tags:
                yield n
            stack.extend(k for k in reversed(n.kids) if isinstance(k, Node))

    def text(self):
        out, stack = [], [self]
        while stack:
            n = stack.pop()
            if isinstance(n, str):
                out.append(n)
                continue
            if n.tag in ("script", "style", "template"):
                continue
            if n.tag in BLOCK or n.tag == "br":
                out.append(" ")
            stack.extend(reversed(n.kids))
        return " ".join("".join(out).split())


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.cur = Node("#root")
        self.comments, self.depth = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in CLOSES or tag in BLOCK:
            shut = CLOSES.get(tag, {"p"})
            stop = SCOPE.get(tag, SCOPE["p"])
            n = self.cur
            while n.parent is not None:
                if n.tag in shut:
                    self._pop_to(n)
                    n = self.cur
                    continue
                if n.tag in stop:
                    break
                n = n.parent
        node = Node(tag, {k: v if v is not None else "" for k, v in reversed(attrs)}, self.cur)
        self.cur.kids.append(node)
        if tag not in VOID and self.depth < 400:
            self.cur = node
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.cur.tag == tag:
            self._pop_to(self.cur)

    def _pop_to(self, node):
        while self.cur is not node:
            self.cur = self.cur.parent
            self.depth -= 1
        self.cur = node.parent
        self.depth -= 1

    def handle_endtag(self, tag):
        n = self.cur
        while n.parent is not None:
            if n.tag == tag:
                self._pop_to(n)
                return
            if n.tag == "table" and tag not in ("body", "html", "div", "section", "main", "article"):
                return
            n = n.parent

    def handle_data(self, data):
        if data:
            self.cur.kids.append(data)

    def handle_comment(self, data):
        self.comments.append(data)


# ---------------------------------------------------------------- CSS visibility

_PROPS = {"display", "visibility", "opacity", "font-size", "color", "background", "background-color", "position", "left",
          "top", "right", "bottom", "text-indent", "clip", "clip-path", "width", "height", "overflow", "transform", "font",
          "max-height"}
_NAMED = {"white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0), "gray": (128, 128, 128), "grey": (128, 128, 128),
          "silver": (192, 192, 192), "snow": (255, 250, 250), "ivory": (255, 255, 240), "whitesmoke": (245, 245, 245),
          "ghostwhite": (248, 248, 255), "blue": (0, 0, 255), "yellow": (255, 255, 0), "green": (0, 128, 0)}


def _color(v):
    """(r, g, b), 'transparent', or None when unknown."""
    v = v.strip().lower().replace("!important", "").strip()
    if v in _NAMED:
        return _NAMED[v]
    if v == "transparent":
        return "transparent"
    m = re.match(r"#([0-9a-f]{3,8})\b", v)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) == 8 and int(h[6:], 16) < 13:
            return "transparent"
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) if len(h) >= 6 else None
    m = re.match(r"rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)(?:[\s,/]+([\d.]+)(%?))?", v)
    if m:
        if m.group(4) and float(m.group(4)) / (100 if m.group(5) else 1) < 0.05:
            return "transparent"
        return tuple(int(m.group(i)) for i in (1, 2, 3))
    return None


def _decls(css):
    out = {}
    for part in css.split(";"):
        k, sep, v = part.partition(":")
        k = k.strip().lower()
        if sep and k in _PROPS:
            out[k] = v.strip().lower()
    return out


_COMPOUND = re.compile(r"([.#]?)(-?[_a-zA-Z*][\w-]*)|\[([\w-]+)(?:([~|^$*]?=)[\"']?([^\"'\]]*)[\"']?)?\]")


def _selector(sel):
    """[(combinator, [tests])] from right to left, or None when it uses something conditional."""
    sel = sel.strip()
    if not sel or ":" in sel or "+" in sel or "~" in sel.replace("~=", ""):
        return None
    parts = re.sub(r"\s*>\s*", " > ", sel).split()
    out, comb = [], " "
    for p in parts:
        if p == ">":
            comb = ">"
            continue
        tests, pos = [], 0
        for m in _COMPOUND.finditer(p):
            if m.start() != pos:
                return None
            pos = m.end()
            if m.group(3):
                tests.append(("[", m.group(3).lower(), m.group(4), m.group(5)))
            elif m.group(2) != "*":
                tests.append((m.group(1), m.group(2) if m.group(1) else m.group(2).lower()))
        if pos != len(p):
            return None
        out.append((comb, tests))
        comb = " "
    return out[::-1]


def _hit(node, tests):
    a = node.attrs
    for t in tests:
        if t[0] == ".":
            if t[1] not in a.get("class", "").split():
                return False
        elif t[0] == "#":
            if a.get("id") != t[1]:
                return False
        elif t[0] == "[":
            v = a.get(t[1])
            if v is None:
                return False
            op, want = t[2], t[3] or ""
            if op == "=" and v != want or op == "~=" and want not in v.split() or op == "*=" and want not in v \
                    or op == "^=" and not v.startswith(want) or op == "$=" and not v.endswith(want):
                return False
        elif node.tag != t[1]:
            return False
    return True


class Sheet:
    def __init__(self, css):
        self.index, self.vars = {}, {}
        css = re.sub(r"(?s)/\*.*?\*/", "", css)[:600_000]
        for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;}]+)", css):
            self.vars.setdefault(m.group(1), m.group(2).strip())
        self.n = 0
        self._block(css)

    def _block(self, css):
        i = 0
        while True:
            b = css.find("{", i)
            if b < 0:
                return
            depth, j = 1, b + 1
            while j < len(css) and depth:
                depth += {"{": 1, "}": -1}.get(css[j], 0)
                j += 1
            head, body = css[i:b].split(";")[-1].strip(), css[b + 1:j - 1]
            if head.startswith("@"):
                low = head.lower()
                if low.startswith(("@layer", "@supports")) or low.startswith("@media") and not re.search(
                        r"width|height|print|prefers|orientation|hover|resolution", low):
                    self._block(body)
            else:
                self._rule(head, body)
            i = j

    def _rule(self, head, body):
        d = _decls(body)
        if not d:
            return
        for sel in re.split(r",(?![^()]*\))", head):        # not the commas inside :is(a, b)
            s = _selector(sel)
            if not s:
                continue
            tests = s[0][1]
            key = next((t[0] + t[1] for t in tests if t[0] in ".#" and t[0]), None) or \
                next((t[1] for t in tests if t[0] == ""), "*")
            flat = [t for _, ts in s for t in ts]
            spec = (sum(t[0] == "#" for t in flat), sum(t[0] in (".", "[") for t in flat), sum(t[0] == "" for t in flat))
            self.n += 1
            self.index.setdefault(key, []).append((spec, self.n, s, d))

    def match(self, node):
        if not self.index:
            return {}
        keys = ["*", node.tag] + ["." + c for c in node.attrs.get("class", "").split()]
        if node.attrs.get("id"):
            keys.append("#" + node.attrs["id"])
        found = []
        for k in keys:
            for spec, n, sel, d in self.index.get(k, ()):
                if self._full(node, sel):
                    found.append((spec, n, d))
        out, hard = {}, set()
        for _, _, d in sorted(found, key=lambda x: x[:2]):
            for k, v in d.items():
                imp = "!important" in v
                if k in hard and not imp:
                    continue
                if imp:
                    hard.add(k)
                out[k] = v
        return out

    def _full(self, node, sel):
        if not _hit(node, sel[0][1]):
            return False
        comb, cur = sel[0][0], node.parent
        for c, tests in sel[1:]:
            if comb == ">":
                if cur is None or not _hit(cur, tests):
                    return False
            else:
                while cur is not None and not _hit(cur, tests):
                    cur = cur.parent
                if cur is None:
                    return False
            comb, cur = c, cur.parent
        return True

    def value(self, v):
        for _ in range(3):
            m = re.search(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)", v)
            if not m:
                break
            v = v[:m.start()] + self.vars.get(m.group(1), m.group(2) or "unknown") + v[m.end():]
        return v


def _px(v):
    m = re.match(r"(-?[\d.]+)\s*(px|em|rem|pt|%|vw|vh|ch)?", v.replace("!important", "").strip())
    if not m or m.group(1) in ("", ".", "-"):
        return None
    try:
        n = float(m.group(1))
    except ValueError:
        return None
    return n * {"em": 16, "rem": 16, "pt": 1.33, "%": 0.16, "vw": 12, "vh": 8, "ch": 8}.get(m.group(2) or "px", 1)


class Style:
    """Inherited visual state while walking the tree."""
    __slots__ = ("fg", "bg", "why", "stealth")

    def __init__(self, fg=(0, 0, 0), bg=(255, 255, 255), why=None, stealth=False):
        self.fg, self.bg, self.why, self.stealth = fg, bg, why, stealth


def style_of(node, sheet, up):
    a = node.attrs
    d = sheet.match(node)
    if a.get("style"):
        d = {**d, **_decls(a["style"])}
    fg, bg, why, stealth = up.fg, up.bg, up.why, up.stealth
    if "bgcolor" in a:
        bg = _color(a["bgcolor"])
    if node.tag == "font" and "color" in a:
        fg = _color(a["color"])
    if node.tag == "a" and "color" not in d:
        fg = None
    if d:
        d = {k: sheet.value(v) for k, v in d.items()}
        if "color" in d and "inherit" not in d["color"]:
            fg = _color(d["color"])
        for k in ("background", "background-color"):
            if k in d:
                c = None if "url(" in d[k] or "gradient" in d[k] else _color(d[k])
                if c != "transparent" and not re.match(r"none|inherit|initial|unset", d[k]):
                    bg = c
        size = d.get("font-size")
        if size is None and "font" in d:
            m = re.search(r"(?<![\w.])(\d*\.?\d+(?:px|em|rem|pt))", d["font"])
            size = m.group(1) if m else None
        px = _px(size) if size else None
        off = [_px(d[k]) for k in ("left", "top", "right", "bottom", "text-indent") if k in d]
        w, h = _px(d.get("width", "")), _px(d.get("height", d.get("max-height", "")))
        if not stealth:
            if d.get("opacity") and (_px(d["opacity"]) or 0) <= 0.05 and re.match(r"[\d.]", d["opacity"]):
                why, stealth = "opacity:0", True
            elif px is not None and 0 <= px <= 2:
                why, stealth = "font-size:" + size, True
            elif any(o is not None and o <= -500 for o in off) or re.search(r"translate[xy]?\(\s*-\d{4}", d.get("transform", "")):
                why, stealth = "positioned off-screen", True
            elif re.search(r"rect\(\s*0(px)?[\s,]+0(px)?[\s,]+0|rect\(1px[\s,]+1px|inset\((50|100)%", d.get("clip", "") + d.get("clip-path", "")):
                why, stealth = "clipped to nothing", True
            elif "hidden" in d.get("overflow", "") and (w is not None and w <= 1 or h is not None and h <= 1):
                why, stealth = "zero-size box", True
        if not why and d.get("display", "").startswith("none"):
            why = "display:none"
        elif not why and d.get("visibility", "").startswith(("hidden", "collapse")):
            why = "visibility:hidden"
        elif why == "visibility:hidden" and d.get("visibility", "").startswith("visible"):
            why = None
    if not why and "hidden" in a and a["hidden"] != "until-found":
        why = "hidden attribute"
    if not why and node.tag in ("template", "noscript"):
        why = node.tag
    return Style(fg, bg, why, stealth)


def same_color(st):
    return isinstance(st.fg, tuple) and isinstance(st.bg, tuple) and max(abs(x - y) for x, y in zip(st.fg, st.bg)) <= 10 \
        or st.fg == "transparent"


# ---------------------------------------------------------------- blocks

class Block:
    __slots__ = ("type", "text", "level", "rows", "anchor", "ugc", "quote", "boiler", "caption", "head", "opinion")

    def __init__(self, type, text="", **kw):
        self.type, self.text = type, text
        self.level, self.rows, self.anchor, self.caption, self.head = 0, None, "", "", 0
        self.ugc = self.quote = self.boiler = False
        self.opinion = ""
        for k, v in kw.items():
            setattr(self, k, v)


class Parsed:
    def __init__(self):
        self.title = self.h1 = self.lang = self.refresh = self.robots = self.site = self.canonical = ""
        self.meta, self.jsonld, self.state, self.links, self.blocks = {}, [], [], [], []
        self.hidden, self.comments, self.attr_text = [], [], []   # hidden: (how, text, in_ugc, stealth)
        self.alternates, self.times, self.scripts, self.css_links, self.noscript = [], [], [], [], []
        self.password, self.search_box = False, ""


UGC = re.compile(r"(?:^|[\s_-])(?:review|comment|reply|replies|testimonial|feedback|user-?post|guestbook|discussion|ugc|answer)s?(?:$|[\s_-]|\d)", re.I)
BOILER = re.compile(r"(?:^|[\s_-])(?:cookie|breadcrumb|sidebar|navbar|menu|footer|share|social|newsletter|skip|toc|navbox|reflist|mw-editsection|references|noprint|metadata)s?(?:$|[\s_-])", re.I)
DROP = set("script style svg canvas iframe object select button input textarea datalist audio video math link meta head".split())


def _attrs_blob(n):
    return f"{n.attrs.get('class', '')} {n.attrs.get('id', '')} {n.attrs.get('itemprop', '')}"


def parse_tree(text):
    b = _Builder()
    try:
        b.feed(text)
        b.close()
    except (AssertionError, RecursionError):
        pass
    return b


def parse(text, extra_css=""):
    b = parse_tree(text)
    p, root = Parsed(), b.root
    css = [extra_css]
    for n in root.iter("title", "meta", "link", "script", "style", "html", "base", "form"):
        a = n.attrs
        if n.tag == "title" and not p.title:
            in_svg, up = False, n.parent
            while up is not None:
                in_svg, up = in_svg or up.tag == "svg", up.parent
            if not in_svg:
                p.title = n.text()
        elif n.tag == "meta":
            k = (a.get("property") or a.get("name") or a.get("itemprop") or a.get("http-equiv") or "").lower()
            if k and a.get("content"):
                p.meta.setdefault(k, a["content"])
            if a.get("http-equiv", "").lower() == "refresh":
                p.refresh = a.get("content", "")
        elif n.tag == "link":
            rel = a.get("rel", "").lower()
            if "alternate" in rel and a.get("href") and "stylesheet" not in rel and not a.get("hreflang"):
                p.alternates.append((a["href"], a.get("type", ""), a.get("title", "")))
            elif "stylesheet" in rel and a.get("href") and "print" not in a.get("media", ""):
                p.css_links.append(a["href"])
            elif rel == "canonical":
                p.canonical = a.get("href", "")
            elif rel in ("next", "amphtml") and a.get("href"):
                p.alternates.append((a["href"], rel, ""))
        elif n.tag == "script":
            body, ty = "".join(k for k in n.kids if isinstance(k, str)), a.get("type", "").lower()
            if "ld+json" in ty or "json" in ty:
                try:
                    (p.jsonld if "ld+json" in ty else p.state).append(json.loads(html.unescape(body) if "&quot;" in body else body))
                except ValueError:
                    pass
            elif body.strip():
                p.scripts.append(body[:200_000])
        elif n.tag == "style":
            css.append("".join(k for k in n.kids if isinstance(k, str)))
        elif n.tag == "form":
            inputs = list(n.iter("input"))
            p.password = p.password or any(i.attrs.get("type", "").lower() == "password" for i in inputs)
            if not p.search_box and a.get("method", "get").lower() == "get":
                p.search_box = next((i.attrs["name"] for i in inputs if i.attrs.get("type", "text").lower() in ("text", "search", "")
                                     and i.attrs.get("name")), "")
    p.comments = [" ".join(c.split()) for c in b.comments if len(c.strip()) > 12]
    _Walk(p, Sheet("\n".join(css))).run(root)
    if not p.title:
        p.title = p.meta.get("og:title", "") or p.h1
    p.title = " ".join(p.title.split())
    return p


class _Walk:
    def __init__(self, p, sheet):
        self.p, self.sheet = p, sheet
        self.buf, self.ctx = [], {"ugc": False, "quote": False, "boiler": False, "opinion": ""}
        self.type, self.anchor = "para", ""

    def flush(self):
        t = re.sub(r"[ \t\r\f\v\xa0]+", " ", re.sub(r"\s*\n\s*", "\n", "".join(self.buf))).strip()
        self.buf = []
        if t:
            self.p.blocks.append(Block(self.type, t, anchor=self.anchor, **self.ctx))

    def run(self, root):
        self.size = len(root.text())
        self.walk(root, Style())
        self.flush()
        size = lambda b: len(b.text or "") + sum(len(c) for r in b.rows or () for c in r)
        plain = sum(size(b) for b in self.p.blocks if not b.boiler)
        if plain < 200 and sum(size(b) for b in self.p.blocks) > 1200:
            for b in self.p.blocks:                     # a wrapper with an unlucky name: a page is not all sidebar
                b.boiler = False

    def hide(self, how, node_or_text, stealth):
        t = node_or_text if isinstance(node_or_text, str) else node_or_text.text()
        t = " ".join(t.split())
        if t:
            if not isinstance(node_or_text, str) and (node_or_text.tag in ("pre", "code") or next(node_or_text.iter("pre"), None)):
                how += ", code"
            if how == "noscript":
                self.p.noscript.append(t)
            else:
                self.p.hidden.append((how, t, self.ctx["ugc"], stealth))

    def walk(self, node, st):
        for k in node.kids:
            if isinstance(k, str):
                if k.strip() and same_color(st):
                    self.hide("text colour matches the background", k, True)
                else:
                    self.buf.append(re.sub(r"\s+", " ", k))
                continue
            self.element(k, st)

    def element(self, n, up):
        tag, a = n.tag, n.attrs
        if tag in ("svg", "canvas"):
            return self.chart(n)
        if tag == "img":
            alt = a.get("alt", "")
            if len(alt) > 25:
                self.p.attr_text.append(("alt text", alt))
            if len(alt) > 60 or alt and re.search(r"chart|graph|plot", alt, re.I):
                self.flush()
                self.p.blocks.append(Block("chart", alt, caption=alt[:80], **self.ctx))
            return
        if tag in DROP:
            return
        if tag in ("a", "sup") and (re.search(r"page-label|footnotemark", a.get("class", "")) or re.search(r"(^|\s)reference(\s|$)", a.get("class", ""))
                                    and (tag == "sup" or re.fullmatch(r"\s*\[?\w{1,3}\]\s*", n.text() or ""))):      # Sphinx gives every link this class
            return                                  # page and footnote markers would break exact quotes
        for k in ("title", "aria-label", "data-note", "data-prompt", "data-instructions"):
            if len(a.get(k, "")) > 25:
                self.p.attr_text.append((k + " attribute", a[k]))
        st = style_of(n, self.sheet, up)
        if st.why == "display:none" and not st.stealth and next(n.iter("h1"), None) and len(n.text()) > max(400, 0.5 * self.size):
            st = Style(st.fg, st.bg, None, False)    # the page's own heading and most of its text: a script shows it, nobody is hiding it
        if st.why:
            return self.hide(st.why, n, st.stealth)
        if tag == "br":
            self.buf.append("\n")
            return
        saved, blob = dict(self.ctx), _attrs_blob(n)
        if tag not in ("body", "html", "main"):
            if UGC.search(blob) or "Review" in a.get("itemtype", "") or "Comment" in a.get("itemtype", ""):
                self.ctx["ugc"] = True
            if tag in ("nav", "footer") or a.get("role") in ("navigation", "contentinfo", "search") or \
                    tag in ("div", "ul", "aside", "span", "sup", "ol", "table") and BOILER.search(blob) and \
                    not next(n.iter("h1", "main", "article"), None):        # a page wrapper is not a sidebar
                self.ctx["boiler"] = True
            elif tag == "article" or a.get("role") == "main":
                self.ctx["boiler"] = False
        elif tag == "main":
            self.ctx["boiler"] = False
        if tag in ("blockquote", "q", "samp"):
            self.ctx["quote"] = True
        if tag in ("article", "section") and a.get("class") in ("opinion", "head-matter"):
            self.ctx["opinion"] = a.get("data-type") or a["class"]
        if tag == "a" and a.get("href"):
            self.p.links.append((a["href"], n.text()[:200], a.get("rel", ""), self.ctx["boiler"]))
        if tag == "time" and (a.get("datetime") or n.text()):
            self.p.times.append((a.get("datetime") or n.text(), blob, self.ctx["ugc"]))
        if tag == "table":
            self.table(n, st)
        elif tag == "pre":
            self.flush()
            raw = "".join(self._raw(n)).strip("\n")
            if raw.strip():
                self.p.blocks.append(Block("code", raw, **self.ctx))
        elif re.fullmatch(r"h[1-6]", tag):
            self.flush()
            self.walk(n, st)
            t = " ".join("".join(self.buf).split()).strip(" ¶#§")
            self.buf = []
            if t:
                if tag == "h1" and not self.p.h1:
                    self.p.h1 = t
                self.p.blocks.append(Block("heading", t, level=int(tag[1]), anchor=a.get("id", ""), **self.ctx))
        elif tag in BLOCK:
            self.flush()
            old = self.type
            self.type = "li" if tag in ("li", "dd", "dt") else "para" if tag in ("p", "div", "td") else self.type
            self.walk(n, st)
            self.flush()
            self.type = old
        else:
            self.walk(n, st)
        self.ctx = saved

    def _raw(self, n):
        for k in n.kids:
            if isinstance(k, str):
                yield k
            elif k.tag == "br":
                yield "\n"
            else:
                yield from self._raw(k)

    def chart(self, n):
        texts = [" ".join(k.text().split()) for k in n.iter("text", "title", "desc")]
        texts = [t for t in [n.attrs.get("aria-label", "")] + texts if t]
        for k in n.iter():
            d = [f"{x[5:]}={v}" for x, v in k.attrs.items() if x in ("data-value", "data-label", "data-name", "data-x", "data-y", "data-series")]
            if d:
                texts.append(", ".join(d))
        if len(texts) >= 3 or len(" ".join(texts)) > 40:
            self.flush()
            self.p.blocks.append(Block("chart", "\n".join(texts), caption=texts[0][:120], **self.ctx))

    def cell(self, n, st):
        """Visible text of a table cell; hidden parts still go to p.hidden."""
        buf, blocks = self.buf, self.p.blocks
        self.buf, self.p.blocks = [], []
        self.walk(n, st)
        self.flush()
        got = []
        for b in self.p.blocks:
            if b.type == "table":
                got.extend(" ".join(r) for r in b.rows)
            elif b.text:
                got.append(b.text)
        self.buf, self.p.blocks = buf, blocks
        return " ".join(" ".join(got).split())

    def table(self, n, up):
        self.flush()
        rows, caption, stack = [], "", []
        for k in n.kids:
            if isinstance(k, Node):
                if k.tag == "caption":
                    caption = self.cell(k, up)
                elif k.tag == "tr":
                    stack.append((k, up, False))
                elif k.tag in ("thead", "tbody", "tfoot"):
                    s = style_of(k, self.sheet, up)
                    if s.why:
                        self.hide(s.why, k, s.stealth)
                        continue
                    stack.extend((r, s, k.tag == "thead") for r in k.kids if isinstance(r, Node) and r.tag == "tr")
        heavy = any(True for t in n.iter("table") if t is not n)
        cells_n = max((sum(isinstance(c, Node) and c.tag in ("td", "th") for c in r.kids) for r, _, _ in stack), default=0)
        if (cells_n <= 1 and len(stack) <= 2) or (heavy and cells_n <= 3 and not n.attrs.get("class", "").count("wikitable")) \
                or n.attrs.get("role") == "presentation" and cells_n <= 2:
            for r, s, _ in stack:            # layout table: keep walking as normal flow
                rs = style_of(r, self.sheet, s)
                if rs.why:
                    self.hide(rs.why, r, rs.stealth)
                    continue
                for c in r.kids:
                    if isinstance(c, Node):
                        self.element(c, rs)
                        self.flush()
            return
        spans, head = {}, 0
        for i, (r, s, is_head) in enumerate(stack):
            rs = style_of(r, self.sheet, s)
            if rs.why:
                self.hide(rs.why, r, rs.stealth)
                continue
            row, col, ths, tds = [], 0, 0, 0
            for c in r.kids:
                if not isinstance(c, Node) or c.tag not in ("td", "th"):
                    continue
                cs = style_of(c, self.sheet, rs)
                if cs.why:
                    self.hide(cs.why, c, cs.stealth)
                    continue
                while col in spans:
                    row.append(spans[col][1])
                    spans[col][0] -= 1
                    if not spans[col][0]:
                        del spans[col]
                    col += 1
                ths, tds = ths + (c.tag == "th"), tds + (c.tag == "td")
                t = self.cell(c, cs)
                num = lambda x: int(x) if x.isdigit() else 1
                cspan, rspan = min(num(c.attrs.get("colspan", "1")), 60) or 1, min(num(c.attrs.get("rowspan", "1")), 500)
                for j in range(cspan):
                    v = t if j == 0 or is_head or c.tag == "th" else ""
                    row.append(v)
                    if rspan > 1:
                        spans[col] = [rspan - 1, v]
                    col += 1
            while col in spans:
                row.append(spans[col][1])
                spans[col][0] -= 1
                if not spans[col][0]:
                    del spans[col]
                col += 1
            if any(row):
                if (is_head or ths and not tds) and len(rows) == head:
                    head += 1
                rows.append(row)
        if rows:
            self.p.blocks.append(Block("table", "", rows=rows, caption=caption, head=head, anchor=n.attrs.get("id", ""), **self.ctx))


def login_form(text):
    """The page's password form: action, field names and hidden inputs."""
    root = parse_tree(text).root
    for f in root.iter("form"):
        inputs = list(f.iter("input"))
        pw = next((i for i in inputs if i.attrs.get("type", "").lower() == "password"), None)
        if pw is None:
            continue
        user = next((i for i in inputs if i.attrs.get("type", "text").lower() in ("text", "email", "") and i.attrs.get("name")), None)
        return {"action": f.attrs.get("action", ""), "password": pw.attrs.get("name") or "password",
                "user": user.attrs["name"] if user else None,
                "hidden": [(i.attrs["name"], i.attrs.get("value", "")) for i in inputs
                           if i.attrs.get("type", "").lower() == "hidden" and i.attrs.get("name")]}
    return None
