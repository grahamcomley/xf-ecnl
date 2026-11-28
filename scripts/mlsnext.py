"""MLS NEXT: games, teams and official tables from the public data file behind mlssoccer.com's
MLS NEXT schedule and standings pages (Kitman Labs "League Viewer";
https://mls-assist.theintelligenceplatform.com, robots.txt allows reading).

One file has everything for the season: every game (league, Pro Player Pathway and Flex) with UTC
kickoff + local time zone, field and score, plus the official tables for every bracket. We turn it
into the same game records update.py builds from the ECNL API, so the rest of the pipeline (ratings,
conference files, predictions, alerts) works unchanged.

Each bracket (e.g. U16 Northwest, U16 Central (Pro Player Pathway), U16 Flex Frontier) becomes one
"conference". The file is fetched at most every 30 minutes and cached.
"""
import json
import os
import re
import zlib
import time
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Two seasons files: the Homegrown Division (top tier, with Pro Player Pathway and Flex) and the
# Academy Division (second tier, 20 regional conferences, e.g. Pacific Northwest), same format.
SEASON = "mls-next-league-26-27"
ACADEMY = "mls-next-2-academy-division-26-27"
URL = "https://mls-assist.theintelligenceplatform.com/data/standings/{}.json"
CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "cache")
UA = "xf-ecnl-standings/1.0 (+https://sidelinestandings.com)"
MAX_AGE = 30 * 60

# MLS NEXT Fest (Graham, Nov 28): its own file on the same site, same format (linked from
# mlssoccer.com/mlsnext/tournaments/fest/schedule-and-standings). Homegrown and Academy teams, U13-U19,
# same team IDs as the league files. Shown as a tournament ("MLS NEXT Fest") on each team's page;
# league tables are never touched. Refreshed every ~8 minutes on Fest days, hourly otherwise.
FEST = "mls-next-fest-allstate-homegrown-division"
FEST_EVENT_ID = 9001661   # our own event id for Fest (Kitman competition 1661 "Fest"), clear of ECNL event ids
FEST_NAME = "MLS NEXT Fest"
FEST_DAYS = ("2026-12-01", "2026-12-14")   # UTC dates (Fest is Dec 2-13 in Arizona)
FEST_LINK = "https://www.mlssoccer.com/mlsnext/tournaments/fest/schedule-and-standings"
# Field ZIPs for weather (checked Nov 28 on the venues' and cities' own pages)
FEST_ZIP = {"Arizona Athletic Grounds": "85212", "Scottsdale Sports Complex": "85255", "Bell 94 Sports Complex": "85255",
            "Reata Sports Complex": "85260", "Lehi Sports Park": "85201", "Red Mountain": "85207"}


# Every MLS NEXT data file we read (the coverage check flags any other file MLS NEXT's pages link to).
SOURCES = [SEASON, ACADEMY, FEST]
# File families read automatically as soon as the daily coverage scan finds them on MLS NEXT's pages
# (data/coverage_found.json): MLS NEXT Cup Qualifier regionals (Graham, Nov 28), shown like Fest.
QUALIFIER = r"mls-next-cup-qualifier-[a-z0-9-]+"
SOURCE_PATTERNS = [QUALIFIER]
QUAL_LINK = "https://www.mlssoccer.com/mlsnext/tournaments/cup/qualifiers/standings/{}"
FOUND = os.path.join(os.path.dirname(__file__), "..", "data", "coverage_found.json")


def tournaments():
    """[(file, our event id, name, link)] for every tournament file we show: Fest, then each Cup Qualifier
    regional the coverage scan has found. Event ids are ours (9xxxxxx), fixed per file."""
    out = [(FEST, FEST_EVENT_ID, FEST_NAME, FEST_LINK)]
    try:
        files = json.load(open(FOUND)).get("files") or {}
    except Exception:
        files = {}
    for f in sorted(files):
        if re.fullmatch(QUALIFIER, f):
            region = f[len("mls-next-cup-qualifier-"):]
            name = "MLS NEXT Cup Qualifier · " + " ".join(w.capitalize() for w in region.split("-"))
            out.append((f, 9100000 + zlib.crc32(f.encode()) % 900000, name, QUAL_LINK.format(region.replace("-", "_"))))
    return out


def tournament_links():
    return {eid: link for _, eid, _, link in tournaments()}


def _max_age(season):
    if season == FEST:
        today = datetime.now(timezone.utc).date().isoformat()
        return 8 * 60 if FEST_DAYS[0] <= today <= FEST_DAYS[1] else 60 * 60
    return MAX_AGE


def _stage_brackets(st):
    """A stage's brackets: listed directly (knockout, ranking) or per age group (group play)."""
    yield from st.get("competition_brackets") or []
    for c in st.get("competition_stage_categories") or []:
        yield from c.get("competition_brackets") or []
STAGE_NAME = {"League": "MLS NEXT Homegrown", "Flex": "MLS NEXT Flex", "Academy": "MLS NEXT Academy"}
LEAGUE_STAGES = {"League", "Academy"}   # a team's regular league table (not Flex / Pro Player Pathway)
# Homegrown "Northwest" is Northern California clubs (Pacific Northwest clubs are in Academy Pacific Northwest)
BRACKET_NAME = {("League", "Northwest"): "Northwest (NorCal)"}
_data = {}


def load(season=SEASON):
    """One season file (cached; a failed fetch falls back to the last copy)."""
    if season in _data:
        return _data[season]
    CACHE = os.path.join(CACHE_DIR, "mlsnext_standings.json" if season == SEASON else f"mlsnext_{season}.json")
    fresh = os.path.exists(CACHE) and time.time() - os.path.getmtime(CACHE) < _max_age(season)
    if not fresh:
        try:
            req = urllib.request.Request(URL.format(season), headers={"User-Agent": UA, "Accept": "application/json"})
            raw = urllib.request.urlopen(req, timeout=60).read()
            json.loads(raw)   # only keep it if it parses
            os.makedirs(os.path.dirname(CACHE), exist_ok=True)
            with open(CACHE, "wb") as f:
                f.write(raw)
            print(f"  mlsnext {season}: fetched {len(raw) // 1024} KB")
        except Exception as e:
            print(f"::warning::MLS NEXT fetch failed ({season}: {e}); using the last copy")
    if not os.path.exists(CACHE):
        _data[season] = {}
        return _data[season]
    with open(CACHE) as f:
        _data[season] = json.load(f).get("competition_season") or {}
    return _data[season]


def _local(start, tz):
    try:
        t = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(ZoneInfo(tz or "America/New_York"))
    except Exception:
        t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return t.strftime("%Y-%m-%d"), t.strftime("%H:%M")


def pool(age, season=SEASON):
    """Games for one age group ("U16"), in update.py's game format, plus official tables.

    Returns (games, team_conf, names, conf_names, official) where official is
    {(bracket id, bracket id): [{"id", "gp", "pts", "rank"}]} for brackets with a points table."""
    S = load(season)
    if not S:
        return [], {}, {}, {}, {}
    ages = {a["id"]: a["name"] for a in S.get("age_groups", [])}
    orgs = {o["id"]: o["name"] for o in S.get("organisations", [])}
    places = {p["id"]: p["name"] for p in S.get("event_locations", [])}
    brackets, member, comp_of = {}, {}, {}
    for st in S.get("competition_season_stages", []):
        for b in st.get("competition_brackets", []):
            if ages.get(b.get("age_group_id")) != age:
                continue
            brackets[b["id"]] = (st.get("name"), BRACKET_NAME.get((st.get("name"), b.get("name")), b.get("name")), b.get("standings") or [])
            for r in b.get("standings") or []:
                member.setdefault(r["squad_id"], set()).add(b["id"])
    for e in S.get("events", []):
        if e.get("competition_bracket_id") in brackets:
            comp_of[e["competition_bracket_id"]] = e.get("competition_id")

    def conf_label(bid):
        stage, name, _ = brackets[bid]
        return f"{STAGE_NAME.get(stage, 'MLS NEXT')} {name}"

    names, team_conf, conf_names, games = {}, {}, {}, []
    sq_name = {}
    for e in S.get("events", []):
        for side in ("home", "away"):
            sq_name[e[f"{side}_squad_id"]] = (e.get(f"{side}_organisation_id"), e.get(f"{side}_squad_name") or "")
    # Academy squads are named "U16 AD" and club second teams have their own name ("Seattle Celtic Green"):
    # take the table's team name there. Homegrown keeps its naming (club name, "II" for a B team).
    row_name = {r["squad_id"]: r.get("name") for st, _, rows in brackets.values() for r in rows if r.get("name")} if season != SEASON else {}
    for e in S.get("events", []):
        bid = e.get("competition_bracket_id")
        if bid not in brackets and e.get("home_squad_name") != age and e.get("away_squad_name") != age:
            continue
        h, a = e["home_squad_id"], e["away_squad_id"]
        if bid not in brackets:   # no bracket on the game: the one bracket both teams share in that competition
            common = [b for b in (member.get(h, set()) & member.get(a, set())) if comp_of.get(b) in (None, e.get("competition_id"))]
            bid = common[0] if len(common) == 1 else None
        if bid is None:
            continue
        date, tm = _local(e["start_time"], e.get("local_timezone"))
        done = bool(e.get("completed")) and e.get("home_score") is not None and e.get("away_score") is not None
        for sid in (h, a):
            org, sn = sq_name.get(sid, (None, ""))
            base = orgs.get(org, "Team")
            names.setdefault(sid, (row_name.get(sid) or base + (" II" if sn.upper().endswith("B") else ""))
                             + (" (inactive)" if "inactive" in sn.lower() else ""))
        g = {"id": e["id"], "num": None, "event_id": bid, "flight": None,
             "type": {1606: "Pro Player Pathway", 1607: "Flex"}.get(e.get("competition_id"), "League"),
             "date": date, "time": tm, "home_id": h, "away_id": a,
             "home": names[h], "away": names[a], "home_club": sq_name.get(h, (None,))[0], "away_club": sq_name.get(a, (None,))[0],
             "hs": e.get("home_score") if done else None, "as": e.get("away_score") if done else None,
             # a draw goes to a shootout: winner 2 points, loser 1 (MLS NEXT's table)
             "hpk": e.get("home_penalty_shootout_score") if done and e["home_score"] == e["away_score"] and (e.get("home_penalty_shootout_score") or e.get("away_penalty_shootout_score")) else None,
             "apk": e.get("away_penalty_shootout_score") if done and e["home_score"] == e["away_score"] and (e.get("home_penalty_shootout_score") or e.get("away_penalty_shootout_score")) else None,
             "pkp": True, "venue": places.get(e.get("event_location_id"), ""),
             "status": "Final" if done else "", "bad": False,
             "conf": f"ev{bid}", "neutral": False, "weight_mult": 1.0, "source": "current",
             "event_name": conf_label(bid), "flight_id": bid, "division_id": None, "flight_name": brackets[bid][1],
             "tz": e.get("local_timezone")}
        games.append(g)
        conf_names[f"ev{bid}"] = conf_label(bid)
    # a team's home conference: its regular league bracket (not Flex)
    for bid, (stage, _, rows) in brackets.items():
        for r in rows:
            sid = r["squad_id"]
            if stage in LEAGUE_STAGES or sid not in team_conf:
                team_conf[sid] = f"ev{bid}"
            names.setdefault(sid, r.get("name") or "Team")
    official = {}
    for bid, (stage, _, rows) in brackets.items():
        if stage not in LEAGUE_STAGES:   # Flex tables also count games outside the bracket: not comparable game by game
            continue
        tab = []
        for r in rows:
            tv = r.get("tiebreaker_values") or {}
            if "points_penalty_shootout" not in tv:
                continue
            tab.append({"id": r["squad_id"], "gp": int(float(tv.get("matches_played") or 0)),
                        "pts": int(float(tv.get("points_penalty_shootout") or 0)), "rank": r.get("position")})
        if tab:
            official[(bid, bid)] = tab
    for f, eid, tname, _ in tournaments():
        games += fest_games(age, set(member), names, f, eid, tname)
    return games, team_conf, names, conf_names, official


def fest_games(age, ours, names, src=FEST, event_id=FEST_EVENT_ID, event_name=FEST_NAME):
    """MLS NEXT Fest games for one age group that involve a team of this pool (`ours` = squad ids),
    as tournament games (conf "event"), one block per Fest bracket (group / knockout round).
    Opponents from the other division get their club name. A game with one slot still open
    (knockout: winner of an earlier game) keeps the known team and shows "TBD" for the other."""
    F = load(src)
    if not F or not ours:
        return []
    ages = {a["id"]: a["name"] for a in F.get("age_groups", [])}
    orgs = {o["id"]: o["name"] for o in F.get("organisations", [])}
    places = {p["id"]: p["name"] for p in F.get("event_locations", [])}
    brackets = {}
    for st in F.get("competition_season_stages", []):
        for b in _stage_brackets(st):
            if ages.get(b.get("age_group_id")) == age:
                stage, bn = st.get("name") or "", b.get("name") or ""
                label = bn if bn.lower().startswith(stage.lower()) else f"{stage} {bn}".strip()
                brackets[b["id"]] = (label, st.get("format"))
    # Knockout paths (Graham, Nov 28): where the file links a game to the next one ("winner goes to game X,
    # home/away"), the whole bracket shows, open slots read "Winner of Game N" (N = MLS NEXT's game number),
    # and the page fills them in as results arrive, like ECNL brackets. Rounds with no such link (Showcase
    # H2H / Consolation: placed by group finish) still show only once MLS NEXT posts both teams.
    evs = [e for e in F.get("events", []) if e.get("competition_bracket_id") in brackets]
    num = {e.get("game_event_id"): int(e["game_key"]) for e in evs if str(e.get("game_key") or "").isdigit()}
    feeder = {}   # (game_event_id, "home"/"away") -> feeding game's number
    for e in evs:
        if e.get("next_game_event_id") and e.get("next_venue_type") in ("home", "away") and e.get("game_event_id") in num:
            feeder[(e["next_game_event_id"], e["next_venue_type"])] = num[e["game_event_id"]]
    linked = {e["competition_bracket_id"] for e in evs if e.get("next_game_event_id")}
    ours_in = {e["competition_bracket_id"] for e in evs if e.get("home_squad_id") in ours or e.get("away_squad_id") in ours}
    out = []
    for e in evs:
        bid = e.get("competition_bracket_id")
        h, a = e.get("home_squad_id"), e.get("away_squad_id")
        if h not in ours and a not in ours and not (bid in linked and bid in ours_in):
            continue
        if bid in linked and not (h and a) and not any((e.get("game_event_id"), s) in feeder for s in ("home", "away") if not (h if s == "home" else a)):
            continue   # an open slot nothing feeds into: nothing to show
        for sid, side in ((h, "home"), (a, "away")):
            if sid and sid not in names:
                names[sid] = (orgs.get(e.get(f"{side}_organisation_id")) or "Team").strip()
        label, fmt = brackets[bid]
        date, tm = _local(e["start_time"], e.get("local_timezone"))
        done = bool(e.get("completed")) and e.get("home_score") is not None and e.get("away_score") is not None and h and a
        venue = places.get(e.get("event_location_id"), "").replace(" - ", " · ", 1)   # "Complex · Field 4", like other tournaments
        zp = next((z for k, z in FEST_ZIP.items() if venue.startswith(k)), None)
        tie_pk = done and e["home_score"] == e["away_score"] and (e.get("home_penalty_shootout_score") or e.get("away_penalty_shootout_score"))
        def slot(sid, side):
            if sid:
                return names.get(sid)
            f = feeder.get((e.get("game_event_id"), side))
            return f"Winner of Game {f}" if f else "TBD"
        out.append({"id": e["id"], "num": num.get(e.get("game_event_id")) if bid in linked else None,
                    "event_id": event_id, "flight": None,
                    "type": "Bracket" if fmt == "knockout" else "Group",
                    "date": date, "time": tm, "home_id": h, "away_id": a,
                    "home": slot(h, "home"), "away": slot(a, "away"),
                    "home_club": e.get("home_organisation_id"), "away_club": e.get("away_organisation_id"),
                    "hs": e.get("home_score") if done else None, "as": e.get("away_score") if done else None,
                    "hpk": e.get("home_penalty_shootout_score") if tie_pk else None,
                    "apk": e.get("away_penalty_shootout_score") if tie_pk else None,
                    "venue": venue, "status": "Final" if done else "", "bad": False,
                    "conf": "event", "neutral": True, "weight_mult": 1.0, "source": "current",
                    "event_name": event_name, "flight_id": bid, "division_id": None, "flight_name": label,
                    "tz": e.get("local_timezone") or "America/Phoenix", "zip": zp})
    return out
