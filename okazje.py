#!/usr/bin/env python3
"""Wyszukiwarka okazji lotniczych: Travelpayouts (cache) -> opcjonalna weryfikacja
w Google Flights (SerpApi) -> Telegram + statyczna strona. Tylko biblioteka standardowa."""
import datetime as dt
import html
import json
import math
import os
import statistics
import sys
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
STATE = ROOT / "data" / "stan.json"
SITE = ROOT / "public" / "index.html"
WARSAW = (52.23, 21.01)


def get_json(url, params=None, headers=None, data=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def months(today, n):
    y, m = today.year, today.month
    for _ in range(n):
        yield f"{y}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def load_cities():
    cities = {}
    for c in get_json("https://api.travelpayouts.com/data/en/cities.json"):
        xy = c.get("coordinates") or {}
        if xy.get("lat") is not None:
            name = c.get("name") or (c.get("name_translations") or {}).get("en") or c["code"]
            cities[c["code"]] = (name, (xy["lat"], xy["lon"]), c.get("country_code") or "")
    return cities


def fetch_offers(cfg, token, today):
    offers, errors, calls = [], [], 0
    hubs = [h for h in cfg["przesiadki"]["wezly"] if h not in cfg["origins"]]
    for origin in [*cfg["origins"], *hubs]:
        # zapytania "gdziekolwiek" + osobne dla wymarzonych kierunków
        for dest in [None, *cfg.get("marzenia", {})]:
            for month in months(today, cfg["szukanie"]["miesiace_naprzod"]):
                params = {"origin": origin, "departure_at": month, "one_way": "false",
                          "currency": "pln", "market": "pl", "sorting": "price", "limit": 200}
                if dest:
                    params["destination"] = dest
                calls += 1
                try:
                    res = get_json("https://api.travelpayouts.com/aviasales/v3/prices_for_dates",
                                   params, {"X-Access-Token": token})
                    offers += res.get("data") or []
                except Exception as e:
                    errors.append(f"{origin} {dest or '*'} {month}: {e}")
    if calls and len(errors) == calls:
        sys.exit("Wszystkie zapytania do Travelpayouts nieudane, np.: " + errors[0])
    for e in errors[:5]:
        print("UWAGA:", e, file=sys.stderr)
    return offers


def parse(offers, cfg, today):
    """Poprawne oferty w obie strony: (oferta, lotnisko, kierunek, cena, wylot, powrót, noce)."""
    s = cfg["szukanie"]
    for o in offers:
        try:
            out = dt.date.fromisoformat(o["departure_at"][:10])
            back = dt.date.fromisoformat(o["return_at"][:10])
            origin = o.get("origin_airport") or o["origin"]
            if origin not in cfg["origins"]:
                origin = o["origin"]
            cfg["origins"][origin]
            dest, price = o["destination"], int(o["price"])
        except (KeyError, TypeError, ValueError):
            continue
        nights = (back - out).days
        if out > today and s["min_nocy"] <= nights <= s["max_nocy"]:
            yield o, origin, dest, price, out, back, nights


def update_history(history, offers, cfg, today):
    """Dla każdej trasy trzyma najniższą cenę z każdego dnia przez ostatnie N dni."""
    day = today.isoformat()
    oldest = (today - dt.timedelta(days=cfg["okazje"]["dni_historii"])).isoformat()
    for _, origin, dest, price, *_ in parse(offers, cfg, today):
        days = history.setdefault(f"{origin}-{dest}", {})
        days[day] = min(price, days.get(day, price))
    for route in list(history):
        history[route] = {d: p for d, p in history[route].items() if d >= oldest}
        if not history[route]:
            del history[route]


def typical_prices(history, offers, cfg, today):
    """Typowa cena trasy: mediana z historii, a zanim się uzbiera - z dzisiejszych ofert."""
    o = cfg["okazje"]
    current = {}
    for _, origin, dest, price, out, back, _nights in parse(offers, cfg, today):
        current.setdefault(f"{origin}-{dest}", {})[(out, back)] = price
    result = {}
    for route in set(current) | set(history):
        past = [p for d, p in history.get(route, {}).items() if d < today.isoformat()]
        now = list(current.get(route, {}).values())
        if len(past) >= o["min_dni_historii"]:
            result[route] = round(statistics.median(past))
        elif len(now) >= o["min_terminow"]:
            result[route] = round(statistics.median(now))
    return result


def select_deals(offers, cfg, cities, today, typical=None):
    best, rules = {}, cfg["okazje"]
    for o, origin, dest, price, out, back, nights in parse(offers, cfg, today):
        if dest not in cities:
            continue
        start = cfg["origins"][origin]
        usual = (typical or {}).get(f"{origin}-{dest}")
        discount = 1 - price / usual if usual else None
        name, xy, country = cities[dest]
        dist = km(WARSAW, xy)
        band = "blisko" if dist <= 2500 else "srednio" if dist <= 5000 else "daleko"
        dream = dest in cfg.get("marzenia", {})
        limit = cfg["marzenia"][dest] if dream else cfg["progi"][band]
        if dream or discount is None:
            ok = price <= limit
        else:  # taniej niż zwykle; bardzo duży rabat może lekko przekroczyć próg
            ok = (price <= limit and discount >= rules["min_rabat"]) or (
                discount >= rules["super_rabat"] and price <= limit * 1.5)
        if not ok:
            continue
        link = o.get("link") or ""
        deal = {"skad": origin, "skad_nazwa": start["nazwa"], "kod": dest, "dokad": name, "kraj": country,
                "wylot": out.isoformat(), "powrot": back.isoformat(), "noce": nights,
                "cena": price, "dojazd": start["dojazd"], "razem": price + start["dojazd"],
                "przesiadki": o.get("transfers", 0) + o.get("return_transfers", 0),
                "linia": o.get("airline", ""), "cel": o.get("destination_airport") or dest,
                "zwykle": usual, "rabat": None if discount is None else round(discount * 100),
                "super": bool(discount and discount >= rules["super_rabat"]),
                "weekend": nights <= 4 and out.weekday() in (3, 4, 5) and back.weekday() in (6, 0),
                # bez znanej typowej ceny oferta ląduje niżej w rankingu
                "ocena": round(discount if discount is not None else (1 - price / limit) / 3, 3),
                "link": "https://www.aviasales.com" + link if link.startswith("/") else "",
                "status": "niepotwierdzone"}
        key = f"{origin}-{dest}"
        if key not in best or deal["razem"] < best[key]["razem"]:
            best[key] = deal
    return sorted(best.values(), key=lambda d: d["ocena"], reverse=True)


def leg_times(o):
    """(wylot, przylot, wylot powrotny, przylot powrotny) - czasy z oferty."""
    out = dt.datetime.fromisoformat(o["departure_at"].replace("Z", "+00:00"))
    back = dt.datetime.fromisoformat(o["return_at"].replace("Z", "+00:00"))
    to, ret = o.get("duration_to") or 0, o.get("duration_back") or 0
    if not (to and ret and out.tzinfo and back.tzinfo):
        raise ValueError("brak godzin")
    return out, out + dt.timedelta(minutes=to), back, back + dt.timedelta(minutes=ret)


def combine(offers, cfg, cities, today, singles_all):
    """Dwa osobne bilety: start -> węzeł oraz węzeł -> cel (w obu kierunkach z zapasem czasu)."""
    rules, s = cfg["przesiadki"], cfg["szukanie"]
    feeders, onward = {}, []
    for o in offers:
        try:
            times = leg_times(o)
            a = o.get("origin_airport") or o["origin"]
            b = o.get("destination_airport") or o["destination"]
            price = int(o["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if times[0].date() <= today:
            continue
        start = a if a in cfg["origins"] else o.get("origin")
        if start in cfg["origins"] and o.get("destination") in rules["wezly"]:
            feeders.setdefault(b, []).append((o, start, price, times))
        elif o.get("origin") in rules["wezly"]:
            onward.append((o, a, price, times))

    def gap(x, y):
        return rules["min_godz"] <= (y - x).total_seconds() / 3600 <= rules["max_godz"]

    best = {}
    for o2, hub, p2, t2 in onward:
        dest = o2.get("destination")
        if dest not in cities or dest in cfg["origins"] or dest in rules["wezly"]:
            continue
        name, xy, country = cities[dest]
        dist = km(WARSAW, xy)
        if dist < rules["min_km"]:
            continue
        band = "blisko" if dist <= 2500 else "srednio" if dist <= 5000 else "daleko"
        limit = cfg.get("marzenia", {}).get(dest, cfg["progi"][band])
        for o1, start, p1, t1 in feeders.get(hub, []):
            price = p1 + p2
            nights = (t2[2].date() - t2[0].date()).days
            if price > limit or not s["min_nocy"] <= nights <= s["max_nocy"]:
                continue
            if not (gap(t1[1], t2[0]) and gap(t2[3], t1[2])):
                continue
            total = price + cfg["origins"][start]["dojazd"]
            single = singles_all.get(dest)
            saving = 1 - total / single if single else None
            if saving is not None and saving < rules["min_oszczednosc"]:
                continue
            if saving is None and price > limit * 0.8:
                continue
            hub_city = cities.get(o1["destination"], (hub,))[0]
            legs = [{"skad": start, "cel": hub, "wylot": t1[0].date().isoformat(),
                     "powrot": t1[2].date().isoformat(), "cena": p1, "link": o1.get("link") or ""},
                    {"skad": hub, "cel": o2.get("destination_airport") or dest,
                     "wylot": t2[0].date().isoformat(), "powrot": t2[2].date().isoformat(),
                     "cena": p2, "link": o2.get("link") or ""}]
            for leg in legs:
                leg["link"] = "https://www.aviasales.com" + leg["link"] if leg["link"].startswith("/") else ""
            deal = {"skad": start, "skad_nazwa": cfg["origins"][start]["nazwa"], "kod": dest,
                    "dokad": name, "kraj": country, "przez": hub_city, "odcinki": legs,
                    "wylot": legs[0]["wylot"], "powrot": legs[0]["powrot"], "noce": nights,
                    "cena": price, "dojazd": cfg["origins"][start]["dojazd"], "razem": total,
                    "przesiadki": sum(o.get("transfers", 0) + o.get("return_transfers", 0) for o in (o1, o2)),
                    "zwykle": None, "rabat": None, "super": False, "weekend": False, "link": "",
                    "oszczednosc": None if saving is None else round(saving * 100),
                    "ocena": round(saving if saving is not None else (1 - price / limit) / 3, 3),
                    "status": "niepotwierdzone"}
            if dest not in best or total < best[dest]["razem"]:
                best[dest] = deal
    return list(best.values())


def cheapest_single(offers, cfg, today):
    """Najtańszy pojedynczy bilet z dojazdem dla każdego kierunku."""
    result = {}
    for _, origin, dest, price, *_ in parse(offers, cfg, today):
        total = price + cfg["origins"][origin]["dojazd"]
        result[dest] = min(total, result.get(dest, total))
    return result


def needs_alert(deal, sent, today):
    """Nowy alert dla kierunku po 7 dniach ciszy albo gdy jest o 10% taniej."""
    recent = (today - dt.timedelta(days=7)).isoformat()
    prices = [v["cena"] for k, v in sent.items()
              if k.split("-")[1] == deal["kod"] and v.get("kiedy", today.isoformat()) > recent]
    return not prices or deal["cena"] <= min(prices) * 0.9


def key_of(d):
    return f'{d["skad"]}-{d["kod"]}-{d["wylot"]}-{d["powrot"]}' + ("-x" if d.get("odcinki") else "")


def google_flights(leg, key, usage):
    usage["run"] += 1
    usage["month"] += 1
    try:
        res = get_json("https://serpapi.com/search.json", {
            "engine": "google_flights", "departure_id": leg["skad"], "arrival_id": leg["cel"],
            "outbound_date": leg["wylot"], "return_date": leg["powrot"],
            "currency": "PLN", "hl": "pl", "gl": "pl", "api_key": key})
    except Exception as e:
        print("UWAGA: weryfikacja nieudana:", type(e).__name__, file=sys.stderr)
        return None, None
    prices = [f["price"] for k in ("best_flights", "other_flights") for f in res.get(k, []) if "price" in f]
    return (min(prices) if prices else None), res


def verify(deal, cfg, key, usage):
    """True = potwierdzone, False = nieaktualne, None = nie sprawdzono."""
    w = cfg["weryfikacja"]
    legs = deal.get("odcinki") or [deal]
    n = len(legs)
    if not key or usage["run"] + n > w["max_na_przebieg"] or usage["month"] + n > w["max_w_miesiacu"]:
        return None
    checked = []
    for leg in legs:
        live, res = google_flights(leg, key, usage)
        if live is None:
            return None
        if live > leg["cena"] * (1 + w["tolerancja"]):
            return False
        checked.append((live, res))
    total = sum(live for live, _ in checked)
    urls = [(res.get("search_metadata") or {}).get("google_flights_url") for _, res in checked]
    if deal.get("odcinki"):
        for leg, (live, _), url in zip(legs, checked, urls):
            leg.update(cena=live, link=url or leg["link"])
    else:
        usual_range = (checked[0][1].get("price_insights") or {}).get("typical_price_range")
        if usual_range:
            usual = round(sum(usual_range) / 2)
            discount = 1 - total / usual
            if discount < cfg["okazje"]["min_rabat"] and deal["kod"] not in cfg.get("marzenia", {}):
                return False  # tanio nominalnie, ale to zwykła cena tej trasy
            deal.update(zwykle=usual, rabat=round(discount * 100),
                        super=discount >= cfg["okazje"]["super_rabat"], ocena=round(discount, 3))
        deal["link"] = urls[0] or deal["link"]
    deal.update(status="potwierdzone", cena=total, razem=total + deal["dojazd"])
    return True


def message(d):
    e = html.escape
    stops = f'przez {d["przez"]}' if d.get("odcinki") else "bezpośrednio" if d["przesiadki"] == 0 else f'przesiadki łącznie: {d["przesiadki"]}'
    mark = "✅ sprawdzone w Google Flights" if d["status"] == "potwierdzone" else "⚠️ z cache, sprawdź cenę"
    head = "🔥" if d.get("super") else "✈️"
    usual = f' ({d["rabat"]}% taniej niż zwykle ok. {d["zwykle"]} zł)' if d.get("rabat") else ""
    text = (f'{head} <b>{e(d["skad_nazwa"])} → {e(d["dokad"])}</b>: {d["cena"]} zł w dwie strony{usual}\n'
            f'{d["wylot"]} – {d["powrot"]} ({d["noce"]} nocy), {stops}\n'
            f'Z dojazdem z Lublina ok. {d["razem"]} zł/os.\n{mark}')
    if d.get("odcinki"):
        text += f'\n🔀 Przez: {e(d["przez"])}. DWA OSOBNE BILETY - spóźnienie na przesiadkę na Twoje ryzyko.'
        for i, leg in enumerate(d["odcinki"], 1):
            text += f'\nBilet {i}: {leg["skad"]}–{leg["cel"]}, {leg["wylot"]} / {leg["powrot"]}, {leg["cena"]} zł'
            if leg["link"]:
                text += f' <a href="{e(leg["link"])}">zobacz</a>'
    if d["link"]:
        text += f'\n<a href="{e(d["link"])}">Zobacz lot</a>'
    return text


def notify(text):
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print(text, end="\n\n")
        return False
    try:
        get_json(f"https://api.telegram.org/bot{token}/sendMessage",
                 data={"chat_id": chat, "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": "true"})
        return True
    except Exception as e:  # nie wypisujemy URL - zawiera token
        print("UWAGA: Telegram:", type(e).__name__, file=sys.stderr)
        return False


def build_site(deals, stamp, demo=False):
    payload = json.dumps(deals, ensure_ascii=False).replace("<", "\\u003c")
    page = (ROOT / "szablon.html").read_text(encoding="utf-8")
    page = page.replace("__STAMP__", stamp + (" · DANE PRZYKŁADOWE" if demo else "")).replace("__DATA__", payload)
    SITE.parent.mkdir(exist_ok=True)
    SITE.write_text(page, encoding="utf-8")


def demo_data(today):
    cities = {"BCN": ("Barcelona", (41.39, 2.17), "ES"), "TYO": ("Tokio", (35.68, 139.69), "JP"), "AMM": ("Amman", (31.95, 35.93), "JO")}
    def o(a, b, p, d, n):
        out = today + dt.timedelta(days=d)
        return {"origin": a, "destination": b, "price": p, "departure_at": out.isoformat(),
                "return_at": (out + dt.timedelta(days=n)).isoformat(), "transfers": 0, "return_transfers": 0}
    return [o("WMI", "BCN", 219, 40, 4), o("WAW", "TYO", 2190, 90, 12), o("LUZ", "AMM", 390, 60, 7)], cities


def main():
    demo = "--demo" in sys.argv
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    today = dt.date.today()
    if demo:
        offers, cities = demo_data(today)
    else:
        token = os.getenv("TRAVELPAYOUTS_TOKEN") or sys.exit("Brak TRAVELPAYOUTS_TOKEN (albo uruchom z --demo)")
        cities = load_cities()
        offers = fetch_offers(cfg, token, today)

    state = json.loads(STATE.read_text()) if STATE.exists() and not demo else {}
    sent = {k: v for k, v in state.get("wyslane", {}).items() if v["wylot"] > today.isoformat()}
    for v in sent.values():  # wpisy ze starszej wersji nie miały daty alertu
        v.setdefault("kiedy", today.isoformat())
    month = today.strftime("%Y-%m")
    usage = {"run": 0, "month": state.get("serpapi", {}).get(month, 0)}
    stale = state.get("nieaktualne", {})
    cutoff = (today - dt.timedelta(days=2)).isoformat()
    stale = {k: v for k, v in stale.items() if v > cutoff}

    history = state.get("historia", {})
    typical = typical_prices(history, offers, cfg, today)
    update_history(history, offers, cfg, today)
    shown, alerts = [], 0
    found = select_deals(offers, cfg, cities, today, typical)
    found += combine(offers, cfg, cities, today, cheapest_single(offers, cfg, today))
    for d in sorted(found, key=lambda x: x["ocena"], reverse=True):
        key = key_of(d)
        if key in stale:
            continue
        old = sent.get(key)
        if not needs_alert(d, sent, today):
            if old and d["cena"] <= old["cena"] * 1.15:
                d["status"] = old.get("status", d["status"])
                for field in ("zwykle", "rabat", "super"):
                    if old and old.get(field) is not None:
                        d[field] = old[field]
            shown.append(d)
            continue
        if alerts >= 8:
            shown.append(d)
            continue
        if not demo and verify(d, cfg, os.getenv("SERPAPI_KEY"), usage) is False:
            stale[key] = today.isoformat()
            continue
        shown.append(d)
        if notify(("[DEMO - zmyślone dane] " if demo else "") + message(d)) and not demo:
            sent[key] = {"cena": d["cena"], "wylot": d["wylot"], "status": d["status"], "kiedy": today.isoformat(),
                         "zwykle": d["zwykle"], "rabat": d["rabat"], "super": d["super"]}
            alerts += 1

    build_site(shown, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), demo)
    if not demo:
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps({"wyslane": sent, "nieaktualne": stale,
                                     "serpapi": {month: usage["month"]}, "historia": history},
                                    separators=(",", ":")))
    print(f"Ofert: {len(offers)}, okazji: {len(shown)}, wysłanych alertów: {alerts}")


if __name__ == "__main__":
    main()
