#!/usr/bin/env python3
"""Wyszukiwarka okazji lotniczych: Travelpayouts (cache) -> opcjonalna weryfikacja
w Google Flights (SerpApi) -> Telegram + statyczna strona. Tylko biblioteka standardowa."""
import datetime as dt
import html
import json
import math
import os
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
            cities[c["code"]] = (name, (xy["lat"], xy["lon"]))
    return cities


def fetch_offers(cfg, token, today):
    offers, errors, calls = [], [], 0
    for origin in cfg["origins"]:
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


def select_deals(offers, cfg, cities, today):
    best, s = {}, cfg["szukanie"]
    for o in offers:
        try:
            out = dt.date.fromisoformat(o["departure_at"][:10])
            back = dt.date.fromisoformat(o["return_at"][:10])
            origin = o.get("origin_airport") or o["origin"]
            if origin not in cfg["origins"]:
                origin = o["origin"]
            start = cfg["origins"][origin]
            dest, price = o["destination"], int(o["price"])
        except (KeyError, TypeError, ValueError):
            continue
        nights = (back - out).days
        if out <= today or not s["min_nocy"] <= nights <= s["max_nocy"] or dest not in cities:
            continue
        name, xy = cities[dest]
        dist = km(WARSAW, xy)
        band = "blisko" if dist <= 2500 else "srednio" if dist <= 5000 else "daleko"
        limit = cfg.get("marzenia", {}).get(dest, cfg["progi"][band])
        if price > limit:
            continue
        link = o.get("link") or ""
        deal = {"skad": origin, "skad_nazwa": start["nazwa"], "kod": dest, "dokad": name,
                "wylot": out.isoformat(), "powrot": back.isoformat(), "noce": nights,
                "cena": price, "dojazd": start["dojazd"], "razem": price + start["dojazd"],
                "przesiadki": o.get("transfers", 0) + o.get("return_transfers", 0),
                "linia": o.get("airline", ""), "ocena": round(1 - price / limit, 3),
                "link": "https://www.aviasales.com" + link if link.startswith("/") else "",
                "status": "niepotwierdzone"}
        key = f"{origin}-{dest}"
        if key not in best or deal["razem"] < best[key]["razem"]:
            best[key] = deal
    return sorted(best.values(), key=lambda d: d["ocena"], reverse=True)


def needs_alert(deal, sent):
    old = sent.get(key_of(deal))
    return old is None or deal["cena"] <= old["cena"] * 0.9


def key_of(d):
    return f'{d["skad"]}-{d["kod"]}-{d["wylot"]}-{d["powrot"]}'


def verify(deal, cfg, key, usage):
    """True = potwierdzone, False = nieaktualne, None = nie sprawdzono."""
    w = cfg["weryfikacja"]
    if not key or usage["run"] >= w["max_na_przebieg"] or usage["month"] >= w["max_w_miesiacu"]:
        return None
    usage["run"] += 1
    usage["month"] += 1
    try:
        res = get_json("https://serpapi.com/search.json", {
            "engine": "google_flights", "departure_id": deal["skad"], "arrival_id": deal["kod"],
            "outbound_date": deal["wylot"], "return_date": deal["powrot"],
            "currency": "PLN", "hl": "pl", "gl": "pl", "api_key": key})
    except Exception as e:
        print("UWAGA: weryfikacja nieudana:", type(e).__name__, file=sys.stderr)
        return None
    prices = [f["price"] for k in ("best_flights", "other_flights") for f in res.get(k, []) if "price" in f]
    if not prices:
        return None
    live = min(prices)
    if live > deal["cena"] * (1 + w["tolerancja"]):
        return False
    deal.update(status="potwierdzone", cena=live, razem=live + deal["dojazd"],
                link=(res.get("search_metadata") or {}).get("google_flights_url") or deal["link"])
    return True


def message(d):
    e = html.escape
    stops = "bezpośrednio" if d["przesiadki"] == 0 else f'przesiadki łącznie: {d["przesiadki"]}'
    mark = "✅ sprawdzone w Google Flights" if d["status"] == "potwierdzone" else "⚠️ z cache, sprawdź cenę"
    text = (f'✈️ <b>{e(d["skad_nazwa"])} → {e(d["dokad"])}</b>: {d["cena"]} zł w dwie strony\n'
            f'{d["wylot"]} – {d["powrot"]} ({d["noce"]} nocy), {stops}\n'
            f'Z dojazdem z Lublina ok. {d["razem"]} zł/os.\n{mark}')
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
    cities = {"BCN": ("Barcelona", (41.39, 2.17)), "TYO": ("Tokio", (35.68, 139.69)), "AMM": ("Amman", (31.95, 35.93))}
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
    month = today.strftime("%Y-%m")
    usage = {"run": 0, "month": state.get("serpapi", {}).get(month, 0)}
    stale = state.get("nieaktualne", {})
    cutoff = (today - dt.timedelta(days=2)).isoformat()
    stale = {k: v for k, v in stale.items() if v > cutoff}

    shown, alerts = [], 0
    for d in select_deals(offers, cfg, cities, today):
        key = key_of(d)
        if key in stale:
            continue
        old = sent.get(key)
        if not needs_alert(d, sent):
            if d["cena"] <= old["cena"] * 1.15:
                d["status"] = old.get("status", d["status"])
            shown.append(d)
            continue
        if not demo and verify(d, cfg, os.getenv("SERPAPI_KEY"), usage) is False:
            stale[key] = today.isoformat()
            continue
        shown.append(d)
        if alerts < 8 and notify(("[DEMO - zmyślone dane] " if demo else "") + message(d)) and not demo:
            sent[key] = {"cena": d["cena"], "wylot": d["wylot"], "status": d["status"]}
            alerts += 1

    build_site(shown, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), demo)
    if not demo:
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps({"wyslane": sent, "nieaktualne": stale,
                                     "serpapi": {month: usage["month"]}}, indent=1))
    print(f"Ofert: {len(offers)}, okazji: {len(shown)}, wysłanych alertów: {alerts}")


if __name__ == "__main__":
    main()
