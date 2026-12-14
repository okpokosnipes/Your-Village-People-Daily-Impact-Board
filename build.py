"""Builds index.html for the Your Village People Daily News Impact Board.
Free version: calendar feed + fixed rules, no AI and no API key."""
import html, json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

FEED = os.environ.get("FEED_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
ET, WAT = ZoneInfo("America/New_York"), ZoneInfo("Africa/Lagos")
CCYS = {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"}
PAIRS = ["AUDUSD", "NZDUSD", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY", "EURJPY",
         "USDCHF", "USDCAD", "GBPCAD", "EURCAD"]
METALS = ["XAUUSD", "XAGUSD"]
INDICES = ["DJ30", "NAS100", "SPX500", "Russell 2000"]
IMPACT = {"High": 3, "Medium": 2, "Low": 1}
INDEX_KINDS = {"infl", "rate", "speech"}
SUPPLY = {"gas": "Natural gas", "oil": "WTI crude"}
DOWN_IS_STRONG = {"inv"}
TONE = {"rate", "speech"}

# (kind, pattern, why it matters). First match wins.
RULES = [
    ("gas", r"natural gas storage", "Weekly change in US gas stocks. A bigger draw than expected means tighter supply."),
    ("oil", r"crude oil inventories", "Weekly change in US crude stocks. A bigger draw than expected means tighter supply."),
    ("rate", r"interest rate|cash rate|bank rate|federal funds|rate decision|policy rate|monetary policy|rate statement|fomc",
     "A central bank rate decision. Surprises and the tone of the statement move the currency, bond yields and equities."),
    ("speech", r"speaks|speech|testif|press conference|minutes|hearing",
     "Central bank communication. Tone matters more than numbers: hawkish supports the currency, dovish weakens it."),
    ("infl", r"cpi|pce|ppi|inflation|price index|prices|deflator",
     "Inflation data shapes rate expectations. Hotter inflation raises rate-hike odds and supports the currency."),
    ("inv", r"unemployment rate|unemployment claims|jobless claims|claimant count",
     "Labour market read. Lower unemployment or claims mean a stronger job market and a firmer currency."),
    ("growth", r"employment|payroll|nfp|adp|gdp|pmi|ism|retail sales|sales|spending|confidence|sentiment|production|orders|housing|trade balance|earnings|wages",
     "Growth or jobs data. Stronger than forecast supports the currency and lowers rate-cut hopes."),
    ("other", r".", "Compare the actual figure with the forecast. The direction depends on the release, so read the detail when it prints."),
]

TV_URL = os.environ.get("TV_URL", "https://economic-calendar.tradingview.com/events?from={start}&to={end}"
                        "&countries=US,EU,DE,FR,IT,ES,GB,JP,AU,NZ,CA,CH")
TV_CCY = {"US": "USD", "EU": "EUR", "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR",
          "GB": "GBP", "JP": "JPY", "AU": "AUD", "NZ": "NZD", "CA": "CAD", "CH": "CHF"}
TV_IMP = {1: 3, 0: 2, -1: 1}


def show(v, ev):
    if v is None:
        return ""
    if not isinstance(v, (int, float)):
        return str(v)
    return f"{v:g}" + (ev.get("scale") or "") + ("%" if ev.get("unit") == "%" else "")


def num(v):
    return v if isinstance(v, (int, float)) else None


def load_tradingview(now):
    """Events with impact AND actual figures, from TradingView's public calendar."""
    utc = now.astimezone(timezone.utc)
    url = TV_URL.format(start=(utc - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00.000Z"),
                        end=(utc + timedelta(days=1)).strftime("%Y-%m-%dT23:59:59.000Z"))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json",
                                               "Origin": "https://www.tradingview.com",
                                               "Referer": "https://www.tradingview.com/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    rows = data.get("result", []) if isinstance(data, dict) else data
    out = []
    for ev in rows:
        ccy, imp = TV_CCY.get(ev.get("country")), TV_IMP.get(ev.get("importance"))
        if not ccy or not imp:
            continue
        try:
            dt = datetime.fromisoformat(str(ev["date"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        out.append({"title": ev.get("title") or ev.get("indicator") or "Event", "ccy": ccy, "imp": imp, "dt": dt,
                    "f": show(ev.get("forecast"), ev), "p": show(ev.get("previous"), ev),
                    "a": show(ev.get("actual"), ev), "fn": num(ev.get("forecast")), "an": num(ev.get("actual"))})
    return out


def load_forexfactory():
    """Backup source: schedule, impact, forecast and previous only (no actual figures)."""
    out = []
    for ev in fetch():
        imp = IMPACT.get(ev.get("impact"))
        if not imp or ev.get("country") not in CCYS:
            continue
        try:
            dt = datetime.fromisoformat(ev["date"])
        except (KeyError, ValueError):
            continue
        out.append({"title": ev["title"], "ccy": ev["country"], "imp": imp, "dt": dt,
                    "f": (ev.get("forecast") or "").strip(), "p": (ev.get("previous") or "").strip(),
                    "a": "", "fn": None, "an": None})
    return out


def apply_actual(card, e):
    if not e["a"]:
        return False
    card["a"] = e["a"]
    if card["f"] == "n/a" and e["f"]:
        card["f"] = e["f"]
    a, fv, kind = e["an"], e["fn"], card["_kind"]
    if a is None or fv is None or kind in TONE:
        card["res"] = f"Released figure: {e['a']}. Compare it with the scenarios above."
        return True
    if a == fv:
        label = "In line"
    elif kind in SUPPLY or kind in DOWN_IS_STRONG:
        label = "Weaker" if a > fv else "Stronger"
    else:
        label = "Stronger" if a > fv else "Weaker"
    card["res"] = f"Released {e['a']} against a forecast of {e['f']}. This matches the {label} scenario."
    return True


def classify(title):
    for kind, pat, why in RULES:
        if re.search(pat, title, re.I):
            return kind, why


def effect(ccy, strong, kind):
    """Buy and sell lists if `ccy` turns out stronger (True) or weaker (False)."""
    buy, sell = [], []
    for p in PAIRS:
        base, quote = p[:3], p[3:]
        if ccy == base:
            (buy if strong else sell).append(p)
        elif ccy == quote:
            (sell if strong else buy).append(p)
    if ccy == "USD":
        (sell if strong else buy).extend(METALS)
        if kind in INDEX_KINDS:
            (sell if strong else buy).extend(INDICES)
    return buy, sell


def make_card(ev, et, wat, imp):
    title, ccy = ev["title"], ev["country"]
    f, p = (ev.get("forecast") or "").strip(), (ev.get("previous") or "").strip()
    kind, why = classify(title)
    fref = f"forecast ({f})" if f else "forecast"
    d = {"n": title, "c": ccy, "i": imp, "h": et.hour, "m": et.minute,
         "wh": wat.hour, "wm": wat.minute, "f": f or "n/a", "p": p or "n/a",
         "a": None, "why": why, "res": None, "_kind": kind}
    if kind in SUPPLY:
        name = SUPPLY[kind]
        d["g"], d["pairs"] = ["Energy"], name
        d["s"] = {"b": {"t": f"Draw bigger than {fref}: supply tighter.", "u": name, "d": ""},
                  "i": {"t": f"Near {fref}: little reaction."},
                  "m": {"t": f"Draw smaller than {fref}, or a build: supply looser.", "u": "", "d": name}}
        return d
    if kind in TONE:
        up_t, mid_t, dn_t = (f"Hawkish decision or tone: {ccy} supported.",
                             "As expected: muted unless the tone changes.",
                             f"Dovish decision or tone: {ccy} weaker.")
    elif kind in DOWN_IS_STRONG:
        up_t, mid_t, dn_t = (f"Below {fref}: {ccy} supported.", f"Near {fref}: muted. Watch for a fade.",
                             f"Above {fref}: {ccy} weaker.")
    else:
        up_t, mid_t, dn_t = (f"Above {fref}: {ccy} supported.", f"Near {fref}: muted. Watch for a fade.",
                             f"Below {fref}: {ccy} weaker.")
    bb, bs = effect(ccy, True, kind)
    mb, ms = effect(ccy, False, kind)
    d["s"] = {"b": {"t": up_t, "u": ", ".join(bb), "d": ", ".join(bs)},
              "i": {"t": mid_t},
              "m": {"t": dn_t, "u": ", ".join(mb), "d": ", ".join(ms)}}
    d["pairs"] = ", ".join(dict.fromkeys(bb + bs))
    g, ind = ["FX"], []
    if ccy == "USD":
        g += ["Metals", "Indices", "Crypto"]
        if kind not in INDEX_KINDS:
            ind.append("Indices can react either way: strong data helps growth but raises rate fears.")
        ind.append("BTC, ETH: indirect, via the dollar and risk mood.")
    d["g"], d["ind"] = g, " ".join(ind)
    return d


def fetch():
    req = urllib.request.Request(FEED, headers={"User-Agent": "Mozilla/5.0 (village-news-board)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    now = datetime.now(WAT)
    today = now.date()
    try:
        events = load_tradingview(now)
        source = "TradingView"
        if not events:
            raise ValueError("TradingView returned no events")
    except Exception as exc:
        print("TradingView unavailable, using backup feed:", exc)
        try:
            events, source = load_forexfactory(), "backup feed"
        except Exception as exc2:
            print("Could not read the calendar feed:", exc2)
            sys.exit(1)
    E, L = [], []
    hit = 0
    for ev in events:
        et, wat = ev["dt"].astimezone(ET), ev["dt"].astimezone(WAT)
        if wat.date() != today:
            continue
        if ev["imp"] >= 2:
            card = make_card({"title": ev["title"], "country": ev["ccy"],
                              "forecast": ev["f"], "previous": ev["p"]}, et, wat, ev["imp"])
            hit += apply_actual(card, ev)
            E.append(card)
        else:
            L.append({"n": ev["title"], "c": ev["ccy"], "i": 1, "h": et.hour, "m": et.minute,
                      "wh": wat.hour, "wm": wat.minute})
    E.sort(key=lambda e: (e["wh"], e["wm"]))
    print(f"Source: {source}. Actuals found for {hit} of {len(E)} events")
    for e in E:
        e.pop("_kind", None)
    hi = [e for e in E if e["i"] == 3]
    md = [e for e in E if e["i"] == 2]
    ny = sum(1 for e in E if 8 <= e["h"] < 17)
    if E:
        names = ", ".join(html.escape(f'{e["c"]} {e["n"]}') for e in hi[:4])
        summary = f"<b>{len(hi)} high-impact</b> and {len(md)} medium-impact events today."
        if names:
            summary += f" High impact: {names}."
        summary += f" {ny} fall in the NY window."
    else:
        summary = "<b>Quiet day.</b> No high or medium impact events for the tracked currencies."
    updated = now.strftime("Updated %I:%M %p WAT, %A %d %B %Y").replace(" 0", " ")

    def js(x):
        return json.dumps(x, ensure_ascii=False).replace("</", "<\\/")

    page = open("template.html", encoding="utf-8").read()
    page = page.replace("Actual figure is not tracked in this version. Check your calendar after the release.",
                        "Waiting for the release. The actual figure appears here once the page refreshes after it is published.")
    page = (page.replace("__E__", js(E)).replace("__L__", js(L)).replace("__H__", "[]")
            .replace("__SUMMARY__", summary).replace("__UPDATED__", html.escape(updated)))
    open("index.html", "w", encoding="utf-8").write(page)
    print(f"Built index.html: {len(E)} cards, {len(L)} low-impact rows")


if __name__ == "__main__":
    main()
