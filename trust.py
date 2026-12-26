"""Who is speaking and how good is the evidence: authority, first-hand tests, spam and duplication."""
import re
import urllib.parse

from textutil import tokens

_AFF = re.compile(r"[?&](?:tag|aff(?:iliate)?(?:_?id)?|ref|partner|a_aid|clickid|subid|irclickid)=|/(?:go|out|recommends|refer|aff(?:iliate)?)/|amzn\.to|awin1|shareasale|utm_medium=affiliate", re.I)
_DISCLOSE = re.compile(r"\b(?:affiliate (?:links?|commissions?|partners?)|earn (?:a |an )?(?:small )?commission|sponsored (?:post|content|by|placement)|paid (?:placement|partnership)|may receive compensation)\b", re.I)
_LIST = re.compile(r"\b(?:top|best)\s+(?:\d+|ten|five|seven)\b|^\s*\d+\s+(?:best|top|great|amazing)\b|\b(?:best|top)\b.{3,60}\b(?:of|in|for)\s+20\d\d\b|\bultimate guide\b|\branked\b", re.I)
_HAND = re.compile(r"\b(?:we|i)\s+(?:\w+\s+)?(?:ran|measured|tested|benchmarked|timed|recorded|deployed|observed|profiled|replayed|load[- ]tested|instrumented|counted|weighed|compared|logged|carried|wore|drove|rode|cooked|built|bought|tried|installed|kept|used)\b"
                   r"|\b(?:i|we) paid for\b|\bnobody paid (?:me|us)\b|\b(?:bought|paid for) (?:it|them|all of them|each)\b[^.\n]{0,20}\b(?:myself|ourselves)\b"
                   r"|\b(?:our|my)\s+(?:own\s+)?(?:tests?|benchmarks?|measurements?|results|runs?|workload|harness|logs)\b"
                   r"|\b(?:methodology|test (?:setup|machine|rig|harness)|raw (?:data|results|numbers|logs)|benchmark (?:script|code|source)|median of|p9[059]|runs? each|reproduc\w+)\b", re.I)
_MEASURE = re.compile(r"\b\d[\d,.]*\s*(?:ms|µs|us|s|sec(?:onds)?|minutes|jobs?/s|req/s|rps|ops/s|jobs per|mb|gb|mib|gib|kb|%|°c|kg|hours|watts?|w|g|grams|litres?|liters?|degrees|km|miles|days|times)\b", re.I)
_OFFICIAL = re.compile(r"(?:\.gov|\.mil|\.edu|\.gov\.\w\w|\.gc\.ca|\.ac\.\w\w|\.europa\.eu|\.int)$|(?:^|\.)(?:rfc-editor\.org|ietf\.org|iana\.org|w3\.org|iso\.org|nobelprize\.org|static\.case\.law|courtlistener\.com|peps\.python\.org|aclanthology\.org|un\.org|icrc\.org|redcross\.org)$", re.I)
_UGC = re.compile(r"(?:^|\.)(?:reddit|quora|medium|facebook|twitter|x|linkedin|pinterest|tiktok|youtube|blogspot|wordpress|substack|dev\.to|hashnode|scribd|slideshare|coursehero|studocu|answers)\.(?:com|to|dev)$|^(?:community|forum|forums|discuss)\.", re.I)
_TWO = {"co", "com", "org", "gov", "ac", "net", "gc"}


def site(host):
    p = host.lower().split(".")
    return ".".join(p[-3:]) if len(p) > 2 and p[-2] in _TWO and len(p[-1]) == 2 else ".".join(p[-2:])


_vendors = []           # [(pattern, {site, ...})], filled by sources from its index list


def vendor_sites(query):
    out = set()
    for pat, sites in _vendors:
        if pat.search(query):
            out |= sites
    return out


def first_party(query, host):
    """Does the site belong to a name in the query? 'AWS Lambda' -> aws.amazon.com, 'Django' -> djangoproject.com."""
    known = vendor_sites(query)
    if known:                                       # the vendor's real domains are known: look-alikes do not count
        return 1.0 if site(host) in known else 0.0
    labels = host.lower().split(".")[:-1]
    words = re.findall(r"\b[A-Za-z][A-Za-z0-9]+\b", query)
    caps = [w for w in words if not w.islower()]
    names = {w.lower() for w in caps or words}
    names -= set("the a an in of for on what which best news docs help support blog online free world data www web paid plan".split())
    own = site(host).split(".")[0]
    if own in names or any(l in names for l in labels if l != own and l in ("aws", "azure", "cloud")):
        return 1.0
    if own.startswith("www"):
        own = own[3:]
    return 0.7 if any(len(n) >= 4 and own.startswith(n) or len(n) >= 2 and own.startswith(n + "-") for n in names) else 0.0


def evidence(doc):
    """Facts about a fetched page, cached on the doc."""
    if getattr(doc, "facts", None):
        return doc.facts
    p, text = doc.parsed, "\n".join(s.content for s in doc.slices if not s.boiler)[:200_000]
    host = urllib.parse.urlsplit(doc.page.final_url).hostname or ""
    out = [h for h, _, rel, _ in p.links if _AFF.search(h) or "sponsored" in rel]
    aff = len(out)
    lines = [m.group(0).lower() for m in _HAND.finditer(text)]
    hand = len(set(lines))
    nums = len(_MEASURE.findall(text)) + (sum(bool(re.fullmatch(r"\W*\d[\d.,]*\W*", c)) for b in p.blocks if b.type == "table" for r in b.rows for c in r) if hand else 0)
    first = min(1.0, hand / 3) * min(1.0, nums / 4)
    if host.endswith("wikipedia.org"):
        first = 0.0                                 # it reports other people's measurements
    lst = bool(_LIST.search(f"{doc.title} {p.h1}"))
    if _OFFICIAL.search(host):
        aff = 0                                     # registries use /go/ links too
    spam = min(1.0, 0.2 * min(aff, 4) + 0.35 * bool(_DISCLOSE.search(text)) + 0.3 * lst)
    if first > 0.6 and aff == 0:
        spam *= 0.3
    toks = tokens(text[:60_000])
    doc.facts = {"host": host, "spam": spam, "first": first, "aff": aff, "list": lst, "toks": toks,
                 "shingles": {hash(tuple(toks[i:i + 6])) for i in range(max(0, len(toks) - 5))}}
    return doc.facts


def duplicates(docs, same_host=True):
    """{index: number of other pages sharing much of its text}; the earliest dated or first-hand copy is spared."""
    f = [evidence(d) for d in docs]
    group = {}
    for i in range(len(docs)):
        for j in range(i + 1, len(docs)):
            a, b = f[i]["shingles"], f[j]["shingles"]
            if not same_host and site(f[i]["host"]) == site(f[j]["host"]):
                continue                            # versions of one manual share text without being copies
            small = min(len(a), len(b))
            if small >= 20 and len(a & b) / small >= 0.22:
                group.setdefault(i, set()).add(j)
                group.setdefault(j, set()).add(i)
    out = {}
    for i, others in group.items():
        lead = max(others | {i}, key=lambda k: (f[k]["first"] - f[k]["spam"], -(docs[k].published or docs[k].date or _FAR).toordinal()))
        if (i != lead or f[i]["spam"] >= 0.3) and not _OFFICIAL.search(f[i]["host"]):
            out[i] = len(others)
    return out


import datetime as _dt
_FAR = _dt.date(9999, 1, 1)


def authority(query, host, on_site):
    """(0..1, label) for the kind of source."""
    if _OFFICIAL.search(host) or host in ("data.sec.gov", "www.sec.gov"):
        return 0.9, "Primary or official source"
    if not on_site and first_party(query, host) >= 1 and not re.match(r"(?:community|forum|forums|discuss|answers)\.", host):
        return 0.9, "First-party source"
    if _UGC.search(host):
        return 0.35, "User-posted source"
    if not on_site and first_party(query, host):
        return 0.75, "Likely first-party source"
    if host.endswith("wikipedia.org"):
        return 0.72, "Encyclopedia"
    return 0.55, ""
