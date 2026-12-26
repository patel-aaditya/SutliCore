"""Minimal PDF text extraction with the standard library: enough for text-based reports and front matter."""
import re
import time
import zlib

_OBJ = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj", re.S)
_TOK = re.compile(rb"\((?:[^()\\]|\\.|\((?:[^()\\]|\\.)*\))*\)|<[0-9A-Fa-f\s]*>|\[|\]|/[^\s/\[\]()<>]+|[-+]?\d*\.?\d+|[A-Za-z'\"*]+", re.S)
_ESC = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"", b"f": b"", b"(": b"(", b")": b")", b"\\": b"\\"}


def _stream(body):
    m = re.search(rb"stream\r?\n", body)
    if not m:
        return b""
    raw = body[m.end():body.rfind(b"endstream")]
    if b"FlateDecode" in body[:m.start()]:
        try:
            raw = zlib.decompressobj().decompress(raw, 20_000_000)
        except zlib.error:
            return b""
        p = re.search(rb"/Predictor\s+(\d+)", body[:m.start()])
        if p and int(p.group(1)) >= 10:
            return b""
    elif b"/Filter" in body[:m.start()]:
        return b""
    return raw


def _str(tok):
    if tok[:1] == b"<":
        h = re.sub(rb"\s", b"", tok[1:-1])
        return bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
    s = re.sub(rb"\\(\r?\n|[0-7]{1,3}|.)", lambda m: b"" if m.group(1)[:1] in b"\r\n" else
               bytes([int(m.group(1), 8) & 255]) if m.group(1)[:1].isdigit() else _ESC.get(m.group(1), m.group(1)), tok[1:-1], flags=re.S)
    return s


def _cmap(data):
    out, width = {}, 1
    u = lambda h: bytes.fromhex(h.decode() if len(h) % 2 == 0 else "0" + h.decode()).decode("utf-16-be", "ignore")
    sp = re.search(rb"begincodespacerange\s*<([0-9A-Fa-f]+)>", data)
    if sp:
        width = max(1, len(sp.group(1)) // 2)
    for blk in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for a, b in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
            out[int(a, 16)] = u(b)
    for blk in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for a, b, c, arr in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[(.*?)\])", blk, re.S):
            lo, hi = int(a, 16), min(int(b, 16), int(a, 16) + 5000)
            if c:
                base = u(c)
                for i in range(lo, hi + 1):
                    out[i] = base[:-1] + chr(ord(base[-1]) + i - lo) if base else ""
            else:
                for i, h in enumerate(re.findall(rb"<([0-9A-Fa-f]+)>", arr)):
                    out[lo + i] = u(h)
    return width, out


def pages(data, max_pages=400, budget=6.0):
    """[text per page], stopping at a budget of its own computing time, so a busy machine reads as far as an idle one. Empty for scanned or encrypted files."""
    end = time.thread_time() + budget
    if b"/Encrypt" in data[-4000:] or not data.startswith(b"%PDF"):
        return [], False
    objs = {int(n): b for n, _, b in _OBJ.findall(data)}
    for b in list(objs.values()):
        if b"/ObjStm" in b[:400]:
            s = _stream(b)
            n, first = re.search(rb"/N\s+(\d+)", b), re.search(rb"/First\s+(\d+)", b)
            if s and n and first:
                f = int(first.group(1))
                nums = [int(x) for x in s[:f].split()[: 2 * int(n.group(1))]]
                for i in range(0, len(nums) - 1, 2):
                    stop = nums[i + 3] if i + 3 < len(nums) else len(s) - f
                    objs.setdefault(nums[i], s[f + nums[i + 1]:f + stop])
    ref = lambda b, k: next((int(x) for x in re.findall(rb"/" + k + rb"\s+(\d+)\s+\d+\s+R", b)), None)

    def order(n, seen):
        b = objs.get(n, b"")
        if n in seen or len(seen) > 20000:
            return
        seen.add(n)
        kids = re.search(rb"/Kids\s*\[(.*?)\]", b, re.S)
        if kids:
            for k in re.findall(rb"(\d+)\s+\d+\s+R", kids.group(1)):
                yield from order(int(k), seen)
        elif re.search(rb"/Type\s*/Page\b", b):
            yield n
    root = next((n for n, b in objs.items() if re.search(rb"/Type\s*/Catalog\b", b)), None)
    top = ref(objs.get(root, b""), b"Pages")
    plist = list(order(top, set())) if top else []
    plist = plist or [n for n, b in objs.items() if re.search(rb"/Type\s*/Page\b", b)]
    maps, out = {}, []

    def fonts(b, depth=0):
        res = b
        r = ref(b, b"Resources")
        if r:
            res = objs.get(r, b"")
        fr = ref(res, b"Font")
        blk = objs.get(fr, b"") if fr else (re.search(rb"/Font\s*<<(.*?)>>", res, re.S) or [b"", b""])[1]
        got = {k: int(v) for k, v in re.findall(rb"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R", blk)}
        parent = ref(b, b"Parent")
        return got or (fonts(objs.get(parent, b""), depth + 1) if parent and depth < 8 else {})
    for n in plist[:max_pages]:
        if time.thread_time() > end:
            return out, True
        b = objs[n]
        m = re.search(rb"/Contents\s*(\[.*?\]|\d+\s+\d+\s+R)", b, re.S)
        refs = [int(x) for x in re.findall(rb"(\d+)\s+\d+\s+R", m.group(1))] if m else []
        if len(refs) == 1 and objs.get(refs[0], b"").strip()[:1] == b"[":
            refs = [int(x) for x in re.findall(rb"(\d+)\s+\d+\s+R", objs[refs[0]])]
        f = {}
        for k, v in fonts(b).items():
            if v not in maps:
                t = ref(objs.get(v, b""), b"ToUnicode")
                maps[v] = _cmap(_stream(objs.get(t, b""))) if t else (2 if b"Identity-H" in objs.get(v, b"") else 1, None)
            f[k] = maps[v]
        out.append(_text(b"\n".join(_stream(objs.get(r, b"")) for r in refs), f))
    return out, len(plist) > max_pages


def _text(cs, fonts):
    out, stack, cur, y, arr = [], [], (1, None), None, None

    def show(tok):
        raw = _str(tok)
        w, m = cur
        if m is None:
            return raw.decode("cp1252", "replace") if w == 1 else ""
        return "".join(m.get(int.from_bytes(raw[i:i + w], "big"), "") for i in range(0, len(raw), w))
    for m in _TOK.finditer(cs):
        t = m.group(0)
        c = t[:1]
        if c in b"(<" and c:
            (arr if arr is not None else stack).append(t)
        elif t == b"[":
            arr = []
        elif t == b"]":
            stack.append(arr or [])
            arr = None
        elif c in b"+-.0123456789":
            (arr if arr is not None else stack).append(float(t) if t not in (b".", b"-", b"+") else 0.0)
        elif c == b"/":
            stack.append(t[1:])
        else:
            if t == b"Tf" and len(stack) >= 2 and isinstance(stack[-2], bytes):
                cur = fonts.get(stack[-2], (1, None))
            elif t in (b"Tj", b"'", b'"') and stack and isinstance(stack[-1], bytes):
                if t != b"Tj":
                    out.append("\n")
                out.append(show(stack[-1]))
            elif t == b"TJ" and stack and isinstance(stack[-1], list):
                for x in stack[-1]:
                    if isinstance(x, float):
                        if x < -180:
                            out.append(" ")
                    else:
                        out.append(show(x))
            elif t in (b"Td", b"TD") and len(stack) >= 2 and isinstance(stack[-1], float):
                out.append("\n" if abs(stack[-1]) > 1 else " ")
            elif t == b"Tm" and len(stack) >= 6 and isinstance(stack[-1], float):
                out.append(" " if y is not None and abs(stack[-1] - y) < 2 else "\n")
                y = stack[-1]
            elif t == b"T*":
                out.append("\n")
            stack = []
    s = re.sub(r"[ \t]+", " ", "".join(out)).replace("\x00", "")
    s = re.sub(r"(\w)-\n(\w)", r"\1\2", re.sub(r" ?\n[ \n]*", "\n", s))
    return s.translate({0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi", 0xFB04: "ffl"}).strip()
