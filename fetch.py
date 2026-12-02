"""Pull market data from Yahoo Finance for the Family Portfolio Watch page.

  python fetch.py analyst   # analyst targets + Buy/Hold/Sell counts (once a day)
  python fetch.py prices    # prices + daily change, then build market.json

Inputs:  universe.json, extra_tickers.txt, out/analyst.json (from the last analyst run)
Outputs: out/analyst.json, out/market.json  (pushed to the `data` branch by the workflow)

Data comes from Yahoo Finance's public endpoints through the yfinance library.
For personal use only, per Yahoo's terms.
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
MIN_PRICED = 0.8  # refuse to publish if fewer than 80% of tickers got a price


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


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


def load_tickers():
    uni = json.load(open(os.path.join(ROOT, "universe.json")))["tickers"]
    extra = []
    path = os.path.join(ROOT, "extra_tickers.txt")
    if os.path.exists(path):
        for line in open(path):
            t = line.split("#")[0].strip().upper()
            if t and t not in uni and t not in extra:
                extra.append(t)
    return uni, extra


# ---------------------------------------------------------------- Yahoo calls
_yf = None


def yahoo():
    global _yf
    if _yf is None:
        from yfinance.data import YfData
        _yf = YfData()
    return _yf


def get_json(url, params, tries=4):
    """GET with backoff on rate limits and server errors."""
    for i in range(tries):
        try:
            return yahoo().get_raw_json(url, params=params, timeout=30)
        except Exception as e:  # HTTPError, YFRateLimitError, timeouts
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code == 404:
                return None
            wait = 5 * (2 ** i)
            log(f"  retry {i + 1}/{tries} after {type(e).__name__} {code or ''}: waiting {wait}s")
            time.sleep(wait)
    return None


def fetch_quotes(symbols, chunk=50):
    """Batch quotes: {SYM: {price, chg, prev, time, state, currency}}."""
    out = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        res = get_json(QUOTE_URL, {"symbols": ",".join(part), "formatted": "false", "lang": "en-US", "region": "US"})
        rows = (((res or {}).get("quoteResponse") or {}).get("result")) or []
        for r in rows:
            out[str(r.get("symbol", "")).upper()] = parse_quote(r)
        time.sleep(0.5)
    return {k: v for k, v in out.items() if v}


def parse_quote(r):
    price = num(r.get("regularMarketPrice"))
    if not price or price <= 0:
        return None
    prev = num(r.get("regularMarketPreviousClose"))
    chg = num(r.get("regularMarketChangePercent"))
    if chg is None and prev:
        chg = (price / prev - 1) * 100
    return {"price": price, "chg": chg, "time": r.get("regularMarketTime"),
            "state": r.get("marketState"), "currency": r.get("currency")}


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
        out[s] = {"price": price, "chg": chg, "time": None, "state": None, "currency": "USD"}
    return out


def fetch_analyst(symbol):
    res = get_json(SUMMARY_URL + symbol, {"modules": "financialData,recommendationTrend", "formatted": "false",
                                          "lang": "en-US", "region": "US", "symbol": symbol})
    try:
        r = res["quoteSummary"]["result"][0]
    except (TypeError, KeyError, IndexError):
        return None
    return parse_analyst(r)


def parse_analyst(r):
    fd = r.get("financialData") or {}
    rec = None
    for row in ((r.get("recommendationTrend") or {}).get("trend") or []):
        if row.get("period") == "0m":
            rec = [int(num(row.get(k)) or 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")]
            break
    a = {"mean": num(fd.get("targetMeanPrice")), "low": num(fd.get("targetLowPrice")),
         "high": num(fd.get("targetHighPrice")), "median": num(fd.get("targetMedianPrice")),
         "n": int(num(fd.get("numberOfAnalystOpinions")) or 0), "r": rec if rec and sum(rec) else None}
    return a if (a["mean"] or a["r"]) else None


# ---------------------------------------------------------------- building
def r2(x, d=2):
    return None if x is None else round(x, d)


def upside(price, a):
    if not a or not price or not a.get("mean"):
        return None
    return a["mean"] / price - 1


def build_ideas(uni, quotes, analyst):
    """Lower-priced ideas: same rules the page describes under 'Lower-priced ideas'."""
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


def build_market(uni, extra, quotes, analyst_doc):
    analyst = analyst_doc.get("t", {})
    q = {}
    for t in list(uni) + extra:
        qt = quotes.get(t)
        if not qt or (qt.get("currency") and qt["currency"] != "USD"):
            continue
        a = analyst.get(t) or {}
        is_fund = uni.get(t, {}).get("k") == "e"
        q[t] = [r2(qt["price"], 4), r2(qt["chg"]),
                None if is_fund else r2(a.get("mean")),
                None if is_fund else r2(a.get("low")),
                None if is_fund else r2(a.get("high"))]
    states = [v.get("state") for v in quotes.values() if v.get("state")]
    times = [v["time"] for v in quotes.values() if isinstance(v.get("time"), (int, float))]
    return {
        "asOf": now_iso(),
        "quoteTime": dt.datetime.fromtimestamp(max(times), dt.timezone.utc).isoformat().replace("+00:00", "Z") if times else None,
        "marketState": max(set(states), key=states.count) if states else None,
        "source": "Yahoo Finance",
        "fields": ["price", "chgPct", "target", "targetLow", "targetHigh"],
        "q": q,
        "analystAsOf": analyst_doc.get("asOf"),
        "ideasAsOf": analyst_doc.get("asOf"),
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


def cmd_analyst():
    uni, extra = load_tickers()
    stocks = [t for t, v in uni.items() if v.get("k") == "s"] + extra
    old = read_json(os.path.join(OUT, "analyst.json"), {}).get("t", {})
    got = {}
    for i, t in enumerate(stocks):
        a = fetch_analyst(t)
        if a:
            got[t] = a
        elif t in old:
            got[t] = old[t]  # keep yesterday's numbers rather than dropping the stock
        if i % 50 == 49:
            log(f"  analyst {i + 1}/{len(stocks)}")
        time.sleep(0.35)
    fresh = sum(1 for t in stocks if t in got and got[t] is not old.get(t))
    log(f"analyst data: {fresh} fresh, {len(got)} total of {len(stocks)} stocks")
    if fresh < 0.5 * len(stocks):
        log("ERROR: fewer than half the stocks returned analyst data; keeping the previous file")
        sys.exit(1)
    write_json(os.path.join(OUT, "analyst.json"), {"asOf": now_iso(), "source": "Yahoo Finance", "t": got})


def cmd_prices():
    uni, extra = load_tickers()
    symbols = list(uni) + extra
    quotes = fetch_quotes(symbols)
    missing = [s for s in symbols if s not in quotes]
    if missing:
        log(f"batch quote missed {len(missing)}: {' '.join(missing[:40])}")
        quotes.update(fetch_quotes_fallback(missing))
    priced = sum(1 for t in uni if t in quotes)
    log(f"priced {priced} of {len(uni)} list tickers, {sum(1 for t in extra if t in quotes)} of {len(extra)} extras")
    if priced < MIN_PRICED * len(uni):
        log("ERROR: fewer than 80% of tickers priced; keeping the previous file")
        sys.exit(1)
    analyst_doc = read_json(os.path.join(OUT, "analyst.json"), {})
    market = build_market(uni, extra, quotes, analyst_doc)
    write_json(os.path.join(OUT, "market.json"), market)
    log(f"wrote market.json: {len(market['q'])} quotes, {len(market['ideas'])} ideas, state {market['marketState']}")


if __name__ == "__main__":
    {"analyst": cmd_analyst, "prices": cmd_prices}[sys.argv[1]]()
