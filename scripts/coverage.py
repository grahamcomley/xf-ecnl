"""Coverage check (Graham, Nov 28): make sure we aren't missing major events for ECNL and MLS NEXT teams.

Two parts:

  python scripts/coverage.py --discover   (daily, Actions > "Coverage check", coverage.yml)
      Reads MLS NEXT's own schedule / tournament pages on mlssoccer.com (robots.txt allows it; a few
      seconds between pages, at most MAX_PAGES pages), follows their links to other MLS NEXT schedule,
      standings and tournament pages, and lists every MLS NEXT data file they link to
      (mls-assist "#/schedule/<file>"). Saved to data/coverage_found.json (committed; names only).

  python scripts/coverage.py               (every data run, after alerts.py)
      Compares what's out there with what we read and show, and writes site/data/coverage.json:
        1. MLS NEXT data files linked from MLS NEXT's pages that we don't read      -> "unread" gap
        2. Big events from the leagues' published calendars (config.json coverage_events):
           from WATCH_DAYS before the start, an event with 0 games in our data       -> "watch" gap
           from URGENT_DAYS before the start (or already under way / just played)    -> "urgent" gap
        3. ECNL events in the ECNL catalog starting within WATCH_DAYS, with how many games we have;
           an ECNL event (name starts "ECNL"/"Pre-ECNL") within ECNL_URGENT_DAYS with 0 games -> "urgent" gap
      The site's server tells Graham once per new gap (api/alerts.js coverageAlert); Admin > Coverage lists them.
      Nothing is changed automatically: it only reports.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

sys.path.insert(0, os.path.dirname(__file__))
import mlsnext   # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT = os.path.join(ROOT, "site", "data")
FOUND = os.path.join(ROOT, "data", "coverage_found.json")
UA = "xf-ecnl-standings/1.0 (+https://sidelinestandings.com)"
WATCH_DAYS = 120   # big events are checked from this many days before they start
URGENT_DAYS = 21   # and must have games from this many days before
PAST_DAYS = 60     # a big event that ended within this many days with too few games is still a gap ("missed")
MIN_GAMES = 10     # fewer games than this at a big event's fields in its dates = not covered (a few stray league games don't count)
ECNL_URGENT_DAYS = 5   # ECNL posts tournament schedules about a week ahead: 0 games this close is a gap
MAX_PAGES = 60
DELAY = 4          # seconds between pages (more if robots.txt asks)

MLS_START = ["https://www.mlssoccer.com/mlsnext/schedule/all/",
             "https://www.mlssoccer.com/mlsnext/events/",
             "https://www.mlssoccer.com/mlsnext/academy-division/events",
             "https://www.mlssoccer.com/mlsnext/schedule/homegrown-division/",
             "https://www.mlssoccer.com/mlsnext/schedule/academy_division/index",
             "https://www.mlssoccer.com/mlsnext/tournaments/fest/",
             "https://www.mlssoccer.com/mlsnext/tournaments/flex/",
             "https://www.mlssoccer.com/mlsnext/tournaments/cup/",
             "https://www.mlssoccer.com/mlsnext/tournaments/cup/qualifiers/schedule/index"]
FOLLOW = re.compile(r"^/mlsnext/(tournaments|schedule|standings|academy-division|events)(/|$)")
SLUG = re.compile(r"mls-assist\.theintelligenceplatform\.com/(?:#/schedule/|data/standings/)([a-z0-9-]+)")


# ---------- part 1: discover MLS NEXT data files ----------
def discover():
    rp = urllib.robotparser.RobotFileParser("https://www.mlssoccer.com/robots.txt")
    try:
        rp.parse(urllib.request.urlopen(urllib.request.Request("https://www.mlssoccer.com/robots.txt",
                                                               headers={"User-Agent": UA}), timeout=30).read().decode("utf-8", "ignore").splitlines())
    except Exception as e:
        print("::warning::coverage: can't read mlssoccer.com robots.txt, not crawling:", e)
        return
    delay = max(DELAY, int(rp.crawl_delay(UA) or 0))
    queue, seen, slugs, failed = list(MLS_START), set(), {}, []
    while queue and len(seen) < MAX_PAGES:
        url = queue.pop(0).split("#")[0]
        key = url.rstrip("/").replace("/index", "")
        if key in seen:
            continue
        seen.add(key)
        if not rp.can_fetch(UA, url):
            continue
        try:
            body = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60).read().decode("utf-8", "ignore")
        except Exception as e:
            failed.append(f"{url}: {e}")
            time.sleep(delay)
            continue
        for s in SLUG.findall(body):
            slugs.setdefault(s, set()).add(urlparse(url).path)
        for href in re.findall(r'href="([^"]+)"', body):
            u = urljoin(url, href)
            p = urlparse(u)
            if p.netloc == "www.mlssoccer.com" and FOLLOW.match(p.path) and u.split("#")[0].rstrip("/").replace("/index", "") not in seen:
                queue.append(u)
        time.sleep(delay)
    prev = {}
    try:
        prev = json.load(open(FOUND)).get("files", {})
    except Exception:
        pass
    today = datetime.now(timezone.utc).date().isoformat()
    files = {s: {"pages": sorted(p)[:3], "first": (prev.get(s) or {}).get("first", today), "last": today} for s, p in slugs.items()}
    for s, v in prev.items():   # keep files seen before (a page may drop its link mid-event)
        files.setdefault(s, v)
    with open(FOUND, "w") as f:
        json.dump({"checked": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "pages": len(seen),
                   "failed": failed[:10], "files": dict(sorted(files.items()))}, f, indent=1)
    print(f"coverage discover: {len(seen)} pages, {len(slugs)} data files linked:", ", ".join(sorted(slugs)))


# ---------- part 2: evaluate ----------
def _games():
    """Every game in the published conference files (league games and event games), de-duplicated."""
    out, cdir = {}, os.path.join(OUT, "conf")
    for fn in sorted(os.listdir(cdir)) if os.path.isdir(cdir) else []:
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(cdir, fn)) as f:
            D = json.load(f)
        for g in D.get("games", []):
            out.setdefault(("g", str(g.get("id"))), (g.get("date") or "", g.get("venue") or "", None))
        for ev in D.get("events", []):
            for g in ev.get("games", []):
                out.setdefault(("e", str(g.get("id"))), (g.get("date") or "", g.get("venue") or "", ev.get("event_id")))
    return list(out.values())


def evaluate(today=None):
    today = today or (datetime.now(timezone.utc) - timedelta(hours=8)).date()
    cfg = json.load(open(os.path.join(ROOT, "config.json")))
    games = _games()
    gaps, mls_rows, ecnl_rows = [], [], []

    # 1. MLS NEXT data files we don't read
    try:
        found = json.load(open(FOUND))
    except Exception:
        found = {}
    read = set(mlsnext.SOURCES)
    for s, v in (found.get("files") or {}).items():
        if s not in read and not any(re.fullmatch(p, s) for p in mlsnext.SOURCE_PATTERNS):
            gaps.append({"k": f"unread:{s}", "sev": "unread", "league": "MLS NEXT", "n": s, "w": "",
                         "t": f"MLS NEXT data file not read: {s}", "d": f"Linked from {', '.join(v.get('pages', [])[:2])} since {v.get('first')}"})

    # 2. big events from the published calendars
    for e in cfg.get("coverage_events", []):
        start, end = date.fromisoformat(e["start"]), date.fromisoformat(e["end"])
        days = (start - today).days
        if days > WATCH_DAYS or (today - end).days > PAST_DAYS:
            continue
        kws = [k.lower() for k in e.get("venues", [])]
        n = sum(1 for d, v, _ in games if e["start"] <= d <= e["end"] and (not kws or any(k in v.lower() for k in kws)))
        when = "on now" if start <= today <= end else (f"ended {(today - end).days} days ago" if today > end else f"starts in {days} days")
        mls_rows.append({"name": e["name"], "league": e["league"], "start": e["start"], "end": e["end"], "games": n, "when": when})
        if n >= MIN_GAMES:
            continue
        sev = "urgent" if days <= URGENT_DAYS else "watch"
        short = e["name"].replace("MLS NEXT Cup Qualifier · ", "Cup Qualifier ")
        gaps.append({"k": f"event:{e['league']}:{e['name']}:{e['start']}" + (":missing" if sev == "urgent" else ""), "sev": sev, "league": e["league"], "n": short,
                     "w": when.replace("starts in ", "in ").replace("ended ", ""),
                     "t": f"{e['name']}: {n or 'no'} games in our data ({when})", "d": f"{e['start']} to {e['end']} · {e.get('where', '')}".strip(" ·")})

    # 3. ECNL catalog events coming up, with our game counts
    try:
        cat = json.load(open(os.path.join(ROOT, "data", "current_catalog.json")))
        evs = cat.get("events", cat) if isinstance(cat, dict) else cat
        evs = evs if isinstance(evs, list) else list(evs.values())
    except Exception:
        evs = []
    per_ev = {}
    for d, v, eid in games:
        if eid is not None:
            per_ev[str(eid)] = per_ev.get(str(eid), 0) + 1
    to = (today + timedelta(days=WATCH_DAYS)).isoformat()
    for e in evs:
        s, nm = e.get("start") or "", e.get("name") or ""
        if not (today.isoformat() <= s <= to) or not re.match(r"(Pre-)?ECNL\b", nm):
            continue
        if (e.get("end") or s) > (date.fromisoformat(s) + timedelta(days=10)).isoformat():
            continue   # season-long league listings aren't events
        n = per_ev.get(str(e.get("event_id")), 0)
        days = (date.fromisoformat(s) - today).days
        ecnl_rows.append({"name": nm, "id": e.get("event_id"), "start": s, "end": e.get("end"), "games": n, "when": f"starts in {days} days"})
        if not n and days <= ECNL_URGENT_DAYS:
            gaps.append({"k": f"ecnl:{e.get('event_id')}", "sev": "urgent", "league": "ECNL", "n": nm, "w": f"in {days} days",
                         "t": f"{nm}: 0 games in our data (starts in {days} days)", "d": f"{s} to {e.get('end')} · ECNL event {e.get('event_id')}"})

    order = {"unread": 0, "urgent": 1, "watch": 2}
    gaps.sort(key=lambda g: (order.get(g["sev"], 9), g["t"].lower()))
    out = {"checked": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "found_checked": found.get("checked"),
           "found_files": len(found.get("files") or {}), "read": sorted(read), "gaps": gaps,
           "events": sorted(mls_rows, key=lambda r: r["start"]), "ecnl": sorted(ecnl_rows, key=lambda r: r["start"])}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "coverage.json"), "w") as f:
        json.dump(out, f, separators=(",", ":"))
    print(f"coverage: {len(gaps)} gaps ({', '.join(g['sev'] + ' ' + g['t'] for g in gaps[:8])})")
    return out


if __name__ == "__main__":
    if "--discover" in sys.argv:
        discover()
    else:
        evaluate()
