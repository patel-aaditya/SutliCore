"""Role string -> what that reader needs. Known professions get intent words; any other role speaks for itself."""
import re

from textutil import STOP, stem, tokens

INTENTS = [
    (r"financ|cfo|account(?:ant|ing)|budget|billing|controller|treasur|economist", ["pricing", "billing cost free tier"],
     "pricing price prices cost costs billing billed charge charges fee fees free tier included budget invoice monthly spend"),
    (r"secur|ciso|infosec|risk|threat|soc analyst", ["security model isolation", "security encryption customer managed key", "data protection compliance"],
     "security secure isolation isolated isolate sandbox encryption encrypt encrypted key keys kms vulnerability patch compliance threat attack boundary protection hardening"),
    (r"engineer|develop|programmer|devops|sre\b|architect|cto|technical|software|platform", ["limits", "quotas memory cpu limits"],
     "limits limit memory cpu runtime api quota quotas configuration configure timeout concurrency architecture reference vcpu gib mb performance"),
    (r"legal|lawyer|counsel|attorney|paralegal|compliance", ["terms regulation", "compliance law"],
     "law legal regulation regulations terms compliance statute act liability contract court gdpr licence license"),
    (r"relief|disaster|emergency|humanitarian|crisis|rescue|firefight", ["emergency response", "crisis"],
     "disaster relief emergency humanitarian crisis rescue response deploy deployment evacuation survivors urgent"),
    (r"teach|educat|student|professor|school|instructor", ["guide for students", "teaching"],
     "lesson education students teaching curriculum course learn classroom explained introduction"),
    (r"market|sales|growth|brand", ["market customers", "case study"], "market customers campaign brand audience case study growth sales positioning"),
    (r"doctor|nurse|clinic|medical|health|patient|pharm", ["clinical guidance", "health safety"],
     "clinical patient patients health treatment dose safety guideline medical risk"),
    (r"procure|purchas|buyer|supply|operations|logistic", ["buying supplier specifications", "supplier price"],
     "supplier suppliers price specification lead time warranty contract delivery purchase order buy operations"),
    (r"research|scientist|analyst|journalist|academic", ["study data", "report statistics"],
     "study data results method survey report statistics evidence analysis dataset sources"),
]
# What each profession checks first in product documentation: one pattern per question, tried on single sentences and table rows.
_FACETS = [
    (r"financ|cfo|account(?:ant|ing)|budget|billing|controller|treasur|economist|procure|purchas",
     [r"\bfree (?:tier|per|each|requests)\b|\bfree\b.{0,30}\bper month\b|\bincluded per\b|\bfree tier includes\b",
      r"\bminimum (?:monthly )?(?:charge|fee|commitment)\b|\bminimum\b.{0,40}[$€£]\s?\d",
      r"[$€£]\s?\d[\d.,]*.{0,30}(?:\b(?:per|for (?:each|every))\b|/ ?(?:\w+[ -])?(?:GB|mo|month|user|seat|million|hour|request)\w*)|\bper additional\b"]),
    (r"secur|ciso|infosec|risk|threat|soc analyst",
     [r"\b(?:isolat\w+|sandbox\w*|separat\w+)\b.{0,90}\b(?:each other|every other|other (?:tenants|customers|instances)|tenants|boundary|(?:own|separate) process(?:es)?)\b|\bboundary enforced\b|\btenants are isolated\b",
      r"\bcustomer[- ]managed (?:\w+ )?keys?\b",
      r"\bpatch(?:es|ed|ing)?\b.{0,80}\b(?:hours?|days?|automatically)\b|\bpatch gap is\b"]),
    (r"engineer|develop|programmer|devops|sre\b|architect|cto|technical|platform",
     [r"\bmemory\b.{0,120}\b\d[\d,.]*\s?(?:[KMGT]i?B|gibibytes?)\b|\bmemory\b[^\n]*\|\s*\d+",
      r"\bCPU(?: time)?\b.{0,60}\b\d[\d,.]*\s?(?:ms|s|min|sec\w*|minutes?|vCPUs?)\b|\bvCPUs?\b[^\n]*\|\s*\d+",
      r"\b\d+ ?vCPUs?\b[^\n]{0,40}\b\d[\d,.]* ?(?:[KMGT]i?B)\b",
      r"\b(?:timeout|duration|time limit)\b.{0,80}\b\d[\d,.]*\s?(?:ms|s|min|sec\w*|minutes?|hours?)\b"]),
]
# Tried when a product page says little on those: a database or a queue has other limits than a function runtime.
_MORE = [
    (_FACETS[0][0], [r"[$€£]\s?\d[\d.,]*\s*(?:/|per\b|a\b|each\b)", r"\byou (?:only )?pay (?:only )?for\b|\b(?:billed|charged|pricing is (?:based|calculated))\b", r"\bdiscounts?\b.{0,60}\d+ ?%|\bup to (?:a )?\d+ ?%"]),
    (_FACETS[1][0], [r"\bencrypt(?:s|ed|ion)\b.{0,80}\b(?:at rest|in transit|by default|AES|TLS)\b|\b(?:at[- ]rest|in[- ]transit|server-side|default) encryption\b", r"\b(?:SOC ?[123]|ISO(?:/IEC)? ?27\d\d\d|HIPAA|PCI|FedRAMP|GDPR)\b",
                     r"\b(?:role-based|least[- ]privilege|multi-factor|two-factor|access control|audit logs?)\b"]),
    (_FACETS[2][0], [r"\b(?:maximum|max\.?|up to|at most|limited to|limit (?:of|is)|quota of|no (?:more|larger) than|cannot exceed|must not exceed)\b[^.|]{0,80}\b\d[\d,.]*",
                     r"\b(?:size|length|rate|throughput|connections?|requests?)\b[^.\n]{0,80}\b\d[\d,.]*\s?(?:[KMGT]i?B|bytes|per second|/s|characters)\b"]),
]
_GENERIC = set("""coordinator planner manager officer official officials lead leader head director large small setting set up team member
person specialist senior junior chief staff worker owner running organizer organiser responsible someone professional expert user role
local open""".split())


class Role:
    def __init__(self, role):
        self.name = (role or "").strip()
        self.asks, self.terms, self.wants, self.facets = [], set(), (), ()
        if not self.name:
            return
        words = [w for w in re.findall(r"[A-Za-z][\w'-]+", self.name) if w.lower() not in _GENERIC and w.lower() not in STOP]
        self.own = {stem(w) for w in words}
        hits = [i for i in INTENTS if re.search(r"\b(?:" + i[0] + ")", self.name, re.I)]
        for _, asks, terms in hits[:2]:
            self.asks += asks[: 3 if len(hits) == 1 else 2]
            self.terms |= {stem(t) for t in terms.split()}
        if len(hits) != 1 and words:
            self.asks.insert(0, " ".join(words[:4]))
        self.wants = tuple(dict.fromkeys([stem(w) for i in hits[:1] for w in i[2].split()] or sorted(self.own)))[:16]
        self.terms |= self.own
        self.facets = next((tuple(f) + ("",) + tuple(m[1]) for (p, f), m in zip(_FACETS, _MORE) if re.search(r"\b(?:" + p + ")", self.name, re.I)), ())

    def fit(self, title, url, text_tokens):
        """0..1: how much a page is about this reader's concern; title and URL count most."""
        if not self.terms:
            return 0.0
        head = set(tokens(title)) | {stem(t) for t in re.findall(r"[a-z]+", re.sub(r"^https?://[^/]+", "", url.lower()))}
        h = len(head & self.terms)
        n = len(text_tokens) or 1
        dens = sum(t in self.terms for t in text_tokens) / n
        wide = len(self.terms & set(text_tokens)) / min(12, len(self.terms))      # covers the concern, not one corner of it
        return min(1.0, 0.3 * min(h, 2) + min(0.2, dens * 3) + 0.25 * min(1, wide))
