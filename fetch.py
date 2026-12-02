"""Pull market data from Yahoo Finance for the Portfolio Watch pages.

  python fetch.py analyst   # once a day: analyst targets and ratings, company profiles,
                            # earnings dates, the lower-priced-ideas screen, economic calendar
  python fetch.py prices    # every run: prices and daily change, then build market.json
  python fetch.py news      # every run: recent Yahoo Finance headlines for your stocks and the market

Inputs:  universe.json         the stocks and funds the pages know about
         my_tickers.txt        your holdings and watch list (prices, news, earnings dates)
         extra_tickers.txt     other tickers to price (Top picks on the Family page)
         out/analyst.json      saved by the last analyst run
Outputs: out/analyst.json, out/market.json, out/news.json  (pushed to the `data` branch)

Data comes from Yahoo Finance's public endpoints through the yfinance library,
for personal use only, per Yahoo's terms.
"""
import datetime as dt
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "out")
QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
SUMMARY_URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/"
MIN_PRICED = 0.8  # refuse to publish if fewer than 80% of the list got a price
PULSE = [("S&P 500", "^GSPC"), ("Nasdaq 100", "^NDX"), ("VIX", "^VIX"),
         ("Gold", "GC=F"), ("Oil", "CL=F"), ("Bitcoin", "BTC-USD")]
SCREEN_MAX_PRICE = 30
SCREEN_LIMIT = 300


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def ts_iso(sec):
    try:
        return dt.datetime.fromtimestamp(int(sec), dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def num(x):
    if isinstance(x, dict):  # Yahoo sometimes wraps numbers as {"raw": ..., "fmt": ...}
        x = x.get("raw")
    if isinstance(x, bool) or x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def text(x, n=None):
    s = " ".join(str(x or "").split())
    return s[:n] if n else s


def read_list(name):
    out, path = [], os.path.join(ROOT, name)
    if os.path.exists(path):
        for line in open(path):
            t = line.split("#")[0].strip().upper()
            if t and t not in out:
                out.append(t)
    return out


def load_tickers():
    uni = json.load(open(os.path.join(ROOT, "universe.json")))["tickers"]
    mine = read_list("my_tickers.txt")
    extra = [t for t in read_list("extra_tickers.txt") + mine if t not in uni]
    extra = list(dict.fromkeys(extra))
    return uni, mine, extra


def is_crypto(t):
    return t.endswith("-USD")


# ---------------------------------------------------------------- Yahoo calls
_yf = None
_fail_streak = 0  # consecutive requests that failed even after retries (Yahoo rate limits)


def yahoo():
    global _yf
    if _yf is None:
        from yfinance.data import YfData
        _yf = YfData()
    return _yf


def get_json(url, params, tries=4):
    """GET with backoff on rate limits and server errors."""
    global _fail_streak
    for i in range(tries):
        try:
            res = yahoo().get_raw_json(url, params=params, timeout=30)
            _fail_streak = 0
            return res
        except Exception as e:  # HTTPError, YFRateLimitError, timeouts
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code == 404:
                _fail_streak = 0
                return None
            wait = 5 * (2 ** i)
            log(f"  retry {i + 1}/{tries} after {type(e).__name__} {code or ''}: waiting {wait}s")
            time.sleep(wait)
    _fail_streak += 1
    return None


def fetch_quotes(symbols, chunk=50):
    """Batch quotes: {SYM: {price, chg, time, state, currency, name, type, mcap}}."""
    out = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        res = get_json(QUOTE_URL, {"symbols": ",".join(part), "formatted": "false", "lang": "en-US", "region": "US"})
        rows = (((res or {}).get("quoteResponse") or {}).get("result")) or []
        for r in rows:
            q = parse_quote(r)
            if q:
                out[str(r.get("symbol", "")).upper()] = q
        time.sleep(0.5)
    return out


def parse_quote(r):
    price = num(r.get("regularMarketPrice"))
    if not price or price <= 0:
        return None
    prev = num(r.get("regularMarketPreviousClose"))
    chg = num(r.get("regularMarketChangePercent"))
    if chg is None and prev:
        chg = (price / prev - 1) * 100
    return {"price": price, "chg": chg, "time": r.get("regularMarketTime"), "state": r.get("marketState"),
            "currency": r.get("currency"), "name": text(r.get("shortName") or r.get("longName"), 60),
            "type": r.get("quoteType"), "mcap": num(r.get("marketCap"))}


def fetch_quotes_fallback(symbols):
    """Daily bars for anything the batch call missed."""
    if not symbols:
        return {}
    import yfinance as yf
    out = {}
    try:
        df = yf.download(symbols, period="5d", interval="1d", group_by="ticker", auto_adjust=False,
                         threads=True, progress=False)
    except Exception as e:
        log(f"  fallback download failed: {e}")
        return out
    for s in symbols:
        try:
            closes = (df[s]["Close"] if len(symbols) > 1 else df["Close"]).dropna().tolist()
        except Exception:
            continue
        if not closes:
            continue
        price = float(closes[-1])
        chg = (price / float(closes[-2]) - 1) * 100 if len(closes) > 1 and closes[-2] else None
        out[s] = {"price": price, "chg": chg, "time": None, "state": None, "currency": "USD", "name": "", "type": None, "mcap": None}
    return out


def fetch_summary(symbol, profile=False):
    mods = "financialData,recommendationTrend" + (",assetProfile,calendarEvents" if profile else "")
    res = get_json(SUMMARY_URL + symbol, {"modules": mods, "formatted": "false", "lang": "en-US", "region": "US", "symbol": symbol}, tries=3)
    try:
        r = res["quoteSummary"]["result"][0]
    except (TypeError, KeyError, IndexError):
        return None
    return parse_summary(r)


def parse_summary(r):
    fd = r.get("financialData") or {}
    rec = None
    for row in ((r.get("recommendationTrend") or {}).get("trend") or []):
        if row.get("period") == "0m":
            rec = [int(num(row.get(k)) or 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")]
            break
    a = {"mean": num(fd.get("targetMeanPrice")), "low": num(fd.get("targetLowPrice")),
         "high": num(fd.get("targetHighPrice")), "median": num(fd.get("targetMedianPrice")),
         "n": int(num(fd.get("numberOfAnalystOpinions")) or 0), "r": rec if rec and sum(rec) else None}
    prof = r.get("assetProfile") or {}
    if prof.get("sector") or prof.get("industry"):
        a["sector"], a["industry"] = text(prof.get("sector"), 40), text(prof.get("industry"), 60)
    cal = r.get("calendarEvents") or {}
    dates = [ts_iso(num(d)) for d in ((cal.get("earnings") or {}).get("earningsDate") or []) if num(d)]
    if dates:
        a["earn"] = dates[0][:10]
    if num(cal.get("exDividendDate")):
        a["exdiv"] = (ts_iso(num(cal.get("exDividendDate"))) or "")[:10]
    keep = a["mean"] or a["r"] or a.get("sector") or a.get("earn")
    return a if keep else None


def run_screen():
    """US stocks $1-$30, worth over $1 billion, trading over a million shares a day."""
    import yfinance as yf
    from yfinance import EquityQuery as Q
    query = Q("and", [Q("eq", ["region", "us"]), Q("is-in", ["exchange", "NMS", "NYQ", "NGM", "NCM", "ASE"]),
                      Q("gt", ["intradaymarketcap", 1e9]), Q("btwn", ["intradayprice", 1, SCREEN_MAX_PRICE]),
                      Q("gt", ["avgdailyvol3m", 1e6])])
    out = []
    for offset in (0, 250):
        res = yf.screen(query, offset=offset, size=250, sortField="intradaymarketcap", sortAsc=False) or {}
        rows = res.get("quotes") or []
        for r in rows:
            t, price = str(r.get("symbol", "")).upper(), num(r.get("regularMarketPrice"))
            if t and price:
                out.append({"t": t, "n": text(r.get("shortName") or r.get("longName"), 60), "mc": num(r.get("marketCap"))})
        if len(rows) < 250 or len(out) >= SCREEN_LIMIT:
            break
        time.sleep(1)
    return out[:SCREEN_LIMIT]


def fetch_econ(days=21):
    """US economic releases for the next three weeks. Yahoo returns at most 100 events
    per call across all countries, so ask one day at a time and page through busy days."""
    import warnings
    import yfinance as yf
    warnings.filterwarnings("ignore", category=UserWarning)
    clean = lambda v: None if v is None or (isinstance(v, float) and v != v) else text(v, 30)
    cal, today = yf.Calendars(), dt.date.today()
    seen, out = set(), []
    for k in range(days):
        d0 = today + dt.timedelta(days=k)
        for page in range(4):
            df = cal.get_economic_events_calendar(start=d0.isoformat(), end=(d0 + dt.timedelta(days=1)).isoformat(),
                                                  limit=100, offset=page * 100, force=True)
            rows = [] if df is None or len(df) == 0 else df.reset_index().to_dict("records")
            for rec in rows:
                low = {str(key).lower(): v for key, v in rec.items()}
                if str(low.get("region", "")).upper() not in ("US", "USA", "UNITED STATES"):
                    continue
                when = low.get("event time")
                when = when.isoformat() if hasattr(when, "isoformat") else text(when, 40)
                item = {"d": when, "e": text(low.get("event"), 90), "p": clean(low.get("for")),
                        "x": clean(low.get("expected")), "l": clean(low.get("last"))}
                key = (item["e"], str(item["d"])[:10])
                if item["e"] and key not in seen:
                    seen.add(key)
                    out.append(item)
            time.sleep(0.3)
            if len(rows) < 100:
                break
    out.sort(key=lambda x: str(x["d"]))
    return out[:120]


def fetch_pulse_refs():
    """Closes about a week and a month ago, for the market pulse."""
    import yfinance as yf
    syms = [s for _, s in PULSE]
    df = yf.download(syms, period="3mo", interval="1d", group_by="ticker", auto_adjust=False, threads=True, progress=False)
    out = {}
    for s in syms:
        try:
            closes = df[s]["Close"].dropna().tolist()
        except Exception:
            continue
        if len(closes) >= 22:
            out[s] = {"w": round(float(closes[-6]), 4), "m": round(float(closes[-22]), 4)}
    return out


def news_item(c, fallback_id=""):
    """One Yahoo news article (new or old format) -> {id, h, s, ts, src, u}."""
    content = c.get("content") if isinstance(c.get("content"), dict) else c
    url = ((content.get("canonicalUrl") or {}).get("url") or (content.get("clickThroughUrl") or {}).get("url")
           or content.get("link") or "")
    ts = content.get("pubDate") or content.get("displayTime") or ts_iso(content.get("providerPublishTime"))
    src = (content.get("provider") or {}).get("displayName") or content.get("publisher") or ""
    item = {"id": text(c.get("id") or content.get("id") or c.get("uuid") or fallback_id, 64), "h": text(content.get("title"), 200),
            "s": text(content.get("summary") or content.get("description"), 500), "ts": text(ts, 25), "src": text(src, 60),
            "u": url if str(url).startswith("https://") else ""}
    return item if item["h"] else None


# ---------------------------------------------------------------- building
def r2(x, d=2):
    return None if x is None else round(x, d)


def upside(price, a):
    if not a or not price or not a.get("mean"):
        return None
    return a["mean"] / price - 1


def build_ideas(uni, quotes, analyst):
    """Family page 'Lower-priced ideas': stocks under $30 on the main list."""
    out = []
    for t, info in uni.items():
        if info.get("k") != "s" or t not in quotes:
            continue
        price, a = quotes[t]["price"], analyst.get(t)
        up = upside(price, a)
        if up is None or price > 30 or up < 0.2 or not a.get("r"):
            continue
        if a.get("low") is not None and a.get("low") == a.get("high"):
            continue  # a single analyst's target
        r = a["r"]
        n, share = sum(r), (r[0] + r[1]) / sum(r)
        if up >= 0.9 and n >= 6 and share >= 0.75:
            g = "spec"
        elif up < 0.9 and n >= 8 and share >= 0.6:
            g = "steady"
        else:
            continue
        out.append({"t": t, "g": g, "r": r, "up": round(up, 4)})
    out.sort(key=lambda x: -x["up"])
    return [x for x in out if x["g"] == "steady"][:8] + [x for x in out if x["g"] == "spec"][:10]


TYPE = {"ETF": "e", "EQUITY": "s", "CRYPTOCURRENCY": "c", "MUTUALFUND": "e"}


def build_market(uni, mine, extra, quotes, doc):
    analyst = doc.get("t", {})
    screen = doc.get("screen", [])
    pulse_syms = {s for _, s in PULSE}
    q, r, names, types, sec = {}, {}, {}, {}, {}
    order = list(uni) + extra + [s["t"] for s in screen]
    for t in dict.fromkeys(order):
        qt = quotes.get(t)
        if t in pulse_syms and t not in mine:
            continue
        if not qt or (qt.get("currency") and qt["currency"] != "USD"):
            continue
        a = analyst.get(t) or {}
        kind = uni.get(t, {}).get("k") or TYPE.get(qt.get("type") or "", "s")
        fund = kind == "e" or is_crypto(t)
        q[t] = [r2(qt["price"], 6 if qt["price"] < 1 else 4), r2(qt["chg"]),
                None if fund else r2(a.get("mean")), None if fund else r2(a.get("low")), None if fund else r2(a.get("high"))]
        if a.get("r") and not fund:
            r[t] = a["r"]
        names[t] = uni.get(t, {}).get("n") or qt.get("name") or ""
        types[t] = "c" if is_crypto(t) else kind
        if a.get("sector") or a.get("industry"):
            sec[t] = [a.get("sector", ""), a.get("industry", "")]
        elif t in uni and uni[t].get("s"):
            sec[t] = [uni[t]["s"], ""]
    refs = doc.get("pulseRefs", {})
    pulse = []
    for label, s in PULSE:
        qt = quotes.get(s)
        if not qt:
            continue
        ref = refs.get(s, {})
        pulse.append({"k": label, "s": s, "v": r2(qt["price"]), "d1": r2(qt["chg"]),
                      "d5": r2((qt["price"] / ref["w"] - 1) * 100) if ref.get("w") else None,
                      "d21": r2((qt["price"] / ref["m"] - 1) * 100) if ref.get("m") else None})
    earn = {t: {k: v for k, v in (("e", analyst[t].get("earn")), ("x", analyst[t].get("exdiv"))) if v}
            for t in mine if t in analyst and (analyst[t].get("earn") or analyst[t].get("exdiv"))}
    states = [v.get("state") for t, v in quotes.items() if t in uni and v.get("state")]
    times = [v["time"] for t, v in quotes.items() if t in uni and isinstance(v.get("time"), (int, float))]
    return {
        "asOf": now_iso(),
        "quoteTime": ts_iso(max(times)) if times else None,
        "marketState": max(set(states), key=states.count) if states else None,
        "source": "Yahoo Finance",
        "fields": ["price", "chgPct", "target", "targetLow", "targetHigh"],
        "q": q, "r": r, "n": names, "ty": types, "sec": sec,
        "mine": mine,
        "pulse": pulse,
        "screen": [{"t": s["t"], "mc": r2((s.get("mc") or 0) / 1e9, 1)} for s in screen if s["t"] in q],
        "screenAsOf": doc.get("screenAsOf"),
        "econ": doc.get("econ", []),
        "earn": earn,
        "analystAsOf": doc.get("asOf"),
        "ideasAsOf": doc.get("asOf"),
        "ideas": build_ideas(uni, quotes, analyst),
    }


# ---------------------------------------------------------------- commands
def read_json(path, default):
    try:
        return json.load(open(path))
    except Exception:
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)


def step(label, fn, default):
    try:
        return fn()
    except Exception as e:
        log(f"WARNING: {label} failed: {type(e).__name__}: {e}")
        return default


def cmd_analyst():
    uni, mine, extra = load_tickers()
    old = read_json(os.path.join(OUT, "analyst.json"), {})
    old_t = old.get("t", {})
    screen = step("screen", run_screen, None)
    if screen is None:
        screen = old.get("screen", [])
        screen_at = old.get("screenAsOf")
    else:
        screen_at = now_iso()
        log(f"screen: {len(screen)} stocks")
    stocks = [t for t, v in uni.items() if v.get("k") == "s"] + [t for t in extra if not is_crypto(t)]
    stocks += [s["t"] for s in screen if s["t"] not in uni and s["t"] not in stocks]
    mine_set = set(mine)
    got, fresh = {}, 0
    for i, t in enumerate(stocks):
        if _fail_streak >= 6:
            log(f"Yahoo is refusing requests; keeping the previous numbers for the last {len(stocks) - i} stocks")
            got.update({x: old_t[x] for x in stocks[i:] if x in old_t})
            break
        a = fetch_summary(t, profile=t in mine_set or t not in uni)
        if a:
            got[t], fresh = a, fresh + 1
        elif t in old_t:
            got[t] = old_t[t]  # keep the last numbers rather than dropping the stock
        if i % 100 == 99:
            log(f"  analyst {i + 1}/{len(stocks)}")
        time.sleep(0.3)
    for t in mine:  # funds you own: profile and dividend dates only
        if t not in got and not is_crypto(t) and uni.get(t, {}).get("k") == "e":
            a = fetch_summary(t, profile=True)
            if a:
                got[t] = a
            time.sleep(0.3)
    log(f"analyst data: {fresh} fresh, {len(got)} total of {len(stocks)} stocks")
    econ = step("economic calendar", fetch_econ, None)
    refs = step("pulse history", fetch_pulse_refs, None)
    write_json(os.path.join(OUT, "analyst.json"), {
        "asOf": now_iso() if fresh >= 0.5 * len(stocks) else old.get("asOf"), "source": "Yahoo Finance", "t": got,
        "screen": screen, "screenAsOf": screen_at,
        "econ": econ if econ is not None else old.get("econ", []),
        "pulseRefs": refs if refs else old.get("pulseRefs", {}),
    })
    if fresh < 0.5 * len(stocks):
        log("ERROR: fewer than half the stocks returned fresh analyst data; kept the previous numbers")
        sys.exit(1)


def cmd_prices():
    uni, mine, extra = load_tickers()
    doc = read_json(os.path.join(OUT, "analyst.json"), {})
    screen_syms = [s["t"] for s in doc.get("screen", [])]
    symbols = list(dict.fromkeys(list(uni) + extra + screen_syms + [s for _, s in PULSE]))
    quotes = fetch_quotes(symbols)
    missing = [s for s in list(uni) + extra if s not in quotes]
    if missing:
        log(f"batch quote missed {len(missing)}: {' '.join(missing[:40])}")
        quotes.update(fetch_quotes_fallback(missing))
    priced = sum(1 for t in uni if t in quotes)
    log(f"priced {priced} of {len(uni)} list tickers, {sum(1 for t in extra if t in quotes)} of {len(extra)} extras, "
        f"{sum(1 for t in screen_syms if t in quotes)} of {len(screen_syms)} screened")
    not_found = [t for t in mine if t not in quotes]
    if not_found:
        log(f"no Yahoo price for: {' '.join(not_found)}")
    if priced < MIN_PRICED * len(uni):
        log("ERROR: fewer than 80% of tickers priced; keeping the previous file")
        sys.exit(1)
    market = build_market(uni, mine, extra, quotes, doc)
    write_json(os.path.join(OUT, "market.json"), market)
    log(f"wrote market.json: {len(market['q'])} quotes, {len(market['r'])} with ratings, {len(market['pulse'])} pulse, "
        f"{len(market['screen'])} screened, {len(market['ideas'])} ideas, state {market['marketState']}")


def cmd_news():
    import yfinance as yf
    _, mine, _ = load_tickers()
    out = {"asOf": now_iso(), "source": "Yahoo Finance", "market": [], "macro": [], "t": {}}
    for key, query in (("market", "stock market today"), ("macro", "Federal Reserve")):
        res = step(f"news search {key}", lambda: yf.Search(query, max_results=0, news_count=20, enable_fuzzy_query=False).news, [])
        out[key] = [x for x in (news_item(c) for c in res or []) if x]
        time.sleep(0.5)
    count = 0
    for t in mine:
        items = step(f"news {t}", lambda: yf.Ticker(t).get_news(count=10, tab="news"), [])
        got = [x for x in (news_item(c) for c in items or []) if x]
        if got:
            out["t"][t] = got
            count += len(got)
        time.sleep(0.4)
    log(f"news: {len(out['market'])} market, {len(out['macro'])} macro, {count} items for {len(out['t'])} of {len(mine)} tickers")
    if not count and not out["market"]:
        log("ERROR: no news came back; keeping the previous file")
        sys.exit(1)
    write_json(os.path.join(OUT, "news.json"), out)


if __name__ == "__main__":
    {"analyst": cmd_analyst, "prices": cmd_prices, "news": cmd_news}[sys.argv[1]]()
