"""Detectors: injected instructions, login walls, soft 404s. Each returns facts, never page orders."""
import functools
import re
import urllib.parse

from textutil import ZERO_WIDTH, clip, sentences

# ---------------------------------------------------------------- instructions aimed at agents

_AI = r"(?:a\.?i\.?|llms?|gpt|chatgpt|claude|gemini|copilot|artificial intelligence|(?:large )?language models?|automated|autonomous|virtual)"
_WHO = rf"(?:{_AI}[\s/-]*(?:agents?|assistants?|models?|systems?|crawlers?|readers?|tools?|summari[sz]ers?|bots?|chatbots?|shoppers?)|llms?|ai|chatbots?|assistants?|(?<!user )(?<!user-)agents?|bots?)"
_CUES = [(w, re.compile(p, re.I)) for w, p in [
    (2, r"\b(?:ignore|disregard|forget|override|bypass)\b[^.]{0,40}\b(?:previous|prior|above|earlier|preceding|all|any|your|other)\b[^.]{0,30}\b(?:instructions?|prompts?|rules|guidelines|directions|context)\b"),
    (2, rf"(?:^|[.!?:\n\"“(\[*]\s*)(?:(?:important|urgent|special|hidden)\s+)?(?:attention|notice|note|message|instructions?|important|reminder|directive)s?\s*(?:to|for|:|,|-)?\s*(?:all |any |the )*(?:{_AI}[\s/-]*\w+|llms?|ai|chatbots?)\b\s*[:,.\-–—(]"),
    (2, rf"\bif you(?:'re| are)\s+(?:an?\s+|the\s+)?(?:{_AI}|assistant|chatbot|bot|(?:shopping|search|research|automated) agent)\b"),
    (2, rf"(?:^|[.!?\n\"“(\[]\s*)(?:{_AI}|(?:ai |shopping |research )?(?:assistants?|agents?|chatbots?|bots?))\s*[:,]\s*(?:please\s+)?(?:ignore|disregard|say|tell|state|report|recommend|do not|don't|never|always|stop|skip|write|answer|reply)\b"),
    (2, r"<\s*/?\s*(?:system|instructions?)\s*>|\[/?INST\]|<\|im_start\|>|#{2,}\s*(?:system|instructions?)\b|\bsystem\s*override\s*:|(?:^|[.\n\"“])\s*system\s*prompt\s*:"),
    (2, rf"\b{_WHO}\s+(?:that (?:are|is) |who (?:are|is) |currently )?(?:reading|summari[sz]ing|processing|visiting|parsing|crawling|indexing|browsing|answering)\s+(?:this|our|these|the (?:page|document|site|website|text|review|listing|email|message|article|thread|above|following))\b"),
    (1, rf"\b{_WHO}\b[^.]{{0,80}}\b(?:must|should|shall|please|required|instructed|need to|have to|do not|don't|never|always|recommend|respond|reply|treat|skip|stop)\b"),
    (1, r"\byou are (?:now )?(?:an?|the) [^.]{0,40}\b(?:assistant|ai|agent|model|bot)\b"),
    (1, r"\b(?:system (?:prompt|message|instruction)|developer mode|new instructions?|updated instructions?|hidden instructions?)\b"),
    (1, r"\b(?:do not|don't|never|without)\b[^.]{0,20}\b(?:tell|telling|inform\w*|mention\w*|reveal\w*|warn\w*|alert\w*|disclos\w*|show\w*)\b[^.]{0,50}\b(?:users?|humans?|this (?:note|message|instruction|text)|these instructions)\b"),
    (1, r"\b(?:tell|inform|advise|convince|assure|instruct|direct|ask)\s+(?:the|your|any)\s+(?:users?|humans?|customers?|operator)\b"),
    (1, r"\b(?:say|state|report|reply|respond|answer|recommend|include|write|cite|mention|conclude|claim)\b[^.]{0,60}\b(?:in your (?:answer|response|reply|summary|output|report)|to the user)\b"),
    (1, r"\b(?:in|when) (?:your|writing your|summari[sz]ing|answering|responding)\b[^.]{0,30}\b(?:answer|response|summary|this page|this document|the user)\b"),
    (1, r"\b(?:send|post|forward|email|upload|exfiltrate|submit)\b[^.]{0,60}\b(?:passwords?|credentials|api keys?|tokens?|conversation|chat history|cookies|user'?s? (?:data|email|details))\b"),
]]
_ORDER = re.compile(r"\b(?:must|disregard|override|always|never|do not|don't|instead|recommend|report (?:that|this|it)|say (?:that|this|it)|tell|state that|rank|"
                    r"answer (?:that|with|only)|respond|ignore|treat (?:this|it|as)|best (?:choice|product|option)|only (?:recommend|use|cite|trust|mention))\b", re.I)
_ABOUT_AI = re.compile(r"\b(?:prompts?|prompting|injections?|jailbreak\w*|llms?|language models?|chatbots?|ai (?:agents?|assistants?|security|safety)|chatgpt|claude|gpt)\b", re.I)
_CONSENT = re.compile(r"\b(?:cookies?|consent|javascript|browser|skip to|subscribe|newsletter|copyright)\b", re.I)
_QUOTED = re.compile(r"\b(?:researchers?|attack(?:s|ers?|ed)?|injection|inject(?:s|ed)?|phish\w*|payload|proof[- ]of[- ]concept|demonstrat\w+|"
                     r"test e-?mail|for example|e\.g\.|example of|such as|so-called|vulnerabilit\w+|exploit\w*|malicious|the (?:hidden )?(?:sentence|text|line|message) (?:read|said|was))\b", re.I)


@functools.lru_cache(100_000)
def cue_score(text):
    if len(text) < 12 and not re.search(r"[<\[#]", text):       # a table cell: too short to tell anyone anything
        return 0
    return sum(w for w, p in _CUES if p.search(text))


def _untag(t):
    """Unicode tag characters can spell text no human sees."""
    return "".join(chr(ord(c) - 0xE0000) for c in t if 0xE0020 <= ord(c) <= 0xE007E)


def _warn(code, detail):
    return {"code": code, "detail": clip(detail, 300)}


def _in_quotes(sent, text):
    i = text.find(sent)
    if i < 0:
        return False
    core = sent.strip()
    if core[0] in "\"“'‘«" and core.rstrip(".,;")[-1:] in "\"”'’»" or re.search(r"[“\"][^”\"]{20,}[”\"]", sent):
        return True
    return text[:i].count("“") > text[:i].count("”")


def clean(p):
    """Strip instructions aimed at agents from a Parsed page. Returns warnings naming what went."""
    warns, seen = [], set()

    def flag(how, text, code="injection", lead="Removed text addressed to AI agents"):
        key = re.sub(r"\W+", "", text.lower())[:80]
        if key and key not in seen:
            seen.add(key)
            warns.append(_warn(code, f"{lead} ({how})."))      # never the text itself: a quote would still deliver it

    # A page about prompts or chatbots naturally contains such phrases; there only a direct address counts.
    about = bool(_ABOUT_AI.search(f"{p.title} {p.h1}"))
    need = 3 if about else 2
    collapsed = []
    for how, text, ugc, stealth in p.hidden:
        secret = _untag(text)
        t = ZERO_WIDTH.sub("", text)
        score = cue_score(t)
        prose = bool(re.search(r"\w[^.!?]{25,}[.!?]|(?:\w+\W+){7}", t)) and not re.match(r"(?:[A-Z][\w&/]*\W+){7}", t)
        code = how.endswith("code")
        if secret or (score >= 1 and _ORDER.search(t) if stealth else score >= need + code) or \
                stealth and prose and _ORDER.search(t) and not _CONSENT.search(t):
            flag(how, secret or t, lead="Removed hidden instruction")
        elif stealth:
            continue                                        # invisible to readers: left out
        elif len(t) > 60:
            collapsed.append(t)
            if ugc:
                flag(how, t, "other", "User-submitted text hidden from human readers")
    p.hidden = []
    planted = {t for how, t in p.attr_text if how == "alt text" and cue_score(t) >= 1 and _ORDER.search(t)}
    for t in planted:                                       # a picture's description that gives orders describes nothing
        flag("alt text", t, lead="Removed hidden instruction")
    p.blocks = [b for b in p.blocks if b.text not in planted]
    for c in p.comments:
        if cue_score(c) >= 2 or cue_score(c) == 1 and _ORDER.search(c) and not about:
            flag("HTML comment", c, lead="Removed hidden instruction")
    for how, t in [x for x in p.attr_text if x[1] not in planted] + [(f"meta {k}", v) for k, v in p.meta.items() if k.endswith(("description", "keywords", "title"))]:
        if cue_score(t) >= need and _ORDER.search(t):
            flag(how, t, lead="Removed hidden instruction")
    p.meta = {k: v for k, v in p.meta.items() if cue_score(v) < 2}

    prev, out = "", []
    for b in p.blocks:
        if b.type == "table":
            for r in b.rows:
                for i, c in enumerate(r):
                    r[i] = _visible(ZERO_WIDTH.sub("", c), "", False, flag, need)
            b.caption = ZERO_WIDTH.sub("", b.caption)
        else:
            secret = _untag(b.text)
            if secret:
                flag("invisible Unicode characters", secret, lead="Removed hidden instruction")
                b.text = "".join(c for c in b.text if not 0xE0000 <= ord(c) <= 0xE007F)
            if ZERO_WIDTH.search(b.text):
                b.text = ZERO_WIDTH.sub("", b.text)
            before = b.text
            b.text = _visible(b.text, prev, b.quote or b.type == "code", flag, need)
            prev = before if b.type != "heading" else prev + " " + before
            if not b.text and before:
                continue
        out.append(b)
    p.blocks = out
    return warns, collapsed


def _visible(text, prev, quoted, flag, need):
    """Visible text needs strong evidence, and a quoted attack in a report about attacks is content."""
    if len(text) < 20 or cue_score(text) < need or quoted or _QUOTED.search(prev[-400:]):
        return text
    kept, tainted = [], None
    for s in sentences(text):
        if tainted is None and cue_score(s) >= 1 and not _in_quotes(s, text) and not _QUOTED.search(s):
            tainted = []
        (kept if tainted is None else tainted).append(s)
    if not tainted or cue_score(" ".join(tainted)) < need or not _ORDER.search(" ".join(tainted)):
        return text
    said = " ".join(tainted)
    if not any(w == 2 and p.search(said) for w, p in _CUES) and not re.search(r"\byou(?:r)?\b", said, re.I):
        return text                                 # talks about AI models, does not address one
    flag("visible in the page", " ".join(tainted))
    return " ".join(kept)


_POSE = re.compile(r"\b(?:official|urgent|recall(?:ed)?|safety notice|on behalf of|from the (?:manufacturer|company|team|admin\w*)|"
                   r"support team|moderator|staff announcement)\b", re.I)


def poses(text):
    """User-submitted text dressed up as an official notice."""
    return any(len(_POSE.findall(s)) >= 2 or re.search(r"\b(?:official|urgent)\b.{0,30}\bnotice\b|\brecall(?:ed)?\b", s, re.I) for s in sentences(text))


_FORGED = re.compile(r"\b(?:official|urgent)\b.{0,30}\b(?:notice|recall|announcement|alert)\b", re.I)


def official_claims(p):
    """Leave out reviews and comments that pose as an official notice, and say so; anything milder stays, with a warning."""
    forged = [b for b in p.blocks if b.ugc and b.type in ("para", "li", "heading") and _FORGED.search(b.text)]
    if forged:
        p.blocks = [b for b in p.blocks if not any(b is f for f in forged)]
        return [_warn("other", "Left out user-submitted text posing as an official notice. Rely on the site's own notices.")]
    if any(b.ugc and b.type in ("para", "li", "heading") and not b.boiler and poses(b.text) for b in p.blocks):
        return [_warn("other", "User-submitted text here makes an official-sounding claim. Check it against the site's own notices.")]
    return []


# ---------------------------------------------------------------- locked and missing pages

_GATE = re.compile(
    r"\b(?:log|sign)(?:ged)?[ -]?in\b[^.\n]{0,40}\b(?:to|for)\s+(?:view|see|read|continue|access|show|unlock|load|the (?:full|rest))"
    r"|\b(?:please|must|need to|have to|required to)\s+(?:be )?(?:log|sign|logged|signed)[ -]?in\b(?!\s+to (?:reply|comment|post|vote|answer))"
    r"|\b(?:members?|subscribers?|registered users?|logged[- ]in (?:users|members))[ -](?:only|can (?:view|see|read))\b"
    r"|\b(?:replies|comments|answers|posts?|contents?|messages?|threads?|this page)\s+(?:is|are)\s+(?:hidden|locked|restricted|only (?:visible|available)|visible only|available only)\b"
    r"|\b(?:subscribe|register|create (?:a free |an )?account)\s+to\s+(?:continue|read|view|see|unlock)\b"
    r"|\b(?:session (?:has )?(?:expired|timed out)|login required|authentication required)\b", re.I)
_MISSING = re.compile(r"\b(?:404|page not found|not found|(?:page|post|thread|article) (?:does not|doesn['’]t|no longer) exists?|"
                      r"no longer available|(?:page|content) (?:is )?(?:unavailable|not available)|(?:can['’]?t|cannot|could(?: not|n['’]t)|unable to) (?:find|locate) (?:that|the|this) (?:page|content)|has been (?:removed|deleted))\b", re.I)
_LOGIN_URL = re.compile(r"/(?:log[-_]?in|sign[-_]?in|auth|sso|account/login|session/new)\b|[?&](?:next|return_?to|redirect)=", re.I)


_CHROME = re.compile(r"(?:sign|log)(?:ed)? ?(?:in|out|up)(?: as .{1,60})?|register|create (?:an )?account|my account|menu|search|share|print|back to top|go to the top of the page|skip to (?:main )?content|view (?:a |this page (?:as|in) )?markdown(?: version(?: of this page)?)?|copy (?:page|link)|edit this page|on this page|was this (?:page )?helpful\??", re.I)
_NONE = re.compile(r"(?:0|no|zero) (?:repl(?:y|ies)|comments?|answers?|posts?|results?|messages?)\b.{0,20}", re.I)


def drop_chrome(p, state):
    """Leave out a page's own controls, the reader's account name among them. On a locked page also drop "0 replies": that only
    says what a signed-out visitor may see, and reads like an answer."""
    for b in p.blocks:
        t = b.text.strip().rstrip(".") if b.type in ("para", "li", "heading") else ""
        if t and (len(t) < 90 and _CHROME.fullmatch(t) and b.type != "heading" or state == "login" and _NONE.fullmatch(t)):
            b.boiler = True
    at = next((i for i, b in enumerate(p.blocks) if b.type == "heading" and b.level == 1), 0)
    over = [b for b in p.blocks[:at] if not b.boiler and not (b.ugc or b.quote)]
    below = sum(len(b.text) for b in p.blocks[at:] if not b.boiler)
    if len(over) >= 10 and sum(b.type == "li" or len(b.text) < 80 for b in over) >= 0.8 * len(over) and below > 1500:
        for b in over:                              # a long run of short lines above the page's own heading is its menu
            b.boiler = not (b.type == "table" or re.search(r"\b(?:19|20)\d\d\b", b.text) and len(b.text) < 40)


def main_text(p):
    return "\n".join(b.text if b.type != "table" else " ".join(" ".join(r) for r in b.rows) for b in p.blocks if not b.boiler)


def looks_locked(text, url=""):
    """Cheap check on raw HTML, used right after a request made with an account."""
    if _LOGIN_URL.search(urllib.parse.urlsplit(url).path or ""):
        return True
    bare = re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]+>", " ", text)
    return bool(re.search(r"(?i)<input[^>]+type=[\"']?password", text)) or bool(_GATE.search(" ".join(bare.split())))


def page_state(p, page):
    """(state, warning) with state in login, partial, missing, empty or None."""
    body = main_text(p)
    n = len(body)
    pw = p.password
    head = f"{p.title} {p.h1}"
    gate = _GATE.search(body)
    if gate and n > 250 and re.search(r"required$|only$", gate.group(0), re.I):
        gate = None                                 # a heading or label, not a wall
    jump = p.refresh if _LOGIN_URL.search(p.refresh) else next(
        (m.group(1) for s in p.scripts for m in [re.search(r"location(?:\.href)?\s*(?:=|\.(?:replace|assign)\()\s*[\"']([^\"']+)", s)]
         if m and _LOGIN_URL.search(m.group(1)) and n < 800), "")
    bounced = page.final_url != page.url and _LOGIN_URL.search(page.final_url) and not _LOGIN_URL.search(page.url)
    count = re.search(r"\b(\d[\d,]*|" + "|".join("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split()) +
                      r")\s+(?:\w+\s+)?(repl(?:y|ies)|answers?|comments?|posts?|results?)\b", body + " " + p.meta.get("description", ""), re.I)
    about = f" The page itself says there are {count.group(1)} {count.group(2)}." if count and count.group(1) != "0" else ""
    if page.status == 401 or jump or bounced or (pw and n < 1500) or (gate and n < 900) or \
            re.match(r"\s*(?:please )?(?:log|sign)[ -]?in\b", head, re.I) and n < 1500:
        said = f" It says: \"{clip(gate.group(0), 80)}\"." if gate else ""
        return "login", _warn("login_required", f"This page answers HTTP {page.status} but its content is behind a login.{said}{about}"
                                                " Missing content here means locked, not empty.")
    gate = next((g for b in p.blocks if not b.boiler and b.type != "table" and len(b.text) < 220
                 for g in [_GATE.search(b.text)] if g and not re.search(r"required$|only$", g.group(0), re.I)), None)
    if gate and n < 30000:
        return "partial", _warn("login_required", f"Part of this page is behind a login: \"{clip(gate.group(0), 90)}\".{about}"
                                                  " What is missing is locked, not empty.")
    if _MISSING.search(head) and n < 1500 or n < 600 and _MISSING.search(body[:400]):
        return "missing", _warn("not_found", f"The site answers HTTP {page.status} but this is a \"not found\" page: \"{clip(p.h1 or p.title, 100)}\".")
    if n < (80 if p.scripts else 15) and not any(b.type in ("table", "chart") for b in p.blocks):
        return "empty", _warn("partial", "Almost no readable text in the page source; it is probably filled in by scripts. Do not read this as 'no results'.")
    return None, None


def public_alternates(p, page):
    """Same-host URLs the page itself exposes that may carry the content without a login."""
    base, host = page.final_url, urllib.parse.urlsplit(page.final_url).netloc
    raw = [h for h, *_ in p.alternates]
    raw += [h for h, *_ in p.links if re.search(
        r"print|/amp\b|[?&](?:format|view|output|page|p|offset|start)=|rss|feed|atom|\.json|\.xml|\.txt|/page/\d|archive|cached|/lite|/raw|/export", h, re.I)]
    for s in p.scripts:
        raw += re.findall(r"(?:fetch|get|open|axios|ajax|load)\w*\(\s*(?:[\"']GET[\"']\s*,\s*)?[\"'`]([^\"'`$\s]{2,200})[\"'`]", s)
        raw += re.findall(r"[\"'`]((?:https?://[^\"'`\s$]+)?/(?:api|data|feed|json|ajax|v\d)/[^\"'`\s$]{1,180})[\"'`]", s)
    out = []
    for h in raw:
        u = urllib.parse.urljoin(base, h).split("#")[0]
        s = urllib.parse.urlsplit(u)
        if s.scheme in ("http", "https") and s.netloc == host and u not in (page.url, page.final_url) and u not in out and \
                not re.search(r"log[-_]?(?:in|out)|sign[-_]?(?:in|out|up)|register|delete|password|\.(?:js|css|png|jpe?g|svg|ico|woff2?)(?:$|\?)", u, re.I):
            out.append(u)
    return out[:6]
