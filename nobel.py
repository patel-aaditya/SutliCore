"""Nobel laureates from the Nobel Foundation's open data: who a question describes, and the official page on that person's prize."""
import json
import math
import re

import fetch
from search import cand
from textutil import STOP, query_terms, tokens

_API = "https://api.nobelprize.org/2.1/laureates?limit=1500"
_FIELDS = (("physics", r"physics"), ("chemistry", r"chemistry"), ("medicine", r"medicine|physiology"), ("peace", r"peace"),
           ("literature", r"literature"), ("economic", r"economics?|economic sciences"))
_LANDS = {"scottish": "scotland", "english": "united kingdom", "british": "united kingdom", "welsh": "wales", "irish": "ireland", "german": "germany",
          "french": "france", "italian": "italy", "polish": "poland", "russian": "russia", "austrian": "austria", "hungarian": "hungary", "dutch": "the netherlands",
          "danish": "denmark", "swedish": "sweden", "norwegian": "norway", "swiss": "switzerland", "spanish": "spain", "american": "usa", "canadian": "canada",
          "australian": "australia", "indian": "india", "chinese": "china", "japanese": "japan", "egyptian": "egypt", "belgian": "belgium"}
_WOMAN = re.compile(r"\b(?:woman|women|female|daughter|mother|wife|sister|her|she)\b", re.I)
_MAN = re.compile(r"\b(?:male|man|husband|father|brother|son|son-in-law|his|he)\b", re.I)
_PLAIN = {"nobel", "prize", "laureate", "award", "birth", "date", "year", "first", "share", "winner", "co", "biography", "later", "recipient", "co-laureate", "co-recipient"}


def _en(x):
    return (x or {}).get("en") or ""


def _rows():
    """One row for each prize a person or organisation received."""
    out = []
    for x in json.loads(fetch.get(_API, timeout=6).text)["laureates"]:
        name = _en(x.get("knownName")) or _en(x.get("orgName"))
        full = " ".join((name, _en(x.get("fullName")), x.get("acronym") or ""))
        born = x.get("birth") or {}
        place = born.get("place") or {}
        spots = {_en(place.get(k)).lower() for k in ("city", "cityNow", "country", "countryNow", "locationString")} - {""}
        prizes = sorted(x.get("nobelPrizes") or [], key=lambda p: p["awardYear"])
        everything = " ".join(_en(p.get("motivation")) for p in prizes)
        for n, p in enumerate(prizes):
            page = next((l["href"] for l in p.get("links") or [] if l.get("rel") == "external"), None)
            if page:
                out.append({"name": name, "words": set(tokens(full)), "spots": spots, "sex": x.get("gender"), "born": born.get("date") or "", "n": n,
                            "place": _en(place.get("locationString")), "year": int(p["awardYear"]), "field": _en(p.get("category")).lower(),
                            "why": _en(p.get("motivation")), "said": set(tokens(_en(p.get("motivation")))), "all": set(tokens(everything)), "url": page, "wiki": (x.get("wikipedia") or {}).get("english") or ""})
    return out


def _people(query, rows):
    """'Colombian novelist' -> colombia: a capitalised word that begins like a country in the data."""
    lands = {s for r in rows for s in r["spots"] if " " not in s and "," not in s and len(s) >= 4}
    out = set()
    for w in re.findall(r"\b[A-Z][a-z]{4,}\b", query):
        w = w.lower()
        root = re.sub(r"(?:ian|ean|ese|ish|an|n|i)$", "", w)
        if w not in ("nobel", "medicine") and root != w and len(root) >= 4:
            out |= {s for s in lands if s.startswith(root) and len(s) <= len(root) + 3}
    return out


def _birthplace(query):
    """'Berlin-born', 'born in Berlin', 'Scottish born'"""
    m = re.search(r"\b((?:[A-Z][\w'’.]+[ -])+)born\b", query) or re.search(r"\bborn in ((?:[A-Z][\w'’.]+ ?)+)", query)
    if not m:
        return None
    words = m.group(1).replace("-", " ").split()
    return [" ".join(words[i:]).lower() for i in range(len(words))]


def candidates(query):
    if not re.search(r"\bnobel\b", query, re.I):
        return []
    rows = _rows()
    fields = [f for f, p in _FIELDS if re.search(rf"\b(?:{p})\b", query, re.I)]
    rows = [r for r in rows if not fields or any(f in r["field"] for f in fields)]
    years = {int(y) for y in re.findall(r"\b(19\d\d|20\d\d)\b", query)}
    want = [t for t in query_terms(query) if t not in _PLAIN and t not in ("physic", "chemistry", "medicin", "peac", "literatur")]
    where = _birthplace(query)
    places = {_LANDS.get(p, p) for p in where or []} | _people(query, rows)
    sex = "female" if _WOMAN.search(query) and not re.search(r"\bmale\b", query, re.I) else "male" if _MAN.search(query) else None
    w = {t: math.log(1 + len(rows) / (1 + sum(t in r["words"] | r["all"] for r in rows))) for t in want}
    def score(r):
        named = [t for t in want if t in r["words"]]
        why = [t for t in tokens(r["why"]) if t not in STOP]
        near = sum(a in want and b in want and a != b for a, b in zip(why, why[1:]))        # "discovery of the neutron" word for word
        v = sum(w[t] * (1.2 if t in r["words"] else 1 if t in r["said"] else 0.6 if t in r["all"] else 0) for t in want)
        v += 2 * near
        if places:
            v += 6 if any(p == s or p in s.split(", ") for p in places for s in r["spots"]) else -4
        v += sum(3 for t in want if t in " ".join(r["spots"]).split())      # a birthplace named without the word "born"
        if sex and r["sex"]:
            v += 2 if r["sex"] == sex else -4
        if years:
            v += 4 * (r["year"] in years) + 4 * (r["born"][:4] in {str(y) for y in years})
        if re.search(r"\bfirst\b", query, re.I):
            v += 3 * (r["n"] == 0) if len(named) >= 2 else 6 / (1 + r["year"] - 1901)
        if re.search(r"\blater\b|\bsecond\b", query, re.I):
            v += 3 * (r["n"] > 0)
        return v
    got = sorted(((score(r), r) for r in rows), key=lambda x: (-x[0], x[1]["year"]))
    if not got or got[0][0] < 6:
        return []
    best = got[0][0]
    out = []
    for v, r in got[:3]:
        if v >= 0.97 * best:                            # equal on all the question says: every one of them
            out.append({**cand(r["url"], f"{r['name']}, Nobel Prize {r['year']}", f"{r['name']}, born {r['born']}, {r['place']}. {r['field']} {r['year']}, {r['why']}", via="primary"), "sure": 1.0 - 0.05 * len(out)})
    if len(out) == 1 and got[0][1].get("wiki") and re.search(r"\b(?:born|birth\w*|biography|died|death|age)\b", query, re.I):
        r = got[0][1]                                   # a life is told in more places than the prize page: a second source with the usual name
        out.append({**cand(r["wiki"].replace("http://", "https://"), r["name"], f"{r['name']}, born {r['born']}, {r['place']}.", via="wikipedia"), "sure": 0.9})
    return out
