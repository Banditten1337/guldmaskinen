"""Flip-analyse for WoW Forever EU PvP.

Alle priser er i copper pr. stk (10000 copper = 1 guld).
Data: Umbral Market (https://umbralmarket.com/forever), som henter Blizzards AH-data ca. en gang i timen.
"""
import datetime
import math
import statistics

FACTION_CUT = 0.05      # AH-cut på Alliance/Horde
BLACKWATER_CUT = 0.15   # AH-cut på Blackwater (neutral)
UNDERCUT = 0.01         # sælg 1 % under målprisen, så du er billigst
COMPETITION = 1.5       # du er ikke eneste sælger: andre underbyder dig, så salg tager ca. 50 % længere
MAX_SELL_HOURS = 96     # bind ikke dit guld i mere end 4 dage

# Grænser for et "sikkert" flip. Strammere = færre men mere sikre handler.
RULES = {
    "min_discount": 0.22,     # mindst 22 % under normalprisen
    "min_roi": 0.20,          # mindst 20 % afkast efter AH-cut
    "min_profit": 300,        # mindst 3 sølv profit pr. stk
    "min_sold_per_day": 1.0,  # der skal sælges mindst 1 stk om dagen
    "min_sale_rate": 0.10,    # TSM: mindst 10 % chance for at en opslået auktion sælger
    "min_days": 5,            # mindst 5 dages prishistorik
    "max_cv": 0.35,           # prisen må ikke svinge vildt fra dag til dag
    "min_trend": 0.85,        # sidste 3 dage må højst være 15 % under ugen
    "max_supply_days": 25,    # højst 25 dages salg liggende på AH
    "min_mkt_ratio": 0.85,    # resten af markedet (billigste 15 %) skal stadig ligge på normalpris
    "min_chg24": -20,         # markedsprisen må ikke være faldet mere end 20 % på et døgn
}


def gsc(c):
    """Copper -> '1g 23s 45c' (bruges til tekst i forklaringer)."""
    if c is None:
        return "?"
    c = int(round(c))
    g, rest = divmod(c, 10000)
    s, cu = divmod(rest, 100)
    parts = []
    if g:
        parts.append("%dg" % g)
    if s or (g and cu):
        parts.append("%ds" % s)
    if cu and not g:
        parts.append("%dc" % cu)
    return " ".join(parts) or "0c"


def units_ahead(price, minp, mkt, med, qty):
    """Skøn over hvor mange stk der ligger billigere end din pris (køberne tager altid de billigste først).
    Bygger på billigste pris, gennemsnittet af de billigste 15 % (ca. 7,5 %-punktet) og medianen."""
    if not qty or not minp or price <= minp:
        return 0.0
    mkt = mkt or minp
    med = max(med or mkt, mkt)
    if price <= mkt:
        f = 0.075 * (price - minp) / max(mkt - minp, 1)
    elif price <= med:
        f = 0.075 + 0.425 * (price - mkt) / max(med - mkt, 1)
    else:
        f = min(0.9, 0.5 + 0.4 * (price - med) / max(med, 1))
    return f * qty


def sell_hours(ahead, qty, spd):
    """Forventet tid til dine stk er solgt: først skal køen foran dig sælges, så dine egne."""
    if not spd:
        return 9999.0
    return (ahead + qty) / spd * 24 * COMPETITION


def fmt_hours(h):
    if h < 1.5:
        return "inden for ca. en time"
    if h < 24:
        return "inden for ca. %d timer" % round(h)
    d = h / 24
    return "inden for ca. %s dage" % (("%.1f" % d).replace(".", ",").replace(",0", ""))


def _rows(items_payload):
    f = items_payload["fields"]
    idx = {name: i for i, name in enumerate(f)}
    out = {}
    for r in items_payload["rows"]:
        if r[idx["bkey"]]:
            continue  # varianter ("of the Bear") har ingen samlet historik: springes over
        d = {name: r[i] for name, i in idx.items()}
        out[d["id"]] = d
    return out


def _past_days(hist_payload, today_start):
    """Historik pr. vare uden dagen i dag (en dip i dag må ikke trække normalprisen ned)."""
    days = hist_payload["days"]
    cut = len(days)
    if days and days[-1] >= today_start:
        cut = len(days) - 1
    return {int(k): v[:cut] for k, v in hist_payload["items"].items()}


def today_values(hist_payload, today_start):
    """Dagens gennemsnit indtil nu (bruges til at opdage et marked, der falder i løbet af dagen)."""
    days = hist_payload["days"]
    if not days or days[-1] < today_start:
        return {}
    return {int(k): v[-1] for k, v in hist_payload["items"].items() if v and v[-1]}


def baseline(entries):
    """Normalpris ud fra dagligt markedsniveau (mkt). Returnerer None ved for lidt data."""
    mk = [e[1] for e in entries[-7:] if e and e[1]]
    if not mk:
        return None
    med7 = statistics.median(mk)
    last3 = [e[1] for e in entries[-3:] if e and e[1]]
    med3 = statistics.median(last3) if last3 else med7
    older = [e[1] for e in entries[-14:-7] if e and e[1]]
    med_prev = statistics.median(older) if older else None
    mean = statistics.mean(mk)
    cv = statistics.pstdev(mk) / mean if len(mk) > 1 and mean else 0.0
    return {
        "days": len(mk),
        "med7": med7,
        "med3": med3,
        "trend": med3 / med7 if med7 else 1.0,
        "week_trend": med7 / med_prev if med_prev else None,
        "cv": cv,
        "spark": [e[1] if e else None for e in entries[-14:]],
        "min7": min(mk),
    }


def _target(base, avg_sale):
    """Konservativ salgspris: den laveste af ugens og de sidste 3 dages normalpris,
    og aldrig over 25 % over hvad varen faktisk sælger for i gennemsnit (TSM)."""
    t = min(base["med7"], base["med3"])
    if avg_sale:
        t = min(t, avg_sale * 1.25)
    return t


def _confidence(base, spd, sale_rate, supply_days, discount):
    score = 100.0
    score -= max(0, 7 - base["days"]) * 6
    score -= min(30, base["cv"] * 80)
    if base["trend"] < 1:
        score -= (1 - base["trend"]) * 120
    if base["week_trend"] and base["week_trend"] < 0.9:
        score -= (0.9 - base["week_trend"]) * 60
    if spd < 5:
        score -= (5 - spd) * 4
    if sale_rate is not None and sale_rate < 0.2:
        score -= (0.2 - sale_rate) * 60
    if supply_days > 10:
        score -= min(20, (supply_days - 10) * 1.3)
    if discount > 0.85:
        score -= 10  # usandsynligt billigt: tjek at det er den rigtige vare
    return max(0, min(100, round(score)))


def grade(conf):
    return "A" if conf >= 75 else ("B" if conf >= 55 else "C")


def find_deals(items, hist_past, budget, cut=FACTION_CUT, rules=RULES, today=None):
    deals = []
    for iid, it in items.items():
        minp, spd = it["minp"], it["sold_per_day"]
        if not minp or spd is None:
            continue
        entries = hist_past.get(iid)
        if not entries:
            continue
        base = baseline(entries)
        if not base or base["days"] < rules["min_days"]:
            continue
        if base["cv"] > rules["max_cv"] or base["trend"] < rules["min_trend"]:
            continue
        if spd < rules["min_sold_per_day"]:
            continue
        sale_rate = it["sale_rate"]
        if sale_rate is not None and sale_rate < rules["min_sale_rate"]:
            continue
        target = _target(base, it["avg_sale"])
        sell = target * (1 - UNDERCUT)
        net = sell * (1 - cut)
        profit = net - minp
        discount = 1 - minp / base["med7"]
        if discount < rules["min_discount"] or profit < rules["min_profit"]:
            continue
        # Er det et enkelt billigt opslag, eller er hele markedet faldet? Kun det første er et flip.
        if not it["mkt"] or it["mkt"] < rules["min_mkt_ratio"] * target:
            continue
        if it["chg24"] is not None and it["chg24"] < rules["min_chg24"]:
            continue
        td = (today or {}).get(iid)
        if td and td[1] and td[1] < rules["min_mkt_ratio"] * target:
            continue  # prisen er allerede faldet i løbet af i dag
        roi = profit / minp
        if roi < rules["min_roi"]:
            continue
        # Risiko: hvis du blev nødt til at sælge til ugens laveste dagspris, må tabet
        # højst være halvdelen af den forventede gevinst (gevinst mindst 2x værste tab).
        worst_net = base["min7"] * (1 - UNDERCUT) * (1 - cut)
        downside = max(0.0, minp - worst_net)
        if profit < 2 * downside:
            continue
        supply_days = (it["qty"] or 0) / spd if spd else 999
        if supply_days > rules["max_supply_days"]:
            continue
        # Maks købspris: den pris hvor du stadig får min_roi efter cut
        max_buy = net / (1 + rules["min_roi"])
        # Antal: de billige stk er under 15 % af udbuddet; højst ca. én dags salg (du er ikke eneste sælger);
        # højst 30 % af budgettet
        by_sales = max(1, min(int(math.ceil(spd)), int((it["qty"] or 1) * 0.15) or 1))
        # Køen foran dig, når du har købt de billige: de stk der ligger mellem din købspris og din salgspris
        ahead = max(0.0, units_ahead(sell, minp, it["mkt"], it["med"], it["qty"]) - by_sales)
        # Højst så mange, at du forventer at have solgt alt inden for 4 dage
        fit = int(MAX_SELL_HOURS * spd / (24 * COMPETITION) - ahead)
        if fit < 1:
            continue
        by_sales = min(by_sales, fit)
        by_budget = int((budget * 0.30) // minp) if budget else by_sales
        qty = min(by_sales, by_budget)
        p_sell = sale_rate if sale_rate is not None else 0.3
        if qty < 1:
            continue
        conf = _confidence(base, spd, sale_rate, supply_days, discount)
        reasons = [
            "%d%% under normalprisen (%s)" % (round(discount * 100), gsc(base["med7"])),
            "sælger ca. %s stk om dagen" % _fmt_num(spd),
        ]
        if sale_rate is not None:
            reasons.append("%d%% chance for salg pr. opslag" % round(sale_rate * 100))
        if base["cv"] < 0.12:
            reasons.append("meget stabil pris de sidste %d dage" % base["days"])
        if base["trend"] < 0.97:
            reasons.append("prisen er faldet %d%% de sidste dage, så målet er sat lavt" % round((1 - base["trend"]) * 100))
        if supply_days > 10:
            reasons.append("der ligger %d dages salg på AH, så det kan tage tid" % round(supply_days))
        deals.append({
            "id": iid, "name": it["name"], "q": it["q"], "icon": it["icon"], "cls": it["cls"],
            "minp": minp, "max_buy": round(max_buy), "sell": round(sell), "normal": round(base["med7"]),
            "profit": round(profit), "roi": round(roi, 3), "discount": round(discount, 3),
            "qty": qty, "qty_cap": by_sales, "total_profit": round(profit * qty), "cost": minp * qty,
            "sale_rate": sale_rate, "worst": round(downside), "ahead": round(ahead),
            "hours": round(sell_hours(ahead, qty, spd), 1), "min_sell": round(minp / (1 - cut) * 1.03),
            "spd": spd, "listed": it["qty"], "auctions": it["n"],
            "conf": conf, "grade": grade(conf), "reasons": reasons, "spark": base["spark"],
            "score": profit * qty * (conf / 100.0) ** 2 * (0.5 + min(p_sell, 0.5)),
        })
    deals.sort(key=lambda d: d["score"], reverse=True)
    return deals


def find_hot(items, hist_past, rules=RULES):
    """Varer der er dyre lige nu: sælg dem, hvis du har dem (fx farmede mats)."""
    out = []
    for iid, it in items.items():
        minp, spd = it["minp"], it["sold_per_day"]
        if not minp or not spd or spd < 2:
            continue
        entries = hist_past.get(iid)
        base = baseline(entries) if entries else None
        if not base or base["days"] < rules["min_days"] or base["cv"] > 0.4:
            continue
        prem = minp / base["med7"] - 1
        # Hele markedet skal være steget (ikke bare at de billige er udsolgt), og ikke urealistisk højt
        if prem < 0.25 or prem > 1.5 or not it["mkt"] or it["mkt"] < base["med7"] * 1.2:
            continue
        out.append({
            "id": iid, "name": it["name"], "q": it["q"], "icon": it["icon"],
            "minp": minp, "normal": round(base["med7"]), "premium": round(prem, 3),
            "post": max(1, minp - 1), "spd": spd, "spark": base["spark"],
            "score": prem * min(spd, 50) * math.log10(max(minp, 10)),
        })
    out.sort(key=lambda d: d["score"], reverse=True)
    return out


def find_blackwater(src_items, src_past, dst_items, dst_past, budget, src_cut, dst_cut, route, rules=RULES):
    """Køb i ét AH, sælg i et andet (Blackwater er åbent for begge factions)."""
    out = []
    for iid, s in src_items.items():
        d = dst_items.get(iid)
        if not d or not s["minp"] or not d["minp"]:
            continue
        spd = s["sold_per_day"]
        if spd is None or spd < rules["min_sold_per_day"]:
            continue
        sb = baseline(src_past.get(iid) or [])
        db = baseline(dst_past.get(iid) or [])
        if not sb or not db or db["days"] < 7 or db["cv"] > 0.25 or db["trend"] < 0.9:
            continue
        if not d["mkt"] or d["mkt"] < 0.85 * db["med7"] or (d["chg24"] is not None and d["chg24"] < -15):
            continue
        # Sælg til den laveste af målets normalpris og hvad der ligger der nu
        sell = min(db["med7"], db["med3"], d["minp"]) * (1 - UNDERCUT)
        net = sell * (1 - dst_cut)
        profit = net - s["minp"]
        if profit < rules["min_profit"] * 2:
            continue
        roi = profit / s["minp"]
        if roi < 0.25:
            continue
        dst_supply = (d["qty"] or 0) / max(spd, 0.1)
        # Blackwater har lavere omsætning: hold antallet lavt
        qty = min(3, max(1, int((s["qty"] or 1) * 0.15)), int((budget * 0.3) // s["minp"]) if budget else 3)
        if qty < 1:
            continue
        out.append({
            "id": iid, "name": s["name"], "q": s["q"], "icon": s["icon"], "route": route,
            "buy": s["minp"], "max_buy": round(net / 1.25), "sell": round(sell), "profit": round(profit),
            "roi": round(roi, 3), "qty": qty, "total_profit": round(profit * qty), "dst_listed": d["qty"],
            "dst_supply_days": round(dst_supply, 1), "spark": db["spark"],
            "score": profit * qty / (1 + dst_supply / 10),
        })
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def advise_holding(h, items, hist_past, cut=FACTION_CUT):
    """Hvad skal jeg gøre med noget jeg har købt? Returnerer status + pris at poste til."""
    it = items.get(h["id"])
    breakeven = h["price"] / (1 - cut)
    min_ok = breakeven * 1.03
    base = baseline(hist_past.get(h["id"]) or [])
    target = _target(base, it["avg_sale"] if it else None) if base else None
    if not it or not it["minp"]:
        post = round(max(min_ok, target or 0)) if target else round(min_ok * 1.2)
        return {"status": "sell", "post": post, "breakeven": round(breakeven), "minp": None, "target": target and round(target),
                "text": "Ingen andre sælger den lige nu. Post til %s." % gsc(post)}
    minp = it["minp"]
    under = max(1, minp - 1)
    if under >= min_ok:
        profit = under * (1 - cut) - h["price"]
        return {"status": "sell", "post": under, "breakeven": round(breakeven), "minp": minp, "target": target and round(target),
                "profit": round(profit),
                "text": "Sælg nu. Post til %s (1c under billigste). Profit ca. %s pr. stk. Er den billigste din egen, så lad den bare ligge." % (gsc(under), gsc(profit))}
    if target and target * (1 - UNDERCUT) >= min_ok:
        post = round(target * (1 - UNDERCUT))
        return {"status": "wait", "post": post, "breakeven": round(breakeven), "minp": minp, "target": round(target),
                "text": "Markedet er lavt lige nu (%s). Post ikke under %s. Vent, eller post til %s og lad den ligge." % (gsc(minp), gsc(min_ok), gsc(post))}
    loss = h["price"] - under * (1 - cut)
    return {"status": "loss", "post": under, "breakeven": round(breakeven), "minp": minp, "target": target and round(target),
            "text": "Prisen er faldet under din købspris. Vent et par dage, eller sælg til %s og tag et tab på %s pr. stk." % (gsc(under), gsc(loss))}


def _fmt_num(x):
    if x >= 10:
        return str(int(round(x)))
    return ("%.1f" % x).replace(".", ",")


# ---------- nat og dag: faste prismønstre over døgnet ----------

TIMING_RULES = {
    "min_days": 4,          # mindst 4 hele dage med timedata
    "min_hit": 0.75,        # mønsteret skal have givet profit (efter cut) mindst 75 % af dagene
    "min_roi": 0.10,        # mindst 10 % afkast efter AH-cut
    "min_profit": 200,      # mindst 2 sølv pr. stk
    "min_sold_per_day": 20, # skal sælge meget, så du kan nå at sælge i den dyre periode
    "window": 3,            # køb- og salgsvinduer på 3 timer
}


def _local_hour_day(ts, tz):
    t = datetime.datetime.fromtimestamp(ts, tz)
    return t.date(), t.hour


def _windows(day_ratios, w):
    """Vælg det billigste og dyreste w-timers vindue ud fra median-forholdet pr. time."""
    ratios = {h: [] for h in range(24)}
    for hv in day_ratios:
        for h, r in hv.items():
            ratios[h].append(r)
    mr = {h: statistics.median(r) for h, r in ratios.items() if len(r) >= 2}
    if len(mr) < 22:
        return None
    cands = []
    for s0 in range(24):
        vals = [mr.get((s0 + i) % 24) for i in range(w)]
        if None not in vals:
            cands.append((s0, statistics.mean(vals)))
    if not cands:
        return None
    lo = min(cands, key=lambda c: c[1])
    hi = max(cands, key=lambda c: c[1])
    lo_h = {(lo[0] + i) % 24 for i in range(w)}
    hi_h = {(hi[0] + i) % 24 for i in range(w)}
    if lo_h & hi_h:
        return None
    return lo, hi, lo_h, hi_h, mr


def _day_profit(hv, lo_h, hi_h, cut):
    lo = [hv[h] for h in lo_h if h in hv]
    hi = [hv[h] for h in hi_h if h in hv]
    if not lo or not hi:
        return None
    return statistics.mean(hi) * (1 - cut) * (1 - UNDERCUT) - statistics.mean(lo) * 1.02


def intraday(ts_list, values, tz, cut=FACTION_CUT, rules=TIMING_RULES):
    """Finder et fast billigt og dyrt tidsrum og tester det ærligt:
    for hver dag vælges vinduerne ud fra de ANDRE dage, og så måles om det gav profit den dag."""
    byday = {}
    for ts, v in zip(ts_list, values):
        if v:
            d, h = _local_hour_day(ts, tz)
            byday.setdefault(d, {})[h] = v
    days = {d: hv for d, hv in byday.items() if len(hv) >= 18}
    if len(days) < rules["min_days"]:
        return None
    w = rules["window"]
    daymed, dayratio = {}, {}
    for d, hv in days.items():
        m = statistics.median(hv.values())
        daymed[d] = m
        dayratio[d] = {h: v / m for h, v in hv.items()}
    full = _windows(list(dayratio.values()), w)
    if not full:
        return None
    (lo_s, lo_v), (hi_s, hi_v), lo_h, hi_h, mr = full
    hits = total = 0
    worst_ret = 0.0
    for d in days:
        loo = _windows([r for dd, r in dayratio.items() if dd != d], w)
        if not loo:
            continue
        pr = _day_profit(days[d], loo[2], loo[3], cut)
        if pr is None:
            continue
        total += 1
        hits += pr > 0
        lo_vals = [days[d][h] for h in loo[2] if h in days[d]]
        if lo_vals:
            worst_ret = min(worst_ret, pr / statistics.mean(lo_vals))
    if total < rules["min_days"]:
        return None
    dm = [daymed[d] for d in sorted(daymed)]
    level = statistics.median(dm[-3:])
    trend = level / statistics.median(dm[-7:])
    index = [round(mr.get(h, 1.0), 4) for h in range(24)]
    return {"lo_start": lo_s, "hi_start": hi_s, "lo_ratio": lo_v, "hi_ratio": hi_v, "level": level,
            "hit": hits / total, "days": total, "trend": trend, "index": index, "worst_ret": worst_ret}


def find_timing(items, store, tz, cut=FACTION_CUT, rules=TIMING_RULES):
    """store: {"ts": [timer], "v": {id: [markedspris pr. time]}}. Returnerer (forslag, AH-indeks pr. time)."""
    out, idx = [], {h: [] for h in range(24)}
    ts_list = store.get("ts", [])
    for sid, vals in store.get("v", {}).items():
        it = items.get(int(sid))
        if not it or not it["sold_per_day"] or not it["mkt"]:
            continue
        p = intraday(ts_list, vals, tz, cut, rules)
        if not p:
            continue
        for h in range(24):
            idx[h].append(p["index"][h])
        if it["sold_per_day"] < rules["min_sold_per_day"] or p["hit"] < rules["min_hit"] or p["trend"] < 0.92:
            continue
        buy = p["level"] * p["lo_ratio"] * 1.01
        sell = p["level"] * p["hi_ratio"] * (1 - UNDERCUT)
        profit = sell * (1 - cut) - buy
        if profit < rules["min_profit"] or profit / buy < rules["min_roi"]:
            continue
        downside = max(0.0, -p["worst_ret"]) * buy  # tab pr. stk på den værste testdag
        if profit < 2 * downside:
            continue
        w = rules["window"]
        grade_ = "A" if p["hit"] >= 0.8 and p["days"] >= 5 else ("B" if p["hit"] >= 0.7 else "C")
        out.append({
            "id": it["id"], "name": it["name"], "q": it["q"], "icon": it["icon"],
            "buy_from": p["lo_start"], "buy_to": (p["lo_start"] + w) % 24,
            "sell_from": p["hi_start"], "sell_to": (p["hi_start"] + w) % 24,
            "buy_under": round(buy), "sell": round(sell), "profit": round(profit), "roi": round(profit / buy, 3),
            "hit": round(p["hit"], 2), "days": p["days"], "spd": it["sold_per_day"], "minp": it["minp"],
            # I et 3-timers salgsvindue sælges ca. 1/8 af dagens salg; du får ca. halvdelen af dem.
            # Højst 2 salgsvinduer (2 dage) med varer.
            "per_window": round(it["sold_per_day"] * w / 24 / COMPETITION, 1),
            "qty_cap": max(1, int(it["sold_per_day"] * w / 24 / COMPETITION * 2)), "grade": grade_, "worst": round(downside),
            "min_sell": round(buy / (1 - cut) * 1.03),
            "score": profit * min(it["sold_per_day"] * 0.15, 200) * p["hit"] ** 2,
        })
    out.sort(key=lambda x: x["score"], reverse=True)
    index = [round(statistics.median(idx[h]), 4) if idx[h] else 1.0 for h in range(24)]
    return out, index


# ---------- dyk-og-tilbage: køb når prisen dykker, sælg når den er tilbage (mean reversion) ----------

DIP_RULES = {
    "lookback_h": 72,        # "normalt niveau" = de sidste 3 døgns timepriser
    "buy_q": 0.20,           # køb når prisen er blandt de laveste 20 % af de sidste 3 døgn
    "sell_q": 0.70,          # sælg når den er tilbage over 70 %-niveauet
    "hold_h": 36,            # du holder højst ca. 1,5 døgn
    "min_episodes": 6,       # mindst 6 dyk i historikken at teste på
    "min_success": 0.80,     # prisen skal være kommet tilbage mindst 80 % af gangene
    "trend_band": (0.85, 1.25),  # niveauet skal ligge fast: ikke styrte, ikke bare stige (så "kommer tilbage" er tilfældigt)
    "max_list": 20,
    "min_ret": 0.08,         # mindst 8 % afkast efter cut, når det lykkes
    "min_exp": 0.06,         # mindst 6 % forventet afkast, når man regner fejlene med
    "max_worst": -0.20,      # værste dyk i testen må højst have kostet 20 %
    "min_sold_per_day": 20,  # skal sælge meget, så du kan komme af med det igen
}


def _q(vals, q):
    s = sorted(vals)
    if not s:
        return None
    k = (len(s) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def dip_backtest(ts_list, values, cut=FACTION_CUT, rules=DIP_RULES):
    """Gennemspiller historikken: hver gang prisen dykkede under 20 %-niveauet, blev den så
    solgt over 70 %-niveauet inden for 36 timer? Bruger kun data FØR købet til at sætte priserne."""
    pts = [(t, v) for t, v in zip(ts_list, values) if v]
    if len(pts) < rules["lookback_h"] + 24:
        return None
    L, Hh = rules["lookback_h"] * 3600, rules["hold_h"] * 3600
    eps, in_dip = [], False
    j0 = 0
    for i, (t, v) in enumerate(pts):
        while pts[j0][0] < t - L:
            j0 += 1
        win = [x for _, x in pts[j0:i]]
        if len(win) < rules["lookback_h"] * 0.6:
            continue
        b, s = _q(win, rules["buy_q"]), _q(win, rules["sell_q"])
        if v > b:
            in_dip = False
            continue
        if in_dip:
            continue
        in_dip = True
        if pts[-1][0] < t + Hh:
            break  # ikke nok fremtid at teste på
        sell = s * (1 - UNDERCUT)
        hit = None
        last = v
        for t2, v2 in pts[i + 1:]:
            if t2 > t + Hh:
                break
            last = v2
            if v2 >= s:
                hit = (t2 - t) / 3600
                break
        if hit is not None:
            ret = sell * (1 - cut) / v - 1
        else:
            ret = last * (1 - UNDERCUT) * (1 - cut) / v - 1
        eps.append({"ret": ret, "hours": hit, "ok": hit is not None})
    if len(eps) < rules["min_episodes"]:
        return None
    ok = [e for e in eps if e["ok"]]
    return {
        "n": len(eps), "success": len(ok) / len(eps),
        "exp": statistics.mean(e["ret"] for e in eps),
        "ok_ret": statistics.median(e["ret"] for e in ok) if ok else 0,
        "worst": min(e["ret"] for e in eps),
        "hours": statistics.median(e["hours"] for e in ok) if ok else None,
    }


def find_dips(items, store, cut=FACTION_CUT, rules=DIP_RULES):
    """Varer der historisk er kommet tilbage efter et dyk, med dagens købs- og salgspris."""
    out = []
    ts_list = store.get("ts", [])
    if not ts_list:
        return out
    now = ts_list[-1]
    L = rules["lookback_h"] * 3600
    for sid, vals in store.get("v", {}).items():
        it = items.get(int(sid))
        if not it or not it["minp"] or (it["sold_per_day"] or 0) < rules["min_sold_per_day"]:
            continue
        bt = dip_backtest(ts_list, vals, cut, rules)
        if not bt:
            continue
        if (bt["success"] < rules["min_success"] or bt["exp"] < rules["min_exp"]
                or bt["ok_ret"] < rules["min_ret"] or bt["worst"] < rules["max_worst"]):
            continue
        win = [v for t, v in zip(ts_list, vals) if v and t > now - L]
        if len(win) < rules["lookback_h"] * 0.6:
            continue
        last24 = [v for t, v in zip(ts_list, vals) if v and t > now - 24 * 3600]
        # Er niveauet ved at styrte? Så er det ikke et dyk, men et fald.
        if last24 and statistics.median(last24) < 0.85 * statistics.median(win):
            continue
        prev = [v for t, v in zip(ts_list, vals) if v and now - 2 * L < t <= now - L]
        if len(prev) < rules["lookback_h"] * 0.4:
            continue
        drift = statistics.median(win) / statistics.median(prev)
        lo_b, hi_b = rules["trend_band"]
        if not lo_b <= drift <= hi_b:
            continue
        buy = _q(win, rules["buy_q"])
        sell = _q(win, rules["sell_q"]) * (1 - UNDERCUT)
        profit = sell * (1 - cut) - buy
        if profit / buy < rules["min_ret"]:
            continue
        spd = it["sold_per_day"]
        now_price = it["mkt"] or it["minp"]  # samme mål som i testen (snit af de billigste 15 %)
        out.append({
            "id": it["id"], "name": it["name"], "q": it["q"], "icon": it["icon"],
            "buy_under": round(buy), "sell": round(sell), "profit": round(profit), "roi": round(profit / buy, 3),
            "minp": it["minp"], "mkt": now_price, "in_dip": now_price <= buy, "drift": round(drift, 2),
            "success": round(bt["success"], 2), "n": bt["n"], "exp": round(bt["exp"], 3),
            "worst_ret": round(bt["worst"], 3), "worst": round(max(0.0, -bt["worst"]) * buy),
            "hours": round(bt["hours"] or 0, 1), "spd": spd,
            # Du skal kunne sælge det igen på ca. et halvt døgn i de dyre timer
            "qty_cap": max(1, int(spd * 0.5)),
            "min_sell": round(buy / (1 - cut) * 1.03),
            "low": round(min(win)), "high": round(max(win)),
            "spark": [v for t, v in zip(ts_list, vals) if t > now - L][::3],
            "score": profit * min(spd * 0.5, 300) * bt["success"] ** 2,
        })
    out.sort(key=lambda x: -x["score"])
    out = out[:rules["max_list"]]
    out.sort(key=lambda x: (not x["in_dip"], -x["score"]))
    return out
