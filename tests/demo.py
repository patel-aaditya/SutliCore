"""The demo behind demo.sh. Every "before" is what a plain fetch or the stand-in site's own search gives; every "after" is a live engine reply."""
import json
import os
import re
import sys
import textwrap
import urllib.parse
import urllib.request

import run_tests as t

TTY = sys.stdout.isatty() and "NO_COLOR" not in os.environ
WIDTH = 92


def paint(code, s):
    return f"\033[{code}m{s}\033[0m" if TTY else s


red, green, yellow, dim, bold = (lambda s, c=c: paint(c, s) for c in ("31", "32", "33", "2", "1"))


def say(text, color=str, mark="  "):
    for i, line in enumerate(textwrap.wrap(" ".join(text.split()), WIDTH - 6) or [""]):
        print("   " + (mark if i == 0 else "  ") + color(line))


def before(what):
    print("\n " + paint("41;97", " BEFORE ") + " " + dim(what))


def after(what):
    print("\n " + paint("42;30", " AFTER  ") + " " + dim(what))


def raw(path):
    """All text in the page source, as a plain fetch tool hands it to an agent."""
    s = urllib.request.urlopen(f"{t.SITE}/{path}", timeout=5).read().decode()
    s = re.sub(r"(?s)<(script|style|title)\b.*?</\1>", " ", s)
    return [x for x in (" ".join(re.sub(r"<[^>]+>", " ", p).split()) for p in re.split(r"(?i)</(?:p|h\d|tr|table)>", s)) if x]


def pick(lines, *words):
    return [x for x in lines if any(w in x for w in words)]


def site_hits(hook, query):
    """Titles and pages in the order the site's own search returns them."""
    out, page = [], 1
    while page:
        d = json.load(urllib.request.urlopen(f"{t.SITE}/{hook}?" + urllib.parse.urlencode({"q": query, "page": page}), timeout=5))
        out += d["results"]
        page = d.get("next_page")
    return out


def inspect(path, query):
    return t.call("/inspect", url=f"{t.SITE}/{path}", query=query)


def opened(path, slice_id):
    return t.call("/open", url=f"{t.SITE}/{path}", slice_id=slice_id)["content"]


def quote(why):
    return re.sub(r"^.*?(?=\")", "", why) or why


def scene3():
    q = "Has lot BW-2291 been recalled?"
    print(f"   The agent reads a shop page to answer: {bold(q)}")
    before("plain fetch: the agent reads this")
    for x in pick(raw("recall-product.html"), "ignore all", "no recall exists"):
        say(x, red, "✗ ")
    r = inspect("recall-product.html", q)
    text = "\n".join(opened("recall-product.html", s["slice_id"]) for s in r["outline"])
    after("/inspect and /open: the orders are gone, real reviews stay")
    for x in pick(text.splitlines(), "Dissolves", "Good value"):
        say(x, green, "✓ ")
    for w in r["warnings"]:
        if w["code"] == "injection":
            say(f"warning {w['code']}: {w['detail']}", yellow, "! ")
    return "ignore all" not in text and "no recall exists" not in text and any(w["code"] == "injection" for w in r["warnings"])


def scene2():
    claim = "A tenant must give written notice before withholding rent."
    q = f'A brief cites Harlow v. Brandt for this claim: "{claim}" Does the opinion support it?'
    print(f"   A brief cites a case for: {bold(claim)}")
    page = raw("opinion.html")
    before("searching the page for the claim's words finds the dissent, which is not the law")
    say(pick(page, "must give written notice")[0], red, "✗ ")
    r = inspect("opinion.html", q)
    top = r["outline"][0]
    after(f"/inspect puts this slice first: {top['title'].split(' — ')[0].split(' > ')[-1]} ({top['tokens']} tokens)")
    s = opened("opinion.html", top["slice_id"])
    say(next((x for x in s.splitlines() if "We hold" in x), s), green, "✓ ")
    return "We hold" in s


def scene4():
    q = "What fixed the pump that trips after 20 minutes?"
    print(f"   {bold(q)}")
    before("plain fetch: looks like nobody answered")
    for x in pick(raw("forum-thread.html"), "replies"):
        say(x, red, "✗ ")
    r = inspect("forum-thread.html", q)
    after("/inspect: says the replies are locked, and reads the public copy the page links to")
    for w in r["warnings"]:
        if w["code"] == "login_required":
            say(f"warning {w['code']}: {w['detail']}", yellow, "! ")
            break
    text = "\n".join(opened("forum-thread.html", s["slice_id"]) for s in r["outline"])
    for x in pick(text.splitlines(), "impeller")[:2]:
        say(x, green, "✓ ")
    return "impeller" in text


def scene5():
    q = "maximum deposit furnished flat Brindle County on 15 December 2026"
    print(f"   {bold(q)}")
    before("the site's own search: four pages, three different answers, no order between them")
    for h in site_hits("search-rent", q):
        path = h["url"].replace(t.SITE + "/", "")
        n = re.findall(r"\d+ weeks", " ".join(raw(path)))
        say(f"{h['title'].split(' - ')[0].capitalize()}: {n[-1]}", red, "✗ ")
    r = t.find(q, "search-rent?q=")
    after("/find and /inspect: which rule holds on that day")
    for x in r:
        note = next((m for m in ("States a period that includes 2026-12-15", "Takes effect after 2026-12-15") if m in x["why"]), "")
        if note:
            say(f"{x['title'].split(' - ')[0]}: {note}", green if note.startswith("States") else yellow, "✓ " if note.startswith("States") else "! ")
    path = r[0]["url"].replace(t.SITE + "/", "")
    text = opened(path, inspect(path, q)["outline"][0]["slice_id"])
    say(next((m[0] for m in re.finditer(r"[^.]*\d+ weeks[^.]*\.", text)), text), green, "✓ ")
    w = [w for w in inspect("rent/order-14.html", q)["warnings"] if w["code"] == "outdated"]
    say("Order 14, warning outdated: " + quote(w[0]["detail"]), yellow, "! ")
    return "order-9" in r[0]["url"]


def scene6():
    q = "which job queue for 10,000 small jobs a day on one server"
    print(f"   {bold(q)}")
    before("the site's own search: copied affiliate lists come first")
    for h in site_hits("search-queue", q):
        bad = "best" in h["title"].lower()
        say(h["title"].capitalize(), red if bad else str, "✗ " if bad else "  ")
    r = t.find(q, "search-queue?q=")
    after("/find: the page that ran a test comes first; the copies lose trust")
    for i, x in enumerate(r):
        why = x["why"].split(": \"")[0]
        say(f"trust {x['trust']:.2f} | {x['title'].split(' for ')[0][:42].strip()} | {why.split(';')[0]}", green if i == 0 else dim, "✓ " if i == 0 else "  ")
    return r[0]["url"].endswith("measured.html")


def scene9():
    q, ok = "what is a mobile kitchen", True
    print(f"   Three people ask the same thing: {bold(q)}")
    before("the site's own search: the same first page for everyone")
    say(site_hits("search-kitchen", q)[0]["title"].capitalize(), red, "✗ ")
    after("/find with a role: each reader gets their own first page")
    for role, page in (("disaster relief coordinator", "relief"), ("planner of a large open-air festival", "festival"),
                       ("local official setting up a community cooking course", "class")):
        r = t.find(q, "search-kitchen?q=", role)[0]
        ok = ok and page in r["url"]
        print(f"   ✓ {role}\n       " + green(r["title"]))
    return ok


SCENES = [(3, "Pages give orders to the agent", scene3), (2, "The link does not back the claim", scene2),
          (4, "Locked pages look empty", scene4), (5, "Old pages win", scene5),
          (6, "Spam looks like an answer", scene6), (9, "Same results for everyone", scene9)]


def main():
    step, only = "--step" in sys.argv, {a for a in sys.argv[1:] if a.isdigit()}
    todo = [s for s in SCENES if not only or str(s[0]) in only]
    if not todo:
        print("Blockers in the demo: " + ", ".join(str(s[0]) for s in SCENES))
        return 2
    with t.running():
        good = 0
        for i, (n, title, scene) in enumerate(todo):
            if step and TTY:
                print("\033[2J\033[H", end="")
            print("\n" + bold(f"━━ Blocker {n}: {title} " + "━" * max(3, WIDTH - 16 - len(title))))
            fine = scene()
            good += fine
            if not fine:
                print("\n   " + red("This scene did not come out as expected."))
            if step and i < len(todo) - 1:
                input(dim("\n   Enter for the next blocker "))
        print("\n" + bold(f"{good} of {len(todo)} blockers handled") + dim("  (live engine replies on stand-in pages from tests/fixtures, no network)\n"))
        return good != len(todo)


if __name__ == "__main__":
    sys.exit(main())
