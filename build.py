"""Guldmaskinen: holder øje med Large Radiant Shard på WoW Forever EU PvP.

Sender push via ntfy, når shards er billige (køb) og når prisen er høj (sælg dine farmede eller købte).
Køres af GitHub Actions hvert 20. minut (se .github/workflows/guldmaskinen.yml).
Data: Umbral Market (https://umbralmarket.com/forever), ca. én ny scanning i timen.

Lokal test uden push:  python3 build.py --replay   (afspiller de sidste 7 dage time for time)
"""
import gzip
import json
import os
import statistics
import sys
import time
import urllib.request
import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "site")
CACHE = os.path.join(HERE, ".cache")
API = "https://umbralmarket.com/api/forever/v1"
UA = "Guldmaskinen/2.0 (personal AH tracker)"
HOUSES = {"alliance": 110, "horde": 113}  # EU PvP
TZ = ZoneInfo("Europe/Copenhagen")

ITEM = 11178
NAME = "Large Radiant Shard"

# ---- Reglerne. "Normal" = midterprisen (median) af den billigste pris de sidste 24 timer. ----
CUT = 0.05          # AH tager 5 %
BUY = 0.85          # KØB: billigste pris er mindst 15 % under normal
BUY_RESET = 0.95    # nyt køb-signal først når prisen har været tilbage nær normal
FLIP = 1.12         # SÆLG det købte: prisen er 12 % over din købspris (ca. +6 % efter AH-cut)
HIGH = 1.08         # SÆLG farmede: billigste pris er mindst 8 % over normal
HIGH_RESET = 1.00   # nyt sælg-signal først når prisen har været tilbage under normal
GIVE_UP_H = 36      # når prisen ikke er nået op efter 36 timer, får du besked
FALLING = 0.92      # "markedet falder": sidste døgn er over 8 % under de to døgn før


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def get_json(path, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(API + path, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            return json.loads(raw)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(10 * (i + 1))


def gsc(c):
    """Copper -> '1g 45s' (rundet til hele sølv)."""
    if c is None:
        return "?"
    s = int(round(c / 100))
    g, s = divmod(s, 100)
    return ("%dg %02ds" % (g, s)) if g else ("%ds" % s)


def silver(c, up=False):
    """Rund en pris til hele sølv (op eller ned)."""
    return int(-(-c // 100) * 100) if up else int(c // 100 * 100)


def clock(t):
    return datetime.datetime.fromtimestamp(t, TZ).strftime("%H:%M")


def analyse(points):
    """points: [[ts, minp, ...], ...] timevis, ældste først. Returnerer niveauer ud fra den seneste time."""
    pts = [p for p in points if p[1]]
    t, now = pts[-1][0], pts[-1][1]
    day = [p[1] for p in pts if t - 24 * 3600 <= p[0] < t]
    older = [p[1] for p in pts if t - 72 * 3600 <= p[0] < t - 24 * 3600]
    if len(day) < 12:
        return None
    normal = statistics.median(day)
    trend = normal / statistics.median(older) if len(older) >= 24 else None
    week = [p[1] for p in pts if p[0] >= t - 7 * 86400]
    return {
        "ts": t, "minp": now, "qty": pts[-1][4] if len(pts[-1]) > 4 else None,
        "normal": int(normal), "buy_under": silver(normal * BUY), "high_over": silver(normal * HIGH, up=True),
        "trend": trend, "falling": bool(trend and trend < FALLING),
        "day_low": min(day + [now]), "day_high": max(day + [now]),
        "week_low": min(week), "week_high": max(week),
    }


def step(a, st, now_ts):
    """Én opdatering. Ændrer st (gemt tilstand) og returnerer en liste af push-beskeder (titel, tekst, prioritet, tags)."""
    out = []
    p = a["minp"]
    flip = st.get("flip")

    # 1) Det du har købt: er prisen oppe?
    if flip and p >= flip["sell"]:
        post = max(flip["sell"], p - 1)
        gain = post * (1 - CUT) - flip["buy"]
        out.append(("SÆLG NU: shards er oppe på %s" % gsc(p),
                    "Post de shards, du købte til %s, nu. Sæt dem 1 kobber under den billigste (%s). Det giver ca. +%s pr. stk efter AH-cut. Prisen er også god til dine farmede." % (
                        gsc(flip["buy"]), gsc(p), gsc(gain)),
                    5, ["moneybag"]))
        st["flip"] = None
        st["high_sent"] = True  # samme besked dækker de farmede
    elif flip and now_ts - flip["t"] > GIVE_UP_H * 3600:
        even = silver(flip["buy"] / (1 - CUT), up=True)
        out.append(("Shards er ikke steget endnu",
                    "Efter %d timer er billigste pris %s, og målet var %s. Post til %s og lad dem stå. Sælg ikke under %s, for så taber du på handlen." % (
                        GIVE_UP_H, gsc(p), gsc(flip["sell"]), gsc(max(flip["sell"], p - 1)), gsc(even)),
                    3, ["hourglass"]))
        st["flip"] = None

    # 2) Køb: shards er billige
    if p >= a["normal"] * BUY_RESET:
        st["buy_sent"] = False
    if p <= a["buy_under"] and not st.get("buy_sent"):
        st["buy_sent"] = True
        target = silver(p * FLIP, up=True)
        if st.get("flip"):
            target = max(target, st["flip"]["sell"])
        else:
            st["flip"] = {"buy": p, "sell": target, "t": now_ts}
        warn = " OBS: Prisen er faldet over flere dage, så køb kun det, du har råd til at sidde med et par dage." if a["falling"] else ""
        out.append(("KØB: shards til %s" % gsc(p),
                    "Billigste Large Radiant Shard er %s, normalt %s. Køb dem under %s. Jeg giver besked, når de kan sælges for %s eller mere (ca. +%s pr. stk efter cut). Sælg ikke dine farmede nu.%s" % (
                        gsc(p), gsc(a["normal"]), gsc(a["buy_under"]), gsc(target), gsc(target * (1 - CUT) - p), warn),
                    4, ["shopping_cart"]))

    # 3) Sælg dine farmede: prisen er høj
    if p < a["normal"] * HIGH_RESET:
        st["high_sent"] = False
    if p >= a["high_over"] and not st.get("high_sent"):
        st["high_sent"] = True
        out.append(("SÆLG: shards er høje (%s)" % gsc(p),
                    "Billigste Large Radiant Shard er %s, normalt %s. Post dine farmede shards nu, 1 kobber under den billigste, så du sælger først." % (
                        gsc(p), gsc(a["normal"])),
                    5, ["chart_with_upwards_trend"]))
    return out


def status(a, st):
    if a["minp"] <= a["buy_under"]:
        return "buy"
    if a["minp"] >= a["high_over"] or (st.get("flip") and a["minp"] >= st["flip"]["sell"]):
        return "sell"
    return "wait"


def push(topic, title, message, click, priority=3, tags=None):
    if not topic:
        print("PUSH:", title, "|", message)
        return
    body = json.dumps({"topic": topic, "title": title, "message": message, "click": click,
                       "priority": priority, "tags": tags or []}).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=body,
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        print("push fejlede:", e, file=sys.stderr)


def set_output(key, value):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write("%s=%s\n" % (key, value))
    print("%s=%s" % (key, value))


def fetch(faction):
    return get_json("/history/%d?region=eu&house=%d&period=7d" % (ITEM, HOUSES[faction]))


def replay(faction):
    """Afspil de sidste 7 dage time for time og vis, hvilke beskeder der var kommet."""
    pts = fetch(faction)["points"]
    st = {}
    for i in range(len(pts)):
        a = analyse(pts[:i + 1])
        if not a:
            continue
        for title, msg, *_ in step(a, st, a["ts"]):
            print(datetime.datetime.fromtimestamp(a["ts"], TZ).strftime("%a %d/%m %H:%M"), "|", title, "|", msg)
    print("Åben handel:", st.get("flip"))


def main():
    cfg = load(os.path.join(HERE, "config.json"), {})
    faction = cfg.get("faction", "alliance")
    if "--replay" in sys.argv:
        return replay(faction)
    os.makedirs(CACHE, exist_ok=True)
    os.makedirs(SITE, exist_ok=True)
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    site_url = os.environ.get("SITE_URL", "")
    force = os.environ.get("FORCE") == "1"
    now = int(time.time())

    st_path = os.path.join(CACHE, "shard.json")
    st = load(st_path, {})
    first = not st

    hist = fetch(faction)
    pts = [p for p in hist["points"] if p[1]]
    a = analyse(pts)
    if not a:
        print("For lidt data.")
        set_output("deploy", "false")
        return
    fresh = force or first or st.get("last_ts") != a["ts"]

    msgs = step(a, st, now) if fresh else []
    st["last_ts"] = a["ts"]

    if first:
        s = status(a, st)
        lead = {"buy": "Shards er billige lige nu, så køb.", "sell": "Shards er høje lige nu, så sælg dine farmede.",
                "wait": "Lige nu skal du ikke gøre noget."}[s]
        push(topic, "Guldmaskinen: kun Large Radiant Shard nu",
             "%s Billigste er %s, normalt %s. Du får KØB under %s og SÆLG over %s. Niveauerne følger prisen de sidste 24 timer." % (
                 lead, gsc(a["minp"]), gsc(a["normal"]), gsc(a["buy_under"]), gsc(a["high_over"])),
             site_url, 4, ["gem"])
    else:
        for title, msg, prio, tags in msgs:
            push(topic, title, msg, site_url, prio, tags)

    if fresh:
        chart = [[p[0], p[1]] for p in pts if p[0] >= a["ts"] - 72 * 3600]
        out = dict(a)
        out.update({
            "generated": now, "faction": faction, "item": ITEM, "name": NAME,
            "status": status(a, st), "flip": st.get("flip"), "chart": chart,
            "next_scan": a["ts"] + 3600 + 25 * 60,
            "rules": {"buy": BUY, "high": HIGH, "flip": FLIP, "cut": CUT, "give_up_h": GIVE_UP_H},
            "credit": "Data by Umbral Market", "home": "https://umbralmarket.com/forever",
            "item_url": "https://umbralmarket.com/forever/item/%d" % ITEM,
        })
        save(os.path.join(SITE, "state.json"), out)

    save(st_path, st)
    print("Billigste %s, normal %s, køb under %s, sælg over %s. Ny data: %s. Push: %d." % (
        gsc(a["minp"]), gsc(a["normal"]), gsc(a["buy_under"]), gsc(a["high_over"]), fresh, 1 if first else len(msgs)))
    set_output("deploy", "true" if fresh else "false")


if __name__ == "__main__":
    main()
