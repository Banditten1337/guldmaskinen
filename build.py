"""Guldmaskinen sky-job: henter AH-priser, finder flips, skriver site/state.json og sender push via ntfy.

Køres af GitHub Actions hvert 20. minut (se .github/workflows/guldmaskinen.yml).
Data: Umbral Market (https://umbralmarket.com/forever), ca. én ny scanning i timen.
"""
import datetime
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "site")
CACHE = os.path.join(HERE, ".cache")
API = "https://umbralmarket.com/api/forever/v1"
UA = "Guldmaskinen/1.0 (personal AH dashboard)"
HOUSES = {"alliance": 110, "horde": 113}  # EU PvP (sæt A)
TZ = ZoneInfo("Europe/Copenhagen")
KEEP_HOURS = 28 * 24  # 4 ugers timepriser: jo længere, jo sikrere test
SEED_ITEMS = 320
os.makedirs(CACHE, exist_ok=True)
os.makedirs(SITE, exist_ok=True)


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
            with urllib.request.urlopen(req, timeout=90) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            return json.loads(raw)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(10 * (i + 1))


def today_start_utc():
    n = datetime.datetime.now(datetime.timezone.utc)
    return int(datetime.datetime(n.year, n.month, n.day, tzinfo=datetime.timezone.utc).timestamp())


def push(topic, title, message, click, priority=3, tags=None):
    if not topic:
        print("PUSH (ingen topic):", title, "|", message)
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


def hh(h):
    return "%02d" % (h % 24)


def pick_qty(d, budget):
    """Hvor mange stk: højst hvad der sælges på ca. et halvt døgn, 60 % af budgettet, halv mængde op til en begivenhed."""
    qty = min(d["qty_cap"], int((budget * 0.6) // max(d["buy_under"], 1)))
    return qty // 2 if d.get("event") else qty


# ---------- timepriser (til nat/dag-mønstre) ----------

def store_load(f):
    """data[id][time] = [markedspris, antal på AH] (antal kan mangle i gamle data)."""
    s = load(os.path.join(CACHE, "hourly_%s.json" % f), {"ts": [], "v": {}})
    data = {}
    for sid, vals in s.get("v", {}).items():
        qs = s.get("q", {}).get(sid) or [None] * len(vals)
        data[sid] = {t: [v, q] for t, v, q in zip(s["ts"], vals, qs) if v}
    return data


def store_save(f, data):
    cutoff = int(time.time()) - KEEP_HOURS * 3600
    ts = sorted({t for d in data.values() for t in d if t >= cutoff})
    v, q = {}, {}
    for sid, d in data.items():
        row = [d.get(t) for t in ts]
        if any(row):
            v[sid] = [x[0] if x else None for x in row]
            q[sid] = [x[1] if x else None for x in row]
    obj = {"ts": ts, "v": v, "q": q}
    save(os.path.join(CACHE, "hourly_%s.json" % f), obj)
    return obj


def store_add_scan(data, items_payload, items):
    hour = int(items_payload["ts"]) // 3600 * 3600
    for iid, it in items.items():
        if (it["sold_per_day"] or 0) >= 50 and (it["mkt"] or 0) >= 200:
            data.setdefault(str(iid), {})[hour] = [it["mkt"], it.get("qty")]


def store_seed(data, items, house):
    """Første gang: hent en uges timepriser for de mest handlede varer, så mønstrene kan ses med det samme."""
    liquid = [it for it in items.values() if (it["sold_per_day"] or 0) >= 100 and (it["mkt"] or 0) >= 200]
    liquid.sort(key=lambda it: -(it["sold_per_day"] * it["mkt"]))
    n = 0
    week = int(time.time()) - 6 * 86400
    for it in liquid[:SEED_ITEMS]:
        old = data.get(str(it["id"]), {})
        if any(t < week and x[1] is not None for t, x in old.items()):
            continue  # har allerede en uges historik med antal
        try:
            h = get_json("/history/%d?region=eu&house=%d&period=7d" % (it["id"], house), tries=2)
        except Exception:
            continue
        d = data.setdefault(str(it["id"]), {})
        for p in h.get("points", []):
            if p[2]:
                t = int(p[0]) // 3600 * 3600
                if t not in d or d[t][1] is None:
                    d[t] = [p[2], p[4] if len(p) > 4 else None]
        n += 1
        time.sleep(0.4)
    print("Seedede timepriser for %d varer" % n)


# ---------- hovedprogram ----------

def main():
    cfg = load(os.path.join(HERE, "config.json"), {})
    faction = cfg.get("faction", "alliance")
    budget = float(cfg.get("budget_g", 1000)) * 10000
    min_total = float(cfg.get("min_total_g", 3)) * 10000
    holdings = load(os.path.join(HERE, "holdings.json"), [])
    if not isinstance(holdings, list):
        holdings = []
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    site_url = os.environ.get("SITE_URL", "")
    now = time.time()

    events = []
    for e in load(os.path.join(HERE, "events.json"), []):
        try:
            ev = dict(e)
            ev["start"] = int(datetime.datetime.fromisoformat(e["start"].replace("Z", "+00:00")).timestamp())
            ev["end"] = int(datetime.datetime.fromisoformat(e["end"].replace("Z", "+00:00")).timestamp()) if e.get("end") else ev["start"] + 72 * 3600
            events.append(ev)
        except (KeyError, ValueError, TypeError):
            continue
    prev = load(os.path.join(CACHE, "last.json"), {})
    first_run = not prev
    seen = load(os.path.join(CACHE, "notified.json"), {})
    seen = {k: v for k, v in seen.items() if now - v < 20 * 3600}
    alerts = []

    hold_hash = hashlib.sha1(json.dumps(holdings, sort_keys=True).encode()).hexdigest()
    code_hash = hashlib.sha1(b"".join(open(os.path.join(HERE, n), "rb").read() for n in ("engine.py", "build.py", "events.json") if os.path.exists(os.path.join(HERE, n)))).hexdigest()
    info = get_json("/houses?region=eu")
    pvp = next(s for s in info["sets"] if s["set"] == "A")
    scanned = {f: pvp["scanned"].get(f) for f in HOUSES}
    force = os.environ.get("FORCE") == "1"
    fresh = (force or prev.get("scanned") != scanned or prev.get("holdings") != hold_hash
             or prev.get("code") != code_hash or not os.path.exists(os.path.join(CACHE, "state.json")))

    if fresh:
        today = today_start_utc()
        H = {}
        out = {"generated": int(now), "factions": {}, "credit": "Data by Umbral Market",
               "home": "https://umbralmarket.com/forever"}
        for f, hid in HOUSES.items():
            items_payload = get_json("/items?region=eu&set=A&faction=%s" % f)
            hist = get_json("/history?region=eu&house=%d" % hid)
            items = E._rows(items_payload)
            H[f] = {"items": items, "past": E._past_days(hist, today), "today": E.today_values(hist, today)}
            store = store_load(f)
            if f == faction and not prev.get("seeded3_" + f):
                store_seed(store, items, hid)
                prev["seeded3_" + f] = True
            store_add_scan(store, items_payload, items)
            store_obj = store_save(f, store)
            timing, index = E.find_timing(items, store_obj, TZ)
            dips = E.find_dips(items, store_obj, TZ, budget=budget)[:60]
            out["factions"][f] = {
                "updated": items_payload.get("ts"), "scanned": items_payload.get("scanned"),
                "next_scan": (items_payload.get("ts") or 0) + 3600 + 25 * 60,
                "dips": dips, "top": E.pick_top(dips, events, now),
                "timing": timing[:40], "index": index,
                "hours_tracked": len(store_obj["ts"]),
            }
            time.sleep(1)
        out["events"] = [e for e in events if e["end"] >= now and e["start"] <= now + 14 * 86400]
        save(os.path.join(SITE, "state.json"), out)
        save(os.path.join(CACHE, "state.json"), out)

        # køb nu: en af dagens 3 er nede under købsprisen
        items_f = H[faction]["items"]
        open_dips = prev.get("open_dips", {})
        top = out["factions"][faction]["top"]
        top_ids = {d["id"] for d in top}
        for d in top:
            if not d["in_dip"] or str(d["id"]) in open_dips or d["risk"]:
                continue
            qty = pick_qty(d, budget)
            if qty < 1 or d["profit"] * qty < min_total:
                continue
            key = "dip:%s" % d["id"]
            if key in seen:
                continue  # højst ét køb-signal pr. vare pr. døgn
            seen[key] = now
            open_dips[str(d["id"])] = {"name": d["name"], "buy": d["buy_under"], "sell": d["sell"],
                                       "min_sell": d["min_sell"], "hours": d["hours"], "qty": qty, "t": now,
                                       "sell_from": d["sell_from"], "sell_to": d["sell_to"]}
            alerts.append(("Køb nu: %s" % d["name"],
                           "1) Køb op til %d stk under %s nu. 2) Post til %s, den plejer at toppe kl. %s–%s. Jeg giver besked, så snart prisen er der, også før tid. 3) Ca. +%s i alt. Testet: solgt i toppen %d af %d gange, %+d %% i snit efter cut.%s" % (
                               qty, E.gsc(d["buy_under"]), E.gsc(d["sell"]), hh(d["sell_from"]), hh(d["sell_to"]),
                               E.gsc(d["profit"] * qty), round(d["success"] * d["n"]), d["n"], round(d["exp"] * 100),
                               (" OBS: " + d["warn"][0]) if d["warn"] else ""),
                           ["chart_with_downwards_trend"]))
        # salgsvagt for det, du har købt på et signal
        for sid, o in list(open_dips.items()):
            it = items_f.get(int(sid))
            age = (now - o["t"]) / 3600
            if it and it["minp"] and now - o["t"] > 1800 and it["minp"] >= o["sell"]:
                post = max(o["sell"], int(it["minp"] * (1 - E.UNDERCUT)))
                early = age < o["hours"] * 0.8
                alerts.append(("Sælg nu: %s" % o["name"],
                               "Prisen er oppe%s: billigste er %s. Post dine %s til %s nu. Ca. +%s pr. stk efter cut." % (
                                   " før forventet" if early else "", E.gsc(it["minp"]),
                                   o["name"], E.gsc(post), E.gsc(post * (1 - E.FACTION_CUT) - o["buy"])),
                               ["chart_with_upwards_trend"]))
                del open_dips[sid]
            elif it and it["minp"] and not o.get("warned") and (it["mkt"] or it["minp"]) < o["buy"] * 0.85:
                o["warned"] = True
                alerts.append(("Advarsel: %s" % o["name"],
                               "Prisen opfører sig ikke normalt (billigste %s, du købte under %s). Det kan være en patch, en ny drop rate eller en stor dump. Køb ikke flere. Post til %s og lad dem stå, og sælg ikke under %s." % (
                                   E.gsc(it["minp"]), E.gsc(o["buy"]), E.gsc(o["sell"]), E.gsc(o["min_sell"])),
                               ["warning"]))
            elif age > 40:
                alerts.append(("%s er ikke solgt endnu" % o["name"],
                               "Prisen er ikke nået op efter %d timer. Post til %s og lad dem stå, eller vent. Sælg ikke under %s, så taber du." % (
                                   age, E.gsc(o["sell"]), E.gsc(o["min_sell"])),
                               ["hourglass"]))
                del open_dips[sid]
        prev["open_dips"] = open_dips
        # varer du har, der skal sælges
        for h in holdings:
            try:
                hh_ = {"id": int(h["id"]), "price": int(h["price"])}
                adv = E.advise_holding(hh_, H[faction]["items"], H[faction]["past"], E.FACTION_CUT)
            except (KeyError, TypeError, ValueError):
                continue
            if adv["status"] != "sell":
                continue
            key = "sell:%s:%d" % (h.get("uid"), adv["post"] // 100)
            if key not in seen:
                seen[key] = now
                alerts.append(("Sælg nu: %s" % h.get("name", "vare"), adv["text"], ["chart_with_upwards_trend"]))
    else:
        out = load(os.path.join(CACHE, "state.json"), {})
        print("Ingen ny scanning siden sidst.")

    # faste tidspunkter (tjekkes hver kørsel, uafhængigt af nye scanninger)
    local = datetime.datetime.now(TZ)
    fz = (out.get("factions") or {}).get(faction) or {}
    top = fz.get("top", [])
    # kl. 20: aftenens plan
    if local.hour == 20 and top and "plan:%s" % local.date() not in seen:
        seen["plan:%s" % local.date()] = now
        lines = []
        for i, d in enumerate(top):
            qty = pick_qty(d, budget)
            lines.append("%s%d) %s: køb under %s (billigst kl. %s–%s), sælg for %s (top kl. %s–%s). Ca. +%s på %d stk." % (
                "MIT BUD " if i == 0 else "", i + 1, d["name"], E.gsc(d["buy_under"]), hh(d["buy_from"]), hh(d["buy_to"]),
                E.gsc(d["sell"]), hh(d["sell_from"]), hh(d["sell_to"]), E.gsc(d["profit"] * qty), qty))
        warn = next((w for d in top for w in d.get("warn", [])), "")
        alerts.append(("Aftenens 3 at stocke op på", "\n".join(lines) + ("\nOBS: " + warn if warn else "") +
                       "\nDu får 'Køb nu', når prisen er under købsprisen.", ["crescent_moon"]))
    # når salgstiden starter: husk at poste
    for sid, o in (prev.get("open_dips") or {}).items():
        if o.get("sell_from") is not None and local.hour == o["sell_from"] and now - o["t"] > 4 * 3600:
            key = "post:%s:%s" % (sid, local.date())
            if key not in seen:
                seen[key] = now
                alerts.append(("Post nu: %s" % o["name"],
                               "Nu starter tidsrummet, hvor %s plejer at toppe (kl. %s–%s). Post dine til %s, hvis du ikke allerede har. Sælg ikke under %s." % (
                                   o["name"], hh(o["sell_from"]), hh(o["sell_to"]), E.gsc(o["sell"]), E.gsc(o["min_sell"])),
                               ["alarm_clock"]))
    # dagen før en kendt begivenhed (raid, patch)
    for e in events:
        if 0 < e["start"] - now <= 24 * 3600:
            key = "event:%s" % e["start"]
            if key not in seen and not prev.get(key):
                prev[key] = True
                alerts.append(("I morgen: " + e["title"], e["note"], ["warning"]))

    if first_run:
        f0 = (out.get("factions") or {}).get(faction) or {}
        push(topic, "Guldmaskinen er klar",
             "Du får besked her, når en vare dykker under sit købsniveau, og igen når prisen er tilbage, så du kan sælge. Lige nu: %d dyk-varer overvåges." % (
                 len(f0.get("dips", []))),
             site_url, tags=["white_check_mark"])
    else:
        if not prev.get("announced_dips"):
            f0 = (out.get("factions") or {}).get(faction) or {}
            push(topic, "Ny strategi: dyk-køb",
                 "Nu får du kun besked, når en vare dykker under sit normale niveau (køb), og igen når prisen er tilbage (sælg), også hvis det sker før tid. %d varer overvåges lige nu." % len(f0.get("dips", [])),
                 site_url, tags=["chart_with_downwards_trend"])
        if not prev.get("announced_top3"):
            prev["announced_top3"] = True
            f0 = (out.get("factions") or {}).get(faction) or {}
            push(topic, "Nu: kun 3 varer at vælge imellem",
                 "Hver aften kl. 20 får du de 3 bedste at stocke op på, med købspris, hvornår de plejer at være billigst og hvornår du skal sælge. Mit bud lige nu: %s." % (
                     (f0.get("top") or [{}])[0].get("name", "ingen")), site_url, tags=["trophy"])
        sells = [a for a in alerts if a[0].startswith("Sælg nu")]
        rest = [a for a in alerts if not a[0].startswith("Sælg nu")]
        for t, m, tags in sells:  # sælg-beskeder kommer altid enkeltvis
            push(topic, t, m, site_url, priority=5, tags=tags)
        if len(rest) > 4:
            push(topic, "AH: %d nye muligheder" % len(rest), " · ".join(a[0] for a in rest[:8]), site_url,
                 priority=4, tags=["moneybag"])
        else:
            for t, m, tags in rest:
                push(topic, t, m, site_url, priority=4, tags=tags)

    save(os.path.join(CACHE, "notified.json"), seen)
    if not first_run:
        prev["announced_dips"] = True
    prev.update({"scanned": scanned, "holdings": hold_hash, "code": code_hash})
    save(os.path.join(CACHE, "last.json"), prev)
    print("Færdig. Ny data: %s. Push: %d." % (fresh, 1 if first_run else len(alerts)))
    set_output("deploy", "true" if fresh else "false")


if __name__ == "__main__":
    main()
