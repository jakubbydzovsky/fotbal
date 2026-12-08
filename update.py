# -*- coding: utf-8 -*-
"""
Fotbalový přehled – stahovač dat z Transfermarktu.

Spouštějte 2x denně (12:00 a 0:00) přes Plánovač úloh Windows
(viz nastavit_planovac.bat). Skript stáhne tabulky, střelce a zápasy
a uloží je do data/data.js, které si načte index.html.

Potřebuje jen Python 3.8+ (žádné další balíčky).
"""
import json
import os
import re
import sys
import time
import random
import urllib.request
import urllib.error
from datetime import datetime, date, timedelta
from html.parser import HTMLParser

BASE = "https://www.transfermarkt.com"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
LOG_FILE = os.path.join(DATA_DIR, "update.log")

# id, název, země, skupina (cz/top5/evropa), kód TM, slug TM
LEAGUES = [
    ("cz",  "Chance Liga",        "Česko",      "cz",     "TS1",  "chance-liga"),
    ("eng", "Premier League",     "Anglie",     "top5",   "GB1",  "premier-league"),
    ("esp", "LaLiga",             "Španělsko",  "top5",   "ES1",  "laliga"),
    ("ger", "Bundesliga",         "Německo",    "top5",   "L1",   "bundesliga"),
    ("ita", "Serie A",            "Itálie",     "top5",   "IT1",  "serie-a"),
    ("fra", "Ligue 1",            "Francie",    "top5",   "FR1",  "ligue-1"),
    ("ned", "Eredivisie",         "Nizozemsko", "evropa", "NL1",  "eredivisie"),
    ("por", "Liga Portugal",      "Portugalsko","evropa", "PO1",  "liga-portugal"),
    ("bel", "Jupiler Pro League", "Belgie",     "evropa", "BE1",  "jupiler-pro-league"),
    ("tur", "Süper Lig",          "Turecko",    "evropa", "TR1",  "super-lig"),
    ("sco", "Premiership",        "Skotsko",    "evropa", "SC1",  "scottish-premiership"),
    ("aut", "Bundesliga",         "Rakousko",   "evropa", "A1",   "bundesliga"),
    ("sui", "Super League",       "Švýcarsko",  "evropa", "C1",   "super-league"),
    ("gre", "Super League",       "Řecko",      "evropa", "GR1",  "super-league-1"),
    ("den", "Superliga",          "Dánsko",     "evropa", "DK1",  "superligaen"),
    ("pol", "Ekstraklasa",        "Polsko",     "evropa", "PL1",  "pko-bp-ekstraklasa"),
    ("svk", "Niké liga",          "Slovensko",  "evropa", "SLO1", "nike-liga"),
]

# české názvy klubů (Transfermarkt.com je má anglicky)
CZ_NAMES = [
    ("Prague", "Praha"), ("Plzen", "Plzeň"), ("Kralove", "Králové"),
    ("Mlada Boleslav", "Mladá Boleslav"), ("Banik", "Baník"),
    ("Slovacko", "Slovácko"), ("Karvina", "Karviná"), ("Zlin", "Zlín"),
    ("Ceske Budejovice", "České Budějovice"), ("Pribram", "Příbram"),
    ("Jihlava", "Jihlava"), ("Prostejov", "Prostějov"), ("Vyskov", "Vyškov"),
    ("Chrudim", "Chrudim"), ("Opava", "Opava"), ("Usti", "Ústí"),
]

UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
]


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def season_id(today=None):
    d = today or date.today()
    return d.year if d.month >= 7 else d.year - 1


# ---------------------------------------------------------------- HTTP
def fetch(url, tries=3):
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, headers={
            "User-Agent": random.choice(UAS),
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.8,cs;q=0.6",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                html = r.read().decode("utf-8", "replace")
            time.sleep(1.2 + random.random())          # šetrně k serveru
            return html
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(4 * (i + 1))
    raise RuntimeError(f"Nelze stáhnout {url}: {last}")


# ---------------------------------------------------------------- mini DOM
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "source", "track", "wbr"}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.children, self.parent = tag, attrs, [], parent

    def cls(self):
        return (self.attrs.get("class") or "").split()

    def has(self, c):
        return c in self.cls()

    def kids(self, tag=None):
        return [c for c in self.children if isinstance(c, Node) and (tag is None or c.tag == tag)]

    def iter(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.iter()

    def find_all(self, tag=None, cls=None, pred=None):
        out = []
        for n in self.iter():
            if tag and n.tag != tag:
                continue
            if cls and cls not in n.cls():
                continue
            if pred and not pred(n):
                continue
            out.append(n)
        return out

    def find(self, tag=None, cls=None, pred=None):
        r = self.find_all(tag, cls, pred)
        return r[0] if r else None

    def text(self):
        parts = []

        def walk(n):
            if n.tag in ("script", "style"):
                return
            for c in n.children:
                if isinstance(c, str):
                    parts.append(c)
                else:
                    walk(c)
        walk(self)
        return re.sub(r"\s+", " ", "".join(parts).replace("\xa0", " ")).strip()


class Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, dict(attrs), self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, dict(attrs), self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse(html):
    b = Builder()
    b.feed(html)
    return b.root


# ---------------------------------------------------------------- helpers
def club_id(href):
    m = re.search(r"/verein/(\d+)", href or "")
    return int(m.group(1)) if m else None


def to_int(s, default=0):
    m = re.search(r"-?\d+", s or "")
    return int(m.group(0)) if m else default


def nice_name(name, lg_id):
    if lg_id == "cz" and name:
        for a, b in CZ_NAMES:
            name = name.replace(a, b)
    return name


def img_src(img):
    if img is None:
        return None
    src = img.attrs.get("data-src") or img.attrs.get("src") or ""
    return None if src.startswith("data:") else src


# ---------------------------------------------------------------- tabulka
def get_table(lg, season):
    lid, _, _, _, code, slug = lg
    doc = parse(fetch(f"{BASE}/{slug}/tabelle/wettbewerb/{code}/saison_id/{season}"))
    table = doc.find("table", "items")
    if not table:
        raise RuntimeError("tabulka nenalezena")
    tbody = table.find("tbody")
    rows = []
    for tr in tbody.kids("tr"):
        tds = tr.kids("td")
        if len(tds) < 9:
            continue
        link = None
        for td in tds[1:3]:
            a = td.find("a", pred=lambda n: club_id(n.attrs.get("href")))
            if a and (a.attrs.get("title") or a.text()):
                link = a
                if a.text():
                    break
        style = tds[0].attrs.get("style", "")
        m = re.search(r"background-color:\s*(#[0-9a-fA-F]{3,6})", style)
        last7 = [td.text() for td in tds[-7:]]
        gf, ga = (last7[4].split(":") + ["0"])[:2]
        full = link.attrs.get("title") or link.text()
        rows.append({
            "pos": to_int(tds[0].text()),
            "id": club_id(link.attrs.get("href")),
            "team": nice_name(full, lid),
            "short": nice_name(link.text() or full, lid),
            "logo": img_src(tds[1].find("img")),
            "p": to_int(last7[0]), "w": to_int(last7[1]), "d": to_int(last7[2]),
            "l": to_int(last7[3]), "gf": to_int(gf), "ga": to_int(ga),
            "gd": to_int(last7[5]), "pts": to_int(last7[6]),
            "zone": m.group(1) if m else None,
        })
    if not rows:
        raise RuntimeError("tabulka je prázdná")
    return rows


# ---------------------------------------------------------------- střelci
def get_scorers(lg, season, limit=20):
    lid, _, _, _, code, slug = lg
    doc = parse(fetch(f"{BASE}/{slug}/torschuetzenliste/wettbewerb/{code}/saison_id/{season}"))
    table = doc.find("table", "items")
    if not table:
        return []
    out = []
    for tr in table.find("tbody").kids("tr"):
        tds = tr.kids("td")
        if len(tds) < 5:
            continue
        p = tr.find("a", pred=lambda n: "/profil/spieler/" in (n.attrs.get("href") or ""))
        c = tr.find("a", pred=lambda n: "/verein/" in (n.attrs.get("href") or ""))
        pos_td = tr.find("table", "inline-table")
        position = ""
        if pos_td:
            trs = pos_td.find_all("tr")
            if len(trs) > 1:
                position = trs[1].text()
        out.append({
            "rank": to_int(tds[0].text(), None) if tds[0].text() else None,
            "name": p.text() if p else "?",
            "pos": position,
            "club": nice_name(c.attrs.get("title", "") if c else "", lid),
            "clubId": club_id(c.attrs.get("href")) if c else None,
            "logo": img_src(c.find("img")) if c else None,
            "apps": to_int(tds[-2].text()),
            "goals": to_int(tds[-1].text()),
        })
        if len(out) >= limit:
            break
    # doplnit pořadí u sdílených míst
    last = 1
    for s in out:
        if s["rank"]:
            last = s["rank"]
        else:
            s["rank"] = last
    return out


# ---------------------------------------------------------------- zápasy
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*([AP]M)?", re.I)


def parse_minute(s):
    m = re.search(r"(\d+)'?\s*(?:\+\s*(\d+))?", s or "")
    if not m:
        return None, ""
    base, add = int(m.group(1)), int(m.group(2) or 0)
    return base + add / 100.0, (f"{base}+{add}'" if add else f"{base}'")


def event_type(title):
    t = (title or "").lower()
    if "own" in t:
        return "og"
    if "penalty" in t and ("miss" in t or "saved" in t):
        return "penmiss"
    if "penalty" in t:
        return "pen"
    if "goal" in t:
        return "goal"
    if "red" in t:          # red card i yellow-red
        return "red"
    if "yellow" in t:
        return "yellow"
    return None


def get_matchday(lg, season, md=None):
    lid, _, _, _, code, slug = lg
    url = f"{BASE}/{slug}/spieltag/wettbewerb/{code}/saison_id/{season}"
    if md:
        url += f"/spieltag/{md}"
    doc = parse(fetch(url))
    sel = doc.find("select", pred=lambda n: n.attrs.get("name") == "spieltag")
    current, options = None, []
    if sel:
        for o in sel.kids("option"):
            v = to_int(o.attrs.get("value"), None)
            if v:
                options.append(v)
                if "selected" in o.attrs:
                    current = v
    current = md or current
    matches = []
    for box in doc.find_all("div", "box"):
        res_td = box.find("td", "spieltagsansicht-ergebnis")
        if not res_td:
            continue
        head = res_td.parent
        names = [td for td in head.kids("td") if td.has("spieltagsansicht-vereinsname") and td.has("hide-for-small")]
        if len(names) < 2:
            names = [td for td in head.kids("td") if td.has("spieltagsansicht-vereinsname")][::2]
        if len(names) < 2:
            continue

        def team(td):
            a = td.find("a", pred=lambda n: club_id(n.attrs.get("href")))
            tp = td.find("span", "tabellenplatz")
            return {
                "id": club_id(a.attrs.get("href")) if a else None,
                "name": nice_name((a.attrs.get("title") if a else None) or (a.text() if a else "?"), lid),
                "short": nice_name(a.text() if a else "?", lid),
                "pos": to_int(tp.text(), None) if tp else None,
            }
        home, away = team(names[0]), team(names[-1])
        logos = [img_src(i) for i in head.find_all("img")]
        logos = [l for l in logos if l and "/wappen/" in l]
        home["logo"] = logos[0] if logos else None
        away["logo"] = logos[-1] if logos else None

        mr = res_td.find("span", "matchresult")
        rtxt = mr.text() if mr else res_td.text()
        finished = bool(mr and mr.has("finished"))
        live = bool(mr and (mr.has("live") or mr.has("liveresult")))
        sm = re.match(r"\s*(\d+):(\d+)", rtxt)
        hs, as_ = (int(sm.group(1)), int(sm.group(2))) if sm else (None, None)
        rep = res_td.find("a")
        mid = to_int(rep.attrs.get("href"), None) if rep else None

        # datum, čas, rozhodčí, diváci
        dt, tm, ref, att = None, None, None, None
        for tr in box.find("tbody").kids("tr") if box.find("tbody") else []:
            if tr is head:
                continue
            da = tr.find("a", pred=lambda n: "datum/" in (n.attrs.get("href") or ""))
            if da and not dt:
                m = re.search(r"datum/(\d{4}-\d{2}-\d{2})", da.attrs["href"])
                dt = m.group(1) if m else None
                tmm = TIME_RE.search(tr.text().split("-")[-1] if "-" in tr.text() else tr.text())
                if tmm:
                    h, mi, ap = int(tmm.group(1)), tmm.group(2), (tmm.group(3) or "").upper()
                    if ap == "PM" and h < 12:
                        h += 12
                    if ap == "AM" and h == 12:
                        h = 0
                    tm = f"{h:02d}:{mi}"
            ra = tr.find("a", pred=lambda n: "/schiedsrichter/" in (n.attrs.get("href") or ""))
            if ra:
                ref = ra.attrs.get("title") or ra.text()
            if tr.find("span", "icon-zuschauer-zahl"):
                att = to_int(tr.text().replace(".", "").replace(",", ""), None)

        events = []
        for tr in box.find_all("tr", "spieltagsansicht-aktionen"):
            tds = tr.kids("td")
            if len(tds) < 5:
                continue
            icon = tr.find("span", "icons_sprite")
            title = icon.attrs.get("title", "") if icon else ""
            typ = event_type(re.sub(r"^Minute[^:]*:\s*", "", title))
            if not typ:
                continue
            side = "h" if tds[0].text() else "a"
            minute_txt = tds[1].text() if side == "h" else tds[3].text()
            if not minute_txt:
                minute_txt = title
            mval, mdisp = parse_minute(minute_txt)
            pa = tr.find("a", pred=lambda n: "/profil/spieler/" in (n.attrs.get("href") or ""))
            sc = tds[2].text()
            events.append({
                "t": typ, "s": side, "m": mval, "md": mdisp,
                "p": (pa.attrs.get("title") or pa.text()) if pa else "",
                "sc": sc if re.match(r"\d+:\d+", sc) else "",
            })
        events.sort(key=lambda e: (e["m"] is None, e["m"] or 0))
        matches.append({
            "id": mid, "date": dt, "time": tm, "home": home, "away": away,
            "hs": hs, "as": as_, "finished": finished, "live": live,
            "ref": ref, "att": att, "events": events,
        })
    return {"md": current, "options": options, "matches": matches}


def get_rounds(lg, season):
    """Vrátí poslední odehrané kolo a nejbližší kolo."""
    cur = get_matchday(lg, season)
    md, opts = cur["md"], cur["options"]
    n_fin = sum(1 for m in cur["matches"] if m["finished"])
    n_all = len(cur["matches"]) or 1
    last, nxt = None, None
    if n_fin == n_all:
        last = cur
        if md and md + 1 in opts:
            nxt = get_matchday(lg, season, md + 1)
    elif n_fin == 0:
        nxt = cur
        if md and md - 1 in opts:
            last = get_matchday(lg, season, md - 1)
    else:                       # kolo právě probíhá
        last = cur
        if md and md - 1 in opts:
            prev = get_matchday(lg, season, md - 1)
            # dohrávky z předchozího kola nás nezajímají – stačí aktuální
            last["prev"] = prev
    return last, nxt


# ---------------------------------------------------------------- zajímavosti
GROUP_W = {"cz": 1.2, "top5": 1.0, "evropa": 0.85}


def score_line(m):
    return f"{m['home']['short']} {m['hs']}:{m['as']} {m['away']['short']}"


def analyse_match(m, lg):
    lid, lname, country, group = lg[0], lg[1], lg[2], lg[3]
    out = []
    if not m["finished"] or m["hs"] is None:
        return out
    H, A = m["home"], m["away"]
    hs, as_ = m["hs"], m["as"]
    total, margin = hs + as_, abs(hs - as_)
    ev = m["events"]
    team_of = {"h": H, "a": A}

    def add(kind, icon, title, text, score):
        out.append({"league": lid, "leagueName": lname, "country": country,
                    "group": group, "kind": kind, "icon": icon, "title": title,
                    "text": text, "match": score_line(m), "date": m["date"],
                    "score": round(score * GROUP_W.get(group, 1), 1)})

    # góly hráčů
    goals = {}
    for e in ev:
        if e["t"] in ("goal", "pen") and e["p"]:
            goals.setdefault((e["p"], e["s"]), []).append(e)
    for (p, s), gl in goals.items():
        n = len(gl)
        if n >= 3:
            word = {3: "hattrick", 4: "čtyři góly", 5: "pět gólů"}.get(n, f"{n} gólů")
            mins = [g["m"] for g in gl if g["m"] is not None]
            fast = len(mins) >= 3 and (mins[2] - mins[0]) <= 15
            pens = sum(1 for g in gl if g["t"] == "pen")
            extra = []
            if fast:
                extra.append(f"stihl to během {int(mins[2] - mins[0])} minut")
            if pens:
                extra.append(f"z toho {pens}× z penalty")
            add("hattrick", "⚽", f"{p}: {word}",
                f"{p} ({team_of[s]['short']}) – {', '.join(g['md'] for g in gl)}"
                + (f"; {', '.join(extra)}" if extra else "") + ".",
                90 + (n - 3) * 25 + (15 if fast else 0))

    if margin >= 4:
        w = H if hs > as_ else A
        l = A if hs > as_ else H
        add("debakl", "💥", f"Debakl: {w['short']} – {l['short']}",
            f"Jednoznačná záležitost – výhra rozdílem {margin} gólů.",
            50 + margin * 6)
    if total >= 7:
        add("prestrelka", "🎆", f"Přestřelka se {total} góly", f"V zápase padlo {total} branek.", 50 + total * 2)

    # průběh skóre – obraty a pozdní drama
    h = a = 0
    min_diff = {"h": 0, "a": 0}
    late = None
    for e in ev:
        if e["t"] in ("goal", "pen", "og"):
            scorer_side = e["s"]
            if e["t"] == "og":       # TM uvádí vlastňák u týmu, kterému se gól připsal
                pass
            if e["sc"]:
                nh, na = [int(x) for x in e["sc"].split(":")]
            else:
                nh, na = (h + 1, a) if scorer_side == "h" else (h, a + 1)
            before = (h > a) - (h < a)
            h, a = nh, na
            after = (h > a) - (h < a)
            min_diff["h"] = min(min_diff["h"], h - a)
            min_diff["a"] = min(min_diff["a"], a - h)
            if e["m"] is not None and e["m"] >= 88 and before != after:
                late = e
    if hs != as_:
        ws = "h" if hs > as_ else "a"
        deficit = -min_diff[ws]
        if deficit >= 2:
            add("obrat", "🔄", f"Obrat: {team_of[ws]['short']}",
                f"Tým {team_of[ws]['short']} otočil zápas, ve kterém už prohrával o {deficit} {'góly' if deficit < 5 else 'gólů'}.",
                85 + deficit * 10)
    else:
        for s in ("h", "a"):
            if -min_diff[s] >= 2:
                add("obrat", "🔄", f"Smazané manko: {team_of[s]['short']}",
                    f"Tým {team_of[s]['short']} dotáhl vícególové manko alespoň na remízu.", 60)
    if late:
        add("drama", "⏱️", f"Drama v {late['md']}",
            f"{late['p'] or 'Gól'} ({team_of[late['s']]['short']}) změnil výsledek v {late['md']}." if late["p"] else
            f"Rozhodující gól padl v {late['md']}.", 62)

    reds = [e for e in ev if e["t"] == "red"]
    if len(reds) >= 2:
        add("karty", "🟥", f"{len(reds)} červené karty",
            "Vyloučení: " + ", ".join(f"{e['p']} ({e['md']})" for e in reds) + ".", 40 + len(reds) * 8)
    elif reds and reds[0]["m"] is not None and reds[0]["m"] <= 20:
        e = reds[0]
        add("karty", "🟥", f"Červená už v {e['md']}",
            f"{e['p']} ({team_of[e['s']]['short']}) šel předčasně pod sprchy.", 45)
    ogs = [e for e in ev if e["t"] == "og"]
    if len(ogs) >= 2:
        add("bizar", "🙈", f"{len(ogs)} vlastní góly", "Smolaři: " + ", ".join(e["p"] for e in ogs if e["p"]) + ".", 55 + len(ogs) * 8)
    pens = [e for e in ev if e["t"] in ("pen", "penmiss")]
    if len(pens) >= 3:
        add("bizar", "🎯", f"{len(pens)} penalty v jednom zápase", "Rozhodčí měl hodně práce u bílé tečky.", 45)

    # překvapení podle tabulky
    if H["pos"] and A["pos"] and hs != as_:
        w, l = (H, A) if hs > as_ else (A, H)
        if w["pos"] - l["pos"] >= 8:
            add("prekvapeni", "😲", f"Překvapení: {w['short']} – {l['short']}",
                f"{w['pos']}. tým tabulky přehrál {l['pos']}. tým.", 45 + (w["pos"] - l["pos"]) * 2)
    return out


def preview_items(nxt, lg):
    out = []
    if not nxt:
        return out
    for m in nxt["matches"]:
        if m["finished"]:
            continue
        hp, ap = m["home"]["pos"], m["away"]["pos"]
        if hp and ap and hp <= 4 and ap <= 4:
            out.append({"league": lg[0], "leagueName": lg[1], "country": lg[2], "group": lg[3],
                        "kind": "slagr", "icon": "🔥",
                        "title": f"Šlágr: {m['home']['short']} – {m['away']['short']}",
                        "text": f"{hp}. proti {ap}. týmu tabulky" + (f", {fmt_date(m['date'])} {m['time'] or ''}" if m["date"] else "") + ".",
                        "match": "", "date": m["date"],
                        "score": round((40 - hp - ap) * GROUP_W.get(lg[3], 1), 1)})
    return out


def fmt_date(d):
    try:
        x = datetime.strptime(d, "%Y-%m-%d")
        return f"{x.day}. {x.month}."
    except Exception:
        return d or ""


def table_items(table, scorers, lg):
    if not table or len(table) < 2:
        return []
    a, b = table[0], table[1]
    gap = a["pts"] - b["pts"]
    txt = f"{a['short']} vede o {gap} {'bod' if gap == 1 else 'body' if 2 <= gap <= 4 else 'bodů'} před {b['short']}." if gap else \
        f"{a['short']} a {b['short']} mají shodně {a['pts']} bodů."
    if scorers:
        s = scorers[0]
        txt += f" Nejlepší střelec: {s['name']} ({s['goals']})."
    return [{"league": lg[0], "leagueName": lg[1], "country": lg[2], "group": lg[3],
             "kind": "cela", "icon": "👑", "title": f"{lg[2]}: čelo tabulky", "text": txt,
             "match": "", "date": None, "score": 0}]


# ---------------------------------------------------------------- hlavní běh
def load_previous():
    p = os.path.join(DATA_DIR, "data.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def main(only=None):
    os.makedirs(DATA_DIR, exist_ok=True)
    season = season_id()
    prev = load_previous()
    prev_leagues = {l["id"]: l for l in prev.get("leagues", [])}
    log(f"Start aktualizace, sezóna {season}/{season + 1}")
    leagues, news, leaders = [], [], []
    for lg in LEAGUES:
        if only and lg[0] not in only:
            if lg[0] in prev_leagues:
                leagues.append(prev_leagues[lg[0]])
            continue
        entry = {"id": lg[0], "name": lg[1], "country": lg[2], "group": lg[3],
                 "code": lg[4], "season": f"{season}/{str(season + 1)[2:]}",
                 "url": f"{BASE}/{lg[5]}/startseite/wettbewerb/{lg[4]}"}
        errors = []
        try:
            entry["table"] = get_table(lg, season)
        except Exception as e:
            errors.append(f"tabulka: {e}")
        try:
            entry["scorers"] = get_scorers(lg, season)
        except Exception as e:
            errors.append(f"střelci: {e}")
        try:
            last, nxt = get_rounds(lg, season)
            entry["last"] = last
            entry["next"] = nxt
        except Exception as e:
            errors.append(f"zápasy: {e}")
        # při chybě použij starší data
        old = prev_leagues.get(lg[0], {})
        for k in ("table", "scorers", "last", "next"):
            if k not in entry and k in old:
                entry[k] = old[k]
                entry.setdefault("stale", []).append(k)
        entry["errors"] = errors
        log(f"{lg[2]:12s} {lg[1]:20s} "
            f"tab={len(entry.get('table') or [])} střelci={len(entry.get('scorers') or [])} "
            f"zápasy={len((entry.get('last') or {}).get('matches', []))}"
            + (f"  CHYBY: {'; '.join(errors)}" if errors else ""))
        leagues.append(entry)

    for entry in leagues:
        lg = next(l for l in LEAGUES if l[0] == entry["id"])
        last = entry.get("last") or {}
        cutoff = (date.today() - timedelta(days=9)).isoformat()
        for m in last.get("matches", []):
            if m.get("date") and m["date"] < cutoff:
                continue
            news.extend(analyse_match(m, lg))
        news.extend(preview_items(entry.get("next"), lg))
        leaders.extend(table_items(entry.get("table"), entry.get("scorers"), lg))

    news.sort(key=lambda x: -x["score"])
    data = {
        "updated": datetime.now().isoformat(timespec="seconds"),
        "season": f"{season}/{season + 1}",
        "source": "Transfermarkt",
        "leagues": leagues,
        "news": news[:40],
        "leaders": leaders,
    }
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    tmp = os.path.join(DATA_DIR, "data.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(js)
    os.replace(tmp, os.path.join(DATA_DIR, "data.json"))
    with open(os.path.join(DATA_DIR, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.FOTBAL_DATA = " + js + ";\n")
    ok = sum(1 for l in leagues if not l.get("errors"))
    log(f"Hotovo: {ok}/{len(leagues)} lig bez chyb, {len(news)} zajímavostí.")


if __name__ == "__main__":
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    main(only or None)
