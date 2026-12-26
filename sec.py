"""US company filings through data.sec.gov: figures exactly as tagged in each 10-K."""
import datetime as dt
import json
import re
import urllib.parse
from collections import Counter

import fetch
import parse
from textutil import find_dates

FACE = """CashAndCashEquivalentsAtCarryingValue CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents ShortTermInvestments
MarketableSecuritiesCurrent CashCashEquivalentsAndShortTermInvestments AvailableForSaleSecuritiesDebtSecuritiesCurrent
AccountsReceivableNetCurrent ReceivablesNetCurrent NontradeReceivablesCurrent InventoryNet InventoryNetOfAllowancesCustomerAdvancesAndProgressBillings
PrepaidExpenseAndOtherAssetsCurrent PrepaidExpenseCurrent OtherAssetsCurrent AssetsCurrent PropertyPlantAndEquipmentGross
AccumulatedDepreciationDepletionAndAmortizationPropertyPlantAndEquipment PropertyPlantAndEquipmentNet
PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization OperatingLeaseRightOfUseAsset
LongTermInvestments MarketableSecuritiesNoncurrent Goodwill FiniteLivedIntangibleAssetsNet IntangibleAssetsNetExcludingGoodwill
DeferredIncomeTaxAssetsNet DeferredTaxAssetsNetNoncurrent DeferredIncomeTaxesAndOtherTaxReceivableNoncurrent OtherAssetsNoncurrent Assets AccountsPayableCurrent
AccruedLiabilitiesCurrent ContractWithCustomerLiabilityCurrent LongTermDebtCurrent DebtCurrent CommercialPaper OtherLiabilitiesCurrent LiabilitiesCurrent
LongTermDebtNoncurrent LongTermDebt OperatingLeaseLiabilityNoncurrent DeferredIncomeTaxLiabilitiesNet OtherLiabilitiesNoncurrent
Liabilities CommonStockValue AdditionalPaidInCapital RetainedEarningsAccumulatedDeficit AccumulatedOtherComprehensiveIncomeLossNetOfTax
TreasuryStockValue StockholdersEquity MinorityInterest StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest
LiabilitiesAndStockholdersEquity""".split()
_RANK = {c: i for i, c in enumerate(FACE)}
_SKIP = set("""Form Per The In On At From As Give What Which Was Consolidated Balance Sheet Sheets Statement Statements Financial Position
Annual Report Total Net Current Assets Goodwill Property Plant Equipment Inventories Inventory Merchandise Cash December January February March April
May June July August September October November Deferred Taxes Item Use Answer SEC EDGAR FY Fiscal Year Report Short Long Term Investments Income Operations""".split())


def is_facts_url(url):
    return bool(re.match(r"https://data\.sec\.gov/api/xbrl/companyfacts/CIK\d{10}\.json", url))


def archive_parts(url):
    m = re.match(r"https?://www\.sec\.gov/(?:ix\?doc=/)?Archives/edgar/data/(\d+)/(\d{10})-?(\d{2})-?(\d{6})", url)
    return (int(m.group(1)), "-".join(m.groups()[1:])) if m else None


def facts_url(cik):
    return f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"


def _entity(name):
    page = fetch.get("https://efts.sec.gov/LATEST/search-index?" + urllib.parse.urlencode({"keysTyped": name}), timeout=5)
    want = re.sub(r"[^a-z0-9]", "", name.lower())
    for h in json.loads(page.text).get("hits", {}).get("hits", [])[:5]:
        s = h["_source"]
        flat = re.sub(r"[^a-z0-9]", "", s["entity"].lower())
        ticks = [t.strip().lower() for t in (s.get("tickers") or "").split(",")]
        if s.get("tickers") and (flat.startswith(want) or want in ticks):
            return int(h["_id"]), re.sub(r"\s*\(.*", "", s["entity"])
    return None


def filings(cik, query):
    """[(document address, form, year end, filing date)] of the annual report the question is about, its longest document first."""
    quarterly = re.search(r"\b10-?Q\b|\bquarterly report\b", query, re.I)
    want = ("10-Q",) if quarterly else ("10-K", "10-K405", "20-F", "40-F")
    day = max((d for d, _, _ in find_dates(query)), default=None)
    m = re.search(r"\b(?:FY\s?|fiscal (?:year )?)?(20\d\d|19\d\d)\b", query, re.I)
    year = int(m.group(1)) if m else day.year if day else None
    top = json.loads(fetch.get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", timeout=5).text)["filings"]
    def rows(f):
        return [(f["reportDate"][i], f["filingDate"][i], f["form"][i], f["accessionNumber"][i], f["primaryDocument"][i])
                for i in range(len(f["form"])) if f["form"][i] in want and f["reportDate"][i] and f["primaryDocument"][i]]
    def match(rs):
        if day and any(r[0] == day.isoformat() for r in rs):
            return next(r for r in rs if r[0] == day.isoformat())
        if year is None:
            return rs[0] if rs else None
        return next((r for r in rs if int(r[0][:4]) == year), None)
    hit = match(rows(top["recent"]))
    if not hit and year:
        for part in top.get("files", []):               # older filings are listed in separate files
            if part["filingFrom"][:4] <= str(year + 1) and part["filingTo"][:4] >= str(year):
                hit = match(rows(json.loads(fetch.get("https://data.sec.gov/submissions/" + part["name"], timeout=5).text)))
                if hit:
                    break
    if not hit:
        return []
    end, filed, form, accn, main = hit
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}/"
    names = [main]
    try:                                                # some companies file the statements as an exhibit
        items = json.loads(fetch.get(base + "index.json", timeout=4).text)["directory"]["item"]
        size = {x["name"]: int(x["size"] or 0) for x in items if re.search(r"\.html?$", x["name"]) and not re.match(r"R\d+\.", x["name"])}
        big = max(size, key=size.get, default=main)
        if big != main and size[big] > 2 * size.get(main, 0):
            names.insert(0, big)
    except (fetch.FetchError, ValueError, KeyError):
        pass
    return [(base + n, form, end, filed) for n in names]


def candidates(query):
    if not re.search(r"\b(?:10-?K|20-?F|10-?Q|annual report|balance sheets?|SEC filing|form 10|statements? of (?:consolidated )?(?:financial (?:position|condition)|operations|income|earnings|cash flows?)|(?:income|cash flows?) statements?|consolidated statements?)\b", query, re.I):
        return []
    q = re.sub(r"['’]s\b", "", query)
    names = []
    for m in re.finditer(r"\b[A-Z][\w&.-]*(?:\s+(?:&\s+)?[A-Z][\w&.-]*)*", q):
        words = [w.strip(".") for w in m.group(0).split()]
        while words and (words[0] in _SKIP or re.match(r"(?:FY)?\d", words[0])):
            words.pop(0)
        keep = []
        for w in words:
            if w in _SKIP or re.match(r"FY\d|10-", w):
                break
            keep.append(w)
        if keep:
            names.append(" ".join(keep))
    if not names:                                       # all-lowercase query: words before the form name
        m = re.match(r"\s*((?:[a-z&]+\s+){1,3}?)(?:fy|fiscal|20\d\d|form|10-?k|annual|consolidated|balance)", query, re.I)
        names = [m.group(1).strip()] if m else []
    for name in list(dict.fromkeys(names))[:3]:
        parts = name.split()
        for n in dict.fromkeys([name, " ".join(parts[:2]), parts[0]]):
            hit = _entity(n)
            if hit:
                year = re.search(r"\b(?:FY\s?)?(20\d\d)\b", query)
                y = f"FY{year.group(1)} " if year else ""
                found = filings(hit[0], query)
                if found:
                    return [{"url": u, "title": f"{hit[1]} {form} for the year ended {day}", "snippet": "", "date": filed, "via": "primary", "sure": 1.0 - 0.1 * i}
                            for i, (u, form, day, filed) in enumerate(found)]
                return [{"url": facts_url(hit[0]), "title": f"{hit[1]}: figures tagged in its {y}10-K filings (SEC XBRL company facts)",
                         "snippet": "Balance sheet, income statement and cash flow values as filed, by fiscal year.", "date": None, "via": "primary"}]
    return []


def _fmt(v, unit):
    if unit == "USD":
        m = v / 1e6
        return f"{m:,.0f}" if abs(m - round(m)) < 1e-9 else f"{m:,.3f}".rstrip("0").rstrip(".")
    return f"{v:,}"


def to_parsed(data, accn=None):
    """Tables per 10-K, newest first: balance sheet items at year end, then full-year items."""
    by = {}
    for tax, concepts in data.get("facts", {}).items():
        if tax == "dei":
            continue
        for name, c in concepts.items():
            for unit, rows in c.get("units", {}).items():
                for r in rows:
                    if (r.get("form", "").startswith(("10-K", "20-F", "40-F")) and accn is None) or r.get("accn") == accn:
                        f = by.setdefault(r["accn"], {"filed": r["filed"], "form": r["form"], "fy": r.get("fy"), "now": {}, "year": {}})
                        key = (name, c.get("label") or name, unit)
                        if "start" in r:
                            days = (dt.date.fromisoformat(r["end"]) - dt.date.fromisoformat(r["start"])).days
                            if 340 <= days <= 380:
                                f["year"].setdefault(key, {})[r["end"]] = r["val"]
                        else:
                            f["now"].setdefault(key, {})[r["end"]] = r["val"]
    p = parse.Parsed()
    ent = data.get("entityName", "Company")
    p.title = p.h1 = f"{ent}: figures tagged in 10-K filings (SEC XBRL)"
    B = parse.Block
    for a, f in sorted(by.items(), key=lambda x: x[1]["filed"], reverse=True)[:18]:
        head = f"{ent} {f['form']} for fiscal year {f['fy']} (FY{f['fy']}), filed {f['filed']}, accession {a}"
        p.blocks.append(B("heading", head, level=2))
        for part, label, cols_n in (("now", "Balance sheet items", 2), ("year", "Full-year items", 3)):
            facts = f[part]
            ends = sorted((e for e, _ in Counter(e for v in facts.values() for e in v).most_common(cols_n)), reverse=True)
            if not ends:
                continue
            keys = sorted((k for k in facts if any(e in facts[k] for e in ends)), key=lambda k: (_RANK.get(k[0], 999), k[1]))
            face = [k for k in keys if k[0] in _RANK]
            for name, group in (((label, face), ("Other tagged balances, including notes", [k for k in keys if k[0] not in _RANK])) if part == "now"
                                else ((label, keys),)):
                if group:
                    rows = [["Item", *ends, "Unit", "XBRL tag"]] + [
                        [k[1], *(_fmt(facts[k][e], k[2]) if e in facts[k] else "" for e in ends),
                         "USD millions" if k[2] == "USD" else k[2], k[0]] for k in group]
                    p.blocks.append(B("table", rows=rows, head=1, caption=f"FY{f['fy']} {name} at {' and '.join(ends)}" if part == "now" else f"FY{f['fy']} {name}, years ended {', '.join(ends)}"))
    return p
