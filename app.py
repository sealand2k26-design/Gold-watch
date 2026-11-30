#!/usr/bin/env python3
"""
Gold Macro Watch
----------------
Live indicator tracker + scenario engine for the gold thesis locked on 2026-11-27.

Data sources (all free, no API keys):
  - Yahoo Finance chart API  -> spot/futures prices, equity indices
  - FRED fredgraph.csv       -> Treasury yields, real yields, Fed funds, core PCE

Anything with no free feed (CDS spreads, central-bank tonnage, ETF tonnage)
lives in config.json and is edited by hand, with a visible "stale" marker.
"""

import csv
import io
import html as html_mod
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

# Market prices move intraday; FRED series are daily/monthly, so they get a
# much longer TTL. FRED also throttles bursts, so those calls are serialized.
TTL_MARKET = 120     # 2 min — matches the 60s page poll so refreshes feel live
TTL_MACRO = 3600     # 1 hour

app = Flask(__name__, static_folder=os.path.join(APP_DIR, "static"))

# Yahoo requires a browser User-Agent or it returns 403.
# FRED does the exact opposite: its WAF drops browser UA strings coming from
# non-browser TLS clients, but serves a plain curl UA instantly. Each host
# therefore gets its own identity.
UA_BROWSER = {
    # A COMPLETE browser string matters twice over. A truncated one (no
    # Chrome version, no Safari token) gets bucketed as an unknown client by
    # Shopify and Cloudflare, which then serve a STALE cached page - Sona was
    # handing us yesterday's rate sheet for exactly that reason. But the full
    # macOS string trips Yahoo's rate limiter (429). The full Windows string
    # satisfies both, and yahoo() carries its own fallback list in case that
    # changes again.
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/122.0.0.0 Safari/537.36",
}
UA_PLAIN = {"User-Agent": "curl/8.5.0", "Accept": "*/*"}

DISK_CACHE = os.path.join(APP_DIR, ".cache.json")

# A requests.Session is not safe to share across threads — the connection pool
# deadlocks when the warm-up thread and a Flask request thread both use it.
# One session per thread, per host-profile, gives keep-alive without the hazard.
_local = threading.local()


def session(profile="browser"):
    attr = f"s_{profile}"
    s = getattr(_local, attr, None)
    if s is None:
        s = requests.Session()
        s.headers.clear()
        s.headers.update(UA_BROWSER if profile == "browser" else UA_PLAIN)
        s.mount("https://", requests.adapters.HTTPAdapter(
            pool_connections=4, pool_maxsize=4, max_retries=1))
        setattr(_local, attr, s)
    return s


_cache = {}
_cache_lock = threading.Lock()


def _load_disk_cache():
    """Seed memory cache from disk so a restart is instant and survives outages."""
    try:
        with open(DISK_CACHE) as f:
            for k, (ts, val) in json.load(f).items():
                _cache[k] = (ts, val)
        print(f"[cache] restored {len(_cache)} entries from disk", flush=True)
    except Exception:
        pass


def _save_disk_cache():
    try:
        with _cache_lock:
            snap = {k: [ts, val] for k, (ts, val) in _cache.items()}
        tmp = DISK_CACHE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snap, f)
        os.replace(tmp, DISK_CACHE)
    except Exception:
        pass


# --------------------------------------------------------------------------
# fetch helpers
# --------------------------------------------------------------------------
def cached(key, fn, ttl=TTL_MARKET):
    """Return cached value, refresh if stale, fall back to stale data on error.

    Serving a slightly stale number beats serving a hole in the dashboard.
    """
    now = time.time()
    hit = _cache.get(key)
    if hit and (now - hit[0]) < ttl:
        return hit[1]
    try:
        val = fn()
        if val is not None:
            with _cache_lock:
                _cache[key] = (now, val)
            return val
    except Exception:
        pass
    return hit[1] if hit else None


def yahoo(symbol, rng="2y"):
    """Latest price, % change, and the historical high/low over `rng`."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    # Yahoo rate-limits by client string and changes its mind about which
    # ones it likes. Losing it silently costs eight indicators at once, so
    # walk a short list rather than accept the first 429.
    r = None
    for ua in (None,
               "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
               "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
               "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"):
        hdrs = {"User-Agent": ua} if ua else None
        r = session().get(url, params={"range": rng, "interval": "1d"},
                          headers=hdrs, timeout=20)
        if r.status_code == 200:
            break
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    meta = res["meta"]

    closes, stamps = [], []
    try:
        quotes = res["indicators"]["quote"][0]["close"]
        for ts, c in zip(res.get("timestamp", []), quotes):
            if c is not None:
                closes.append(float(c))
                stamps.append(ts)
    except Exception:
        pass

    price = meta.get("regularMarketPrice")
    peak = max(closes) if closes else price
    trough = min(closes) if closes else price
    peak_date = None
    if closes:
        peak_date = datetime.fromtimestamp(
            stamps[closes.index(peak)], tz=timezone.utc).strftime("%d %b %Y")

    return {
        "price": price,
        "change_pct": meta.get("regularMarketChangePercent"),
        "peak": peak,
        "peak_date": peak_date,
        "trough": trough,
        "drawdown_pct": ((price / peak - 1) * 100) if (price and peak) else None,
        "series": closes[-180:],
        "asof": datetime.fromtimestamp(
            meta.get("regularMarketTime", time.time()), tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M UTC"),
    }


def fred(series_id):
    """Latest non-empty observation of a FRED series, plus the full rows."""
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv"
    r = session("plain").get(url, params={"id": series_id}, timeout=20)
    r.raise_for_status()
    rows = []
    for row in csv.reader(io.StringIO(r.text)):
        if len(row) == 2 and row[1] not in (".", "value", series_id) and row[0] != "DATE":
            try:
                rows.append((row[0], float(row[1])))
            except ValueError:
                continue
    if not rows:
        return None
    prev = rows[-2][1] if len(rows) > 1 else rows[-1][1]
    return {
        "value": rows[-1][1],
        "date": rows[-1][0],
        "prev": prev,
        "change": rows[-1][1] - prev,
        "rows": rows,
    }


def fred_yoy(series_id):
    """Year-over-year % change of a monthly FRED index series."""
    d = fred(series_id)
    if not d or len(d["rows"]) < 13:
        return None
    latest = d["rows"][-1]
    year_ago = d["rows"][-13]
    yoy = (latest[1] / year_ago[1] - 1) * 100
    prev_latest = d["rows"][-2]
    prev_year = d["rows"][-14]
    prev_yoy = (prev_latest[1] / prev_year[1] - 1) * 100
    return {"value": round(yoy, 2), "date": latest[0],
            "prev": round(prev_yoy, 2), "change": round(yoy - prev_yoy, 2)}


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


# --------------------------------------------------------------------------
# scenario engine
# --------------------------------------------------------------------------
def _load_priors():
    """My considered starting view, read from config so one edit moves it all.

    These were hardcoded here while a separate hand-written forecast section
    stated different numbers, so the page announced a 58% most-likely path in
    one place and a 30% one in another. There is now a single set.
    """
    import os as _os, json as _json
    p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "config.json")
    default = {"A": 0.35, "B": 0.30, "C": 0.25, "D": 0.10}
    try:
        pr = (_json.load(open(p, encoding="utf-8")).get("forecast") or {}).get("priors")
        vals = {k: float(pr[k]) for k in ("A", "B", "C", "D") if k in pr}
        tot = sum(vals.values())
        if len(vals) == 4 and tot > 0:
            return {k: v / tot for k, v in vals.items()}
    except Exception:
        pass
    return default


PRIORS = _load_priors()

SCENARIOS = {
    "A": {"name": "Inflation wins",
          "blurb": "Oil stays bid, Fed hikes through Q1 and keeps going",
          "gold": "$3,000 – $3,400 through H1 2027", "end2027": 3100,
          "colour": "#f85149"},
    "B": {"name": "The credit event",
          "blurb": "AI financing cracks, Fed forced to pivot",
          "gold": "$3,200 first, then $4,500 – $5,500", "end2027": 5000,
          "colour": "#3fb950"},
    "C": {"name": "Grind down, then recover",
          "blurb": "Two more hikes then a long pause",
          "gold": "$3,400 – $4,000, then $4,200 – $4,600 late 2027",
          "end2027": 4400, "colour": "#58a6ff"},
    "D": {"name": "Fiscal accident",
          "blurb": "Debt ceiling or failed auction breaks the long end",
          "gold": "$5,000+ regardless of the Fed", "end2027": 5200,
          "colour": "#f0b429"},
}


def evaluate_signals(ind):
    """Score each live indicator against its thresholds. Returns log-odds nudges."""
    sig = []

    def add(key, label, value, fmt, bands):
        """bands: list of (test, weights, verdict, tone)"""
        if value is None:
            sig.append({"key": key, "label": label, "value": "no data",
                        "verdict": "feed unavailable", "tone": "dead", "weights": {}})
            return
        for test, weights, verdict, tone in bands:
            if test(value):
                sig.append({"key": key, "label": label, "value": fmt(value),
                            "verdict": verdict, "tone": tone, "weights": weights})
                return

    brent = ind.get("brent", {}).get("price")
    add("brent", "Brent crude", brent, lambda v: f"${v:,.2f}", [
        (lambda v: v > 110, {"A": 1.3, "C": -0.9, "B": -0.3},
         "Above $110 — inflation engine firing hard", "bear"),
        (lambda v: v > 100, {"A": 0.6, "C": -0.4},
         "$100–110 — war premium rebuilding", "bear"),
        (lambda v: v >= 85, {},
         "$85–100 — neutral, premium deflating", "neutral"),
        (lambda v: True, {"C": 0.8, "A": -0.7, "B": 0.2},
         "Below $85 — surplus winning, disinflationary", "bull"),
    ])

    pce = ind.get("core_pce", {}).get("value")
    add("core_pce", "Core PCE y/y", pce, lambda v: f"{v:.2f}%", [
        (lambda v: v > 3.5, {"A": 1.4, "C": -1.0},
         "Above 3.5% — Warsh has no choice but to keep hiking", "bear"),
        (lambda v: v > 3.0, {"A": 0.5, "C": -0.2},
         "3.0–3.5% — sticky, hikes stay on the table", "bear"),
        (lambda v: v >= 2.8, {"C": 0.3},
         "2.8–3.0% — drifting the right way", "neutral"),
        (lambda v: True, {"C": 1.0, "A": -1.1, "B": 0.2},
         "Below 2.8% — the pause case is live", "bull"),
    ])

    dgs30 = ind.get("dgs30", {}).get("value")
    add("dgs30", "30-year Treasury", dgs30, lambda v: f"{v:.2f}%", [
        (lambda v: v > 5.75, {"D": 2.2, "C": -0.6},
         "Above 5.75% — term premium breaking, fiscal accident live", "bear"),
        (lambda v: v > 5.50, {"D": 0.9},
         "5.50–5.75% — long end under real stress", "bear"),
        (lambda v: v >= 5.15, {},
         "5.15–5.50% — elevated but contained", "neutral"),
        (lambda v: True, {"D": -0.7, "C": 0.3},
         "Below 5.15% — fiscal pressure easing", "bull"),
    ])

    real = ind.get("real10", {}).get("value")
    add("real10", "10y real yield", real, lambda v: f"{v:.2f}%", [
        (lambda v: v > 3.0, {"A": 1.0, "C": -0.5},
         "Above 3% — maximum opportunity cost on gold", "bear"),
        (lambda v: v >= 2.5, {"A": 0.3},
         "2.5–3.0% — still a real headwind", "neutral"),
        (lambda v: True, {"C": 0.7, "B": 0.4, "A": -0.8},
         "Below 2.5% — headwind fading", "bull"),
    ])

    dxy = ind.get("dxy", {}).get("price")
    add("dxy", "Dollar index", dxy, lambda v: f"{v:.2f}", [
        (lambda v: v > 105, {"A": 0.9, "C": -0.5},
         "Above 105 — dollar wrecking ball still swinging", "bear"),
        (lambda v: v >= 101, {"A": 0.3},
         "101–105 — strong, capping any gold rally", "neutral"),
        (lambda v: v >= 99, {"C": 0.4},
         "99–101 — rolling over, constructive", "bull"),
        (lambda v: True, {"C": 0.8, "B": 0.5, "A": -0.9},
         "Below 99 — dollar peak confirmed, gold bottom likely in", "bull"),
    ])

    ndx_dd = ind.get("ndx", {}).get("drawdown_pct")
    add("ndx", "Nasdaq 100 drawdown", ndx_dd, lambda v: f"{v:.1f}% from peak", [
        (lambda v: v < -30, {"B": 1.8, "C": -0.8},
         "Deeper than −30% — credit contagion odds rising fast", "bull"),
        (lambda v: v < -20, {"B": 0.8, "C": -0.3},
         "−20% to −30% — bear market, forced selling active", "neutral"),
        (lambda v: v < -12, {"B": 0.3},
         "−12% to −20% — correction, not yet systemic", "neutral"),
        (lambda v: True, {"B": -0.9, "C": 0.6},
         "Shallower than −12% — AI stress receding", "neutral"),
    ])

    orcl_dd = ind.get("orcl", {}).get("drawdown_pct")
    add("orcl", "Oracle drawdown (credit proxy)", orcl_dd, lambda v: f"{v:.1f}% from peak", [
        (lambda v: v < -55, {"B": 1.6},
         "Deeper than −55% — market pricing real default risk", "bull"),
        (lambda v: v < -40, {"B": 0.7},
         "−40% to −55% — credit stress elevated", "neutral"),
        (lambda v: True, {"B": -0.5},
         "Shallower than −40% — AI credit holding together", "neutral"),
    ])

    return sig


def run_engine(indicators, manual):
    """Combine priors with live signal nudges into posterior scenario weights."""
    signals = evaluate_signals(indicators)

    # manual credit inputs get their own signal row
    cds = manual.get("oracle_cds_bp", {}).get("value")
    if cds is not None:
        if cds > 400:
            w, verdict, tone = {"B": 2.0, "C": -0.7}, "Above 400bp — scenario B trigger hit", "bull"
        elif cds > 320:
            w, verdict, tone = {"B": 0.8}, "320–400bp — widening, watch closely", "neutral"
        else:
            w, verdict, tone = {"B": -0.4}, "Below 320bp — credit calm for now", "neutral"
        signals.append({"key": "oracle_cds", "label": "Oracle 5y CDS (manual)",
                        "value": f"{cds:.0f} bp", "verdict": verdict,
                        "tone": tone, "weights": w,
                        "stale_date": manual.get("oracle_cds_bp", {}).get("asof")})

    cb = manual.get("cb_buying_tonnes_q", {}).get("value")
    if cb is not None:
        if cb < 200:
            w, verdict, tone = {"B": -0.8, "C": -0.6, "A": 0.7}, "Below 200t — the floor is going", "bear"
        elif cb < 260:
            w, verdict, tone = {"A": 0.3}, "200–260t — official bid softening", "neutral"
        else:
            w, verdict, tone = {"C": 0.5, "B": 0.4, "A": -0.4}, "Above 260t — floor intact", "bull"
        signals.append({"key": "cb_buying", "label": "Central bank buying /qtr (manual)",
                        "value": f"{cb:.0f} t", "verdict": verdict,
                        "tone": tone, "weights": w,
                        "stale_date": manual.get("cb_buying_tonnes_q", {}).get("asof")})

    # Correlated evidence must not be counted as independent evidence.
    #
    # Oracle's share-price collapse, Oracle's CDS and the Nasdaq drawdown
    # are three measurements of one story: stress in AI credit. Summing
    # them pushed the credit scenario from a 30% prior to 59% - and 77% of
    # that update came from Oracle alone, counted twice. Inside a family,
    # take the single strongest reading rather than the sum. The evidence
    # is still heard; it is just not heard three times.
    FAMILIES = {
        "orcl": "ai_credit", "oracle_cds": "ai_credit", "ndx": "ai_credit",
        "core_pce": "inflation", "brent": "inflation",
        "real10": "rates", "dgs30": "rates", "dxy": "rates",
    }
    grouped = {}
    for s in signals:
        fam = FAMILIES.get(s.get("key"), "solo:%s" % s.get("key"))
        for k, delta in (s.get("weights") or {}).items():
            cur = grouped.setdefault(fam, {}).get(k)
            if cur is None or abs(delta) > abs(cur):
                grouped[fam][k] = delta

    logodds = {k: math.log(v) for k, v in PRIORS.items()}
    for fam, weights in grouped.items():
        for k, delta in weights.items():
            logodds[k] = logodds.get(k, 0) + delta * 0.45  # damping factor

    mx = max(logodds.values())
    exps = {k: math.exp(v - mx) for k, v in logodds.items()}
    total = sum(exps.values())
    posterior = {k: round(v / total * 100, 1) for k, v in exps.items()}

    return posterior, signals


# --------------------------------------------------------------------------
# forecast tracking
# --------------------------------------------------------------------------
def track_forecast(gold_price, cfg):
    """Compare live gold against the locked forecast path, interpolated to today."""
    path = cfg["forecast"]["path"]
    today = datetime.now(timezone.utc).date()

    pts = [(datetime.strptime(p["date"], "%Y-%m-%d").date(), p["gold"]) for p in path]
    pts.sort()

    expected = None
    if today <= pts[0][0]:
        expected = pts[0][1]
    elif today >= pts[-1][0]:
        expected = pts[-1][1]
    else:
        for i in range(len(pts) - 1):
            d0, v0 = pts[i]
            d1, v1 = pts[i + 1]
            if d0 <= today <= d1:
                span = (d1 - d0).days or 1
                frac = (today - d0).days / span
                expected = v0 + (v1 - v0) * frac
                break

    err = None
    if gold_price and expected:
        # Measure against the number the page actually prints. The page
        # shows the expected price rounded to the dollar and then states
        # how far off it is; computing that percentage from the unrounded
        # value made the two disagree by a hundredth or two, which the
        # one-gold-basis check caught the moment live prices started
        # moving again. The reader must be able to redo the arithmetic
        # with the figures in front of them.
        err = (gold_price / round(expected) - 1) * 100

    return {
        "expected_today": round(expected) if expected else None,
        "actual": round(gold_price, 2) if gold_price else None,
        "error_pct": round(err, 2) if err is not None else None,
        "path": path,
        "locked_on": cfg["forecast"]["locked_on"],
        "invalidation": cfg["forecast"]["invalidation"],
        "key_bet": cfg["forecast"]["key_bet"],
    }


def build_alerts(indicators, manual, gold_price, cfg):
    """Only fire when a live value actually crosses a threshold.

    Message text is built lazily so a missing feed never blows up formatting.
    """
    alerts = []
    t = cfg["thresholds"]

    def chk(value, passes, level, text):
        if value is None:
            return
        try:
            if passes(value):
                alerts.append({"level": level, "text": text(value)})
        except Exception:
            return

    b = indicators.get("brent", {}).get("price")
    chk(b, lambda v: v > t["brent_bear"], "bear",
        lambda v: f"Brent ${v:,.0f} is above the ${t['brent_bear']} bear trigger — scenario A strengthening")
    chk(b, lambda v: v < t["brent_bull"], "bull",
        lambda v: f"Brent ${v:,.0f} is below the ${t['brent_bull']} bull trigger — disinflation in train")

    p = indicators.get("core_pce", {}).get("value")
    chk(p, lambda v: v > t["core_pce_bear"], "bear",
        lambda v: f"Core PCE {v:.2f}% is above {t['core_pce_bear']}% — more hikes coming")
    chk(p, lambda v: v < t["core_pce_bull"], "bull",
        lambda v: f"Core PCE {v:.2f}% is below {t['core_pce_bull']}% — pause case live")

    y = indicators.get("dgs30", {}).get("value")
    chk(y, lambda v: v > t["dgs30_fiscal"], "bear",
        lambda v: f"30-year at {v:.2f}% breached {t['dgs30_fiscal']}% — fiscal accident risk live")

    r = indicators.get("real10", {}).get("value")
    chk(r, lambda v: v > t["real10_bear"], "bear",
        lambda v: f"10y real yield {v:.2f}% above {t['real10_bear']}% — maximum opportunity cost on gold")

    d = indicators.get("dxy", {}).get("price")
    chk(d, lambda v: v < t["dxy_bull"], "bull",
        lambda v: f"DXY {v:.1f} below {t['dxy_bull']} — dollar peak likely in, gold bottom near")

    n = indicators.get("ndx", {}).get("drawdown_pct")
    chk(n, lambda v: v < -t["ndx_dd_credit"], "bull",
        lambda v: f"Nasdaq 100 {v:.1f}% from peak — past the {t['ndx_dd_credit']}% credit-contagion line")

    c = manual.get("oracle_cds_bp", {}).get("value")
    chk(c, lambda v: v > t["oracle_cds_trigger"], "bull",
        lambda v: f"Oracle CDS {v:.0f}bp above {t['oracle_cds_trigger']}bp — scenario B trigger HIT")

    # All three levels the owner actually set, read from the same block the
    # emailer reads. Only the invalidation line was wired up here, so at
    # $3,445 the robot would email "your second buy level is hit" while this
    # page said "no thresholds breached" - the two disagreeing about the
    # same price on the same morning.
    a = cfg.get("alerts") or {}
    chk(gold_price,
        lambda v: v <= float(a.get("invalidate", t["gold_invalidation"])),
        "critical",
        lambda v: "Gold $%s is below $%s — THESIS INVALIDATED, stop buying"
                  % (format(v, ",.0f"),
                     format(float(a.get("invalidate",
                                        t["gold_invalidation"])), ",.0f")))
    chk(gold_price,
        lambda v: (float(a.get("invalidate", 0))
                   < v <= float(a.get("buy_second", 3450))),
        "action",
        lambda v: "Gold $%s is at or below your second buy level of $%s — "
                  "this is the drop you were waiting for"
                  % (format(v, ",.0f"),
                     format(float(a.get("buy_second", 3450)), ",.0f")))
    chk(gold_price,
        lambda v: v >= float(a.get("dont_chase", 3750)),
        "warn",
        lambda v: "Gold $%s is above your do-not-chase level of $%s — "
                  "sit on your hands"
                  % (format(v, ",.0f"),
                     format(float(a.get("dont_chase", 3750)), ",.0f")))

    if not alerts:
        alerts.append({"level": "calm",
                       "text": "No thresholds breached. Nothing has changed that matters to the thesis."})
    return alerts


def plain_summary(indicators, posterior, forecast, cfg):
    """Turn the numbers into sentences a normal person can act on."""
    # Spot is the live number at weekends; GC=F is frozen from Friday's close.
    # Running the decision off a stale futures price was simply wrong.
    g = (indicators.get("spot") or {}).get("price") or (indicators.get("gold") or {}).get("price")
    # The change must describe the SAME metal as the price above it.
    # GC=F is a different instrument and it freezes at Friday's close, so by
    # Saturday its "today" figure is describing Thursday. Use spot's own
    # session move, and fall back to the 24-hour token market, which is the
    # only gold that is genuinely trading at a weekend.
    _sess = indicators.get("session") or {}
    _mkt_open = bool(_sess.get("open"))
    _sp = indicators.get("spotsess") or {}
    chg = _sp.get("session_pct")
    chg_window = "on the session"
    if _mkt_open:
        _pc = _sp.get("prev_close")
        chg = round((g / _pc - 1) * 100, 2) if (_pc and g) else None
        chg_window = "today"
    if chg is None:
        chg = (indicators.get("spotchg") or {}).get("change_pct")
        chg_window = "today" if _mkt_open else "over the last 24 hours"
    brent = (indicators.get("brent") or {}).get("price")
    pce = (indicators.get("core_pce") or {}).get("value")
    dxy = (indicators.get("dxy") or {}).get("price")
    orcl = (indicators.get("orcl") or {}).get("drawdown_pct")

    # headline: where gold is today
    if g is None:
        return {"headline": "Price feed is down.", "lines": [], "action": None, "mood": "neutral"}

    # The band at which prose stops naming a number. Shared with the
    # self-test so the two cannot disagree about what "barely moved" means -
    # the check used a hardcoded 0.11% and failed a sentence that was
    # perfectly honest at -0.15%.
    move = "barely moved %s" % chg_window
    if chg is not None:
        if chg > 1.5:
            move = f"jumped {chg:.1f}% {chg_window}"
        elif chg > 0.3:
            move = f"rose {chg:.1f}% {chg_window}"
        elif chg < -1.5:
            move = f"dropped {abs(chg):.1f}% {chg_window}"
        elif chg < -0.3:
            move = f"fell {abs(chg):.1f}% {chg_window}"
        elif abs(chg) < 0.1:
            move = f"was flat {chg_window}"

    if _mkt_open:
        headline = f"Gold is ${g:,.0f} an ounce and {move}."
    else:
        headline = f"Gold finished Friday at ${g:,.0f} an ounce and {move}."

    lines = []

    # vs the plan
    exp = forecast.get("expected_today")
    err = forecast.get("error_pct")
    if exp and err is not None:
        if abs(err) < 2:
            lines.append({"icon": "=", "tone": "neutral",
                          "text": f"That is almost exactly where the plan expected it "
                                  f"(${exp:,.0f}). Nothing surprising yet."})
        elif err > 0:
            lines.append({"icon": "^", "tone": "bull",
                          "text": f"That is {err:.1f}% higher than the plan expected "
                                  f"(${exp:,.0f}). Gold is holding up better than forecast."})
        else:
            lines.append({"icon": "v", "tone": "bear",
                          "text": f"That is {abs(err):.1f}% below the plan (${exp:,.0f}). "
                                  f"Falling faster than forecast."})

    # the main force
    if pce is not None:
        if pce > 3.0:
            lines.append({"icon": "!", "tone": "bear",
                          "text": f"US inflation is still {pce:.1f}% — well above the 2% the Fed wants. "
                                  f"So the Fed keeps raising interest rates, and that is the single "
                                  f"biggest thing pushing gold down."})
        else:
            lines.append({"icon": "+", "tone": "bull",
                          "text": f"US inflation has cooled to {pce:.1f}%. The pressure on the Fed to "
                                  f"keep raising rates is easing — good for gold."})

    # oil
    if brent is not None:
        _lo, _hi = DRIVER_BANDS["brent"]
        if brent > _hi:
            lines.append({"icon": "!", "tone": "bear",
                          "text": f"Oil is ${brent:,.0f}. Expensive oil feeds inflation, which means "
                                  f"higher rates — bad for gold, even though there is a war on."})
        elif brent < _lo:
            lines.append({"icon": "+", "tone": "bull",
                          "text": f"Oil has fallen to ${brent:,.0f}. Cheaper oil cools inflation, "
                                  f"which eventually lets the Fed stop raising rates. Good for gold."})
        else:
            lines.append({"icon": "=", "tone": "neutral",
                          "text": f"Oil is ${brent:,.0f} — middling. Not adding to inflation, "
                                  f"not helping either."})

    # dollar
    if dxy is not None and dxy > 101:
        lines.append({"icon": "!", "tone": "bear",
                      "text": f"The US dollar is strong ({dxy:.0f}). A strong dollar makes gold more "
                              f"expensive everywhere else, which caps any rally."})
    elif dxy is not None and dxy <= 100:
        lines.append({"icon": "+", "tone": "bull",
                      "text": f"The dollar has weakened to {dxy:.0f}. This is usually the signal that "
                              f"gold has bottomed."})

    # AI stress
    if orcl is not None and orcl < -50:
        lines.append({"icon": "!", "tone": "bull",
                      "text": f"AI-linked companies are in real trouble — Oracle is down {abs(orcl):.0f}% "
                              f"from its peak. If their debts start failing, the Fed would be forced to "
                              f"cut rates, which would send gold sharply higher. Watch this."})

    # which future is winning
    lead = max(posterior, key=posterior.get)
    lead_plain = {
        "A": ("Prices stay hot, rates keep climbing", "Gold grinds lower for months"),
        "B": ("The AI bubble bursts", "Gold dips hard first, then jumps a long way"),
        "C": ("Things slowly calm down", "Gold drifts back up through next year"),
        "D": ("A US government debt scare", "Gold spikes regardless of anything else"),
    }[lead]
    lines.append({"icon": ">", "tone": "neutral",
                  "text": f"Most likely path right now ({posterior[lead]:.0f}%): {lead_plain[0]}. "
                          f"If that happens — {lead_plain[1].lower()}."})

    # what to do
    inval = cfg["thresholds"]["gold_invalidation"]
    if g < inval:
        action = {"label": "STOP BUYING",
                  "text": f"Gold has fallen below ${inval:,}. That was the line where the whole plan "
                          f"was wrong. Do not buy more. Reassess from scratch.",
                  "tone": "critical"}
    elif g < 3400:
        action = {"label": "BUY YOUR SECOND THIRD",
                  "text": f"At ${g:,.0f} you are in the zone the plan was waiting for. "
                          f"This is a good level to put the next tranche in.",
                  "tone": "bull"}
    elif g <= 3750:
        action = {"label": "HOLD — NOTHING TO DO",
                  "text": f"${g:,.0f} sits inside the normal range. Nothing in the plan triggers here, so "
                          f"just wait. The next real decision point is the Fed meeting on 9 December.",
                  "tone": "neutral"}
    else:
        action = {"label": "DON'T CHASE IT",
                  "text": f"At ${g:,.0f} gold has run above the buying zone. Do not pile in here. "
                          f"Wait for it to come back — there is always another entry.",
                  "tone": "warn"}

    moods = [l["tone"] for l in lines]
    mood = "bear" if moods.count("bear") > moods.count("bull") else (
        "bull" if moods.count("bull") > moods.count("bear") else "neutral")

    return {"headline": headline, "lines": lines, "action": action, "mood": mood}


PLAIN_LABELS = {
    "gold":     ("Gold price", "What one ounce costs in US dollars."),
    "silver":   ("Silver price", "Moves like gold but twice as wild. An early warning sign."),
    "brent":    ("Oil price", "Expensive oil pushes up inflation, which means higher interest rates — bad for gold."),
    "core_pce": ("US inflation", "The exact number the Fed watches. It wants 2%. Until it gets there, rates keep rising."),
    "fedfunds": ("US interest rate", "What the Fed charges. Gold pays you nothing, so when this is high, gold looks worse."),
    "dgs30":    ("US 30-year borrowing cost", "What it costs the US government to borrow long term. Rising = lenders are worried about US debt."),
    "dgs10":    ("US 10-year borrowing cost", "The world's benchmark interest rate."),
    "dgs2":     ("US 2-year borrowing cost", "Tracks what traders think the Fed will do next."),
    "real10":   ("Safe return after inflation", "What you'd earn risk-free in US bonds after inflation. This is gold's direct competition."),
    "dxy":      ("US dollar strength", "A strong dollar makes gold pricier for everyone outside the US, which holds the price down."),
    "ndx":      ("US tech stocks", "When these crash, investors sell gold to cover their losses elsewhere."),
    "orcl":     ("Oracle — AI debt stress", "A stand-in for how shaky AI company finances are. Deep falls mean lenders are getting nervous."),
    "nvda":     ("Nvidia", "The company at the centre of the AI boom. A barometer for the whole trade."),
    "gld":      ("Gold ETF", "The biggest gold fund. Tracks whether Western investors are buying or selling."),
}

SCENARIOS_PLAIN = {
    "A": {"name": "Prices stay hot", "blurb": "Inflation won't come down, so the Fed keeps raising rates",
          "gold": "Gold grinds down to roughly $3,000–3,400 and stays there for months"},
    "B": {"name": "The AI bubble bursts", "blurb": "AI company debts start failing and drag the economy down",
          "gold": "Gold drops to about $3,200 first — then jumps to $4,500–5,500"},
    "C": {"name": "Things slowly calm down", "blurb": "A couple more rate rises, then the Fed stops",
          "gold": "Gold drifts $3,400–4,000, then recovers to $4,200–4,600 late next year"},
    "D": {"name": "US debt scare", "blurb": "Government borrowing costs spiral and spook the market",
          "gold": "Gold spikes above $5,000 no matter what the Fed does"},
}


def fetch_rss(url, limit=8):
    """Minimal RSS/Atom reader. Returns [{title, link, published}]."""
    import html as _html
    import re as _re

    r = session("plain").get(url, timeout=15)
    r.raise_for_status()
    text = r.text
    blocks = _re.findall(r"<item[\s>](.*?)</item>", text, _re.S) or \
             _re.findall(r"<entry[\s>](.*?)</entry>", text, _re.S)

    out = []
    for b in blocks[:limit]:
        def grab(tag):
            m = _re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", b, _re.S)
            if not m:
                return None
            v = _re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1), flags=_re.S)
            v = _re.sub(r"<[^>]+>", "", v)
            return _html.unescape(v).strip()

        link = grab("link")
        if not link:
            m = _re.search(r'<link[^>]*href="([^"]+)"', b)
            link = m.group(1) if m else None
        title = grab("title")
        if title:
            out.append({"title": title[:180], "link": link,
                        "published": grab("pubDate") or grab("updated") or ""})
    return out


HEADLINE_MAX_AGE_DAYS = 21   # selftest reads this; one limit, not two


def newest_first(items, max_age_days=None, keep_min=0):
    """Order headlines by date and drop the genuinely old ones.

    Google News answers by relevance, not recency, so a story from
    September was sitting under a heading that says "Latest headlines".

    This used to keep the newest four whatever their age, so that the list
    was never empty. That fallback was the bug: on 29 November it re-admitted
    a 29 September story, the self-test correctly refused to publish a stale
    item under a heading that says "Latest", and the whole site stopped
    updating - price, plan and forecast included - over a decorative news
    list. Two of the last sixteen scheduled runs died this way.

    Nothing older than the limit is rendered now, even if that leaves the
    list empty and the section is dropped. `keep_min` is retained only so
    existing callers keep working; it no longer overrides age.
    """
    from email.utils import parsedate_to_datetime
    now = datetime.now(timezone.utc)
    dated = []
    for it in items or []:
        when = None
        try:
            when = parsedate_to_datetime(it.get("published") or "")
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            when = None
        dated.append((when, it))
    dated.sort(key=lambda p: (p[0] is not None, p[0] or now), reverse=True)
    limit = HEADLINE_MAX_AGE_DAYS if max_age_days is None else max_age_days
    # An undated story cannot be shown to be recent, so it is not shown.
    return [it for when, it in dated
            if when is not None and (now - when).days <= limit]


def event_calendar(cfg):
    """Known catalysts with a live countdown."""
    from datetime import date as _date
    today = datetime.now(timezone.utc).date()
    rows = []
    for e in cfg.get("events", []):
        try:
            d = _date.fromisoformat(e["date"])
        except Exception:
            continue
        days = (d - today).days
        row = {**e, "days": days,
               "status": "past" if days < 0 else
                         ("today" if days == 0 else "upcoming")}
        # An event happening today should say when, not just "today". The
        # OPEC+ meeting sat on the page all morning with no clue whether it
        # had already happened.
        if row["status"] == "today" and e.get("utc"):
            try:
                hh, mm = (int(x) for x in str(e["utc"]).split(":"))
                start = datetime.now(timezone.utc).replace(
                    hour=hh, minute=mm, second=0, microsecond=0)
                mins = (start - datetime.now(timezone.utc)).total_seconds() / 60.0
                row["utc"] = "%02d:%02d" % (hh, mm)
                row["local"] = "%02d:%02d" % ((hh + 3) % 24, mm)   # Riyadh, UTC+3
                row["started"] = mins <= 0
                row["in_mins"] = int(mins)
            except (TypeError, ValueError):
                pass
        rows.append(row)
    rows.sort(key=lambda r: r["date"])
    return rows


def _load_spot_daily():
    """The real published daily spot closes already kept on disk."""
    import json as _json
    with open(SPOT_DAILY) as fh:
        return _json.load(fh)


def _series_on_or_before(series, want_date, last_asof):
    """Value of a daily series on a given date, counting back from its end.

    Yahoo hands back closes without dates attached, so the only honest way
    to line one up with a calendar day is to count backwards from the last
    point, whose date we do know.
    """
    from datetime import date as _date, timedelta
    try:
        last = str(last_asof).split(" ")[0]
        last = _date.fromisoformat(last)
        want = _date.fromisoformat(str(want_date))
    except (TypeError, ValueError):
        return None
    if want > last:
        return None
    # Walk back one trading day at a time, skipping weekends.
    steps, cur = 0, last
    while cur > want and steps < len(series):
        cur -= timedelta(days=1)
        if cur.weekday() < 5:
            steps += 1
    idx = len(series) - 1 - steps
    if 0 <= idx < len(series):
        return float(series[idx])
    return None


def _with_posterior(deltas, posterior, baseline):
    """Attach the scenario-weight deltas, which need the engine's output."""
    base = baseline.get("posterior", {}) or {}
    deltas["posterior"] = {
        k: {"base": base.get(k), "now": (posterior or {}).get(k),
            "diff": round((posterior or {}).get(k, 0) - base.get(k, 0), 1)}
        for k in ("A", "B", "C", "D")
    }
    return deltas


def compute_deltas(indicators, posterior, baseline):
    """Change in every tracked value since the day the forecast was locked.

    Percentage-type readings (yields, inflation, drawdowns, scenario weights)
    are compared in absolute points; prices are compared both ways.
    """
    if not baseline:
        return {}

    base = baseline.get("values", {})
    field = {"gold": "price", "silver": "price", "brent": "price", "dxy": "price",
             "ndx": "drawdown_pct", "orcl": "drawdown_pct", "nvda": "drawdown_pct"}
    as_price = {"gold", "silver", "brent", "dxy"}

    out = {}
    for key, b in base.items():
        cur = (indicators.get(key) or {}).get(field.get(key, "value"))
        if cur is None or b is None:
            continue
        # A change is only a change if both ends are the same thing. The oil
        # baseline was captured off the generic Brent symbol, which points at
        # a different contract from the one now displayed; subtracting one
        # from the other invented a $2.94 move that never happened. Where the
        # displayed series carries its own history, re-read the baseline date
        # from that same series.
        if key == "gold":
            # The baseline was captured off GC=F; the page shows spot. Read
            # the baseline date from the real published spot closes instead
            # of subtracting one instrument from another.
            sp = (indicators.get("spot") or {}).get("price")
            if sp is not None:
                cur = sp
                try:
                    closes = _load_spot_daily()
                    if baseline.get("date") in closes:
                        b = closes[baseline["date"]]
                except Exception:                            # noqa: BLE001
                    pass
        if key == "brent":
            src = indicators.get("brent") or {}
            hist = src.get("series") or []
            if src.get("contract") and len(hist) >= 2:
                rebased = _series_on_or_before(hist, baseline.get("date"),
                                               src.get("asof"))
                if rebased is not None:
                    b = rebased
        diff = cur - b
        # Negative zero is a rounding artefact, not a fall. It rendered as
        # "-0.00 since 27 Nov", which reads as a decline that did not happen.
        if abs(diff) < 5e-5:
            diff = 0.0
        _pct = (cur / b - 1) * 100 if (key in as_price and b) else None
        if _pct is not None and abs(_pct) < 5e-3:
            _pct = 0.0
        out[key] = {
            "base": round(b, 4),
            "now": round(cur, 4),
            "diff": round(diff, 4),
            "pct": round(_pct, 2) if _pct is not None else None,
        }

    out["_date"] = baseline.get("date")
    return out


# --------------------------------------------------------------------------
# history — the part that makes this a tracker rather than a gauge
# --------------------------------------------------------------------------
HISTORY_PATH = os.path.join(APP_DIR, "history.jsonl")
HISTORY_EVERY = 900  # 15 minutes


def log_history(payload):
    """Append one compact row per interval. Append-only, survives restarts.

    Called once per build as well as by the live app, so the record keeps
    growing on GitHub's hourly runner where no long-lived process exists.
    Rows closer together than five minutes are skipped, which stops a burst
    of rebuilds turning into a wall of near-identical points.
    """
    try:
        if os.path.exists(HISTORY_PATH):
            with open(HISTORY_PATH) as _fh:
                _lines = [x for x in _fh.read().splitlines() if x.strip()]
            if _lines:
                _prev = json.loads(_lines[-1])
                _pt = datetime.fromisoformat(_prev["ts"])
                if (datetime.now(timezone.utc) - _pt).total_seconds() < 300:
                    return
    except Exception:                                  # noqa: BLE001
        pass
    i = payload["indicators"]

    def g(key, field="value"):
        v = i.get(key) or {}
        return v.get(field)

    row = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gold": g("gold", "price"),
        "brent": g("brent", "price"),
        "dxy": g("dxy", "price"),
        "silver": g("silver", "price"),
        "dgs30": g("dgs30"),
        "dgs10": g("dgs10"),
        "real10": g("real10"),
        "core_pce": g("core_pce"),
        "ndx_dd": g("ndx", "drawdown_pct"),
        "orcl_dd": g("orcl", "drawdown_pct"),
        "post": payload["posterior"],
        "err": payload["forecast"]["error_pct"],
    }

    # The things the owner actually watches: the spot price shops price off,
    # the 24-hour token market, and what a gram costs at the counter. Without
    # these the history file cannot answer "what did I nearly pay last Tuesday".
    sp = i.get("spot") or {}
    row["spot"] = sp.get("price")
    tk = i.get("token") or {}
    row["token"] = tk.get("price")
    loc = payload.get("local") or {}
    for mk in (loc.get("markets") or []):
        tag = "sar" if mk.get("key") == "ksa" else ("inr" if mk.get("key") == "india" else None)
        if not tag:
            continue
        for rr in (mk.get("rows") or []):
            if str(rr.get("karat")).startswith("24"):
                row[tag + "24"] = rr.get("raw")
                row[tag + "24shop"] = rr.get("with_premium")
    row["act"] = ((payload.get("plain") or {}).get("action") or {}).get("label")
    if row["gold"] is None:
        return  # a failed fetch is not a data point
    try:
        with open(HISTORY_PATH, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass


def read_history(limit=600):
    rows = []
    try:
        with open(HISTORY_PATH) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
    except FileNotFoundError:
        return []
    return rows[-limit:]


def history_worker():
    """Record a snapshot on a fixed cadence, independent of anyone viewing."""
    time.sleep(20)
    while True:
        try:
            payload = build_snapshot()
            log_history(payload)
        except Exception as e:
            print(f"[history] skipped: {type(e).__name__}", flush=True)
        time.sleep(HISTORY_EVERY)


# --------------------------------------------------------------------------
# snapshot builder + routes
# --------------------------------------------------------------------------
def spot_change():
    """Change since midnight UTC, from the gold market that never closes.

    GC=F stops at Friday's close, so its "today" figure is two days old by
    Sunday and says nothing about now. Tokenised gold trades right through the
    weekend, so its move since midnight is a live number.
    """
    r = session("plain").get("https://api.kraken.com/0/public/Ticker?pair=PAXGUSD", timeout=(5, 8))
    r.raise_for_status()
    t = list(r.json()["result"].values())[0]
    o, c = float(t["o"]), float(t["c"][0])
    if not (o > 0 and c > 0):
        raise ValueError("bad kraken quote")
    return {"change_pct": round((c / o - 1) * 100, 2),
            "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


SPOT_DAILY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spot_daily.json")


def refresh_spot_daily(days=150):
    """Keep a file of real daily SPOT closes, so the chart has true depth.

    Our own log only holds readings taken since this page existed, and the
    early rows predate the spot feed. Rather than pad the line with a
    different instrument, fetch the actual published close for each past day
    once and remember it. Only missing days are fetched, so the first run
    costs a few seconds and every run after it costs one request.
    """
    try:
        with open(SPOT_DAILY) as fh:
            have = json.load(fh)
    except Exception:                                   # noqa: BLE001
        have = {}
    today = datetime.now(timezone.utc).date()
    want = [(today - timedelta(days=n)).isoformat() for n in range(1, days + 1)]
    todo = [d for d in want if d not in have]

    def one(d):
        url = ("https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@%s"
               "/v1/currencies/xau.json" % d)
        try:
            r = session("plain").get(url, timeout=(5, 8))
            if r.status_code != 200:
                return d, None
            v = (r.json().get("xau") or {}).get("usd")
            if not v:
                return d, None
            px = 1.0 / float(v) if float(v) < 1 else float(v)
            return d, (round(px, 2) if 100 < px < 20000 else None)
        except Exception:                               # noqa: BLE001
            return d, None

    if todo:
        with ThreadPoolExecutor(max_workers=12) as pool:
            for d, px in pool.map(one, todo):
                have[d] = px          # remember misses as null; never refetch
    keep = set(want)
    have = {k: v for k, v in have.items() if k in keep}
    tmp = SPOT_DAILY + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(have, fh, sort_keys=True, separators=(",", ":"))
    os.replace(tmp, SPOT_DAILY)
    good = sum(1 for v in have.values() if v)
    print("spot daily closes: %d days on file, %d fetched this run" % (good, len(todo)))
    return {"days": good, "fetched": len(todo)}


def _kalshi_fed():
    """The next FOMC decision, priced on Kalshi's own order book."""
    r = session("plain").get(
        "https://api.elections.kalshi.com/trade-api/v2/markets"
        "?series_ticker=KXFEDDECISION&status=open&limit=200",
        timeout=(6, 14))
    r.raise_for_status()
    now = datetime.now(timezone.utc)
    events = {}
    for m in (r.json() or {}).get("markets") or []:
        ct = m.get("close_time") or ""
        try:
            when = datetime.fromisoformat(ct.replace("Z", "+00:00"))
        except ValueError:
            continue
        if when <= now:
            continue
        events.setdefault((when, m.get("event_ticker")), []).append(m)
    if not events:
        raise ValueError("Kalshi: no open FOMC market")
    (when, _ev), mkts = sorted(events.items())[0]

    total = hike = 0.0
    for m in mkts:
        bid, ask = m.get("yes_bid_dollars"), m.get("yes_ask_dollars")
        last = m.get("last_price_dollars")
        if bid is not None and ask is not None:
            mid = (float(bid) + float(ask)) / 2.0
        elif last is not None:
            mid = float(last)
        else:
            continue
        total += mid
        if (m.get("ticker") or "").rsplit("-", 1)[-1].startswith("H") and \
                not (m.get("ticker") or "").endswith("H0"):
            hike += mid
    if total <= 0:
        raise ValueError("Kalshi: no priced outcomes")
    # Bid-ask midpoints across five outcomes do not sum to exactly one.
    # Normalise, or the quoted probability inherits the spread.
    return {"pct": round(hike / total * 100, 1),
            "meeting": when.date().isoformat(), "venue": "Kalshi"}


def _polymarket_fed():
    """The same question priced on Polymarket."""
    r = session("plain").get(
        # The API caps a page at a hundred rows whatever limit is asked
        # for, so the ordering decides what is visible. Sorted by volume
        # the FOMC markets are on the first page; sorted by end date they
        # are not on it at all, and the reader silently loses the figure.
        "https://gamma-api.polymarket.com/markets"
        "?closed=false&limit=100&order=volumeNum&ascending=false",
        timeout=(6, 14))
    r.raise_for_status()
    today = datetime.now(timezone.utc).date()
    groups = {}
    for m in r.json() or []:
        q = (m.get("question") or "").lower()
        if "fed" not in q or "interest rate" not in q or "meeting" not in q:
            continue
        end = (m.get("endDate") or "")[:10]
        try:
            day = datetime.fromisoformat(end).date()
        except ValueError:
            continue
        if day < today:
            continue
        try:
            outs = json.loads(m.get("outcomes") or "[]")
            prices = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
        except (ValueError, TypeError):
            continue
        yes = None
        for name, price in zip(outs, prices):
            if str(name).strip().lower() == "yes":
                yes = price
        if yes is None:
            continue
        groups.setdefault(day, []).append((q, yes))
    if not groups:
        raise ValueError("Polymarket: no open FOMC market")
    day = sorted(groups)[0]
    rows = groups[day]
    total = sum(y for _q, y in rows)
    hike = sum(y for q, y in rows if "increase" in q or "hike" in q)
    if total <= 0:
        raise ValueError("Polymarket: no priced outcomes")
    return {"pct": round(hike / total * 100, 1),
            "meeting": day.isoformat(), "venue": "Polymarket"}


def fed_odds():
    """What the market really prices for the next Fed meeting, live.

    This used to read a single free publisher that aggregated three
    venues. Calling one aggregator "three venues" was wishful: when it
    started returning 403 the page lost the figure completely and sat
    for days showing "could not reach 1 source". One dependency dressed
    up as three is still one dependency.

    It now reads the order books directly - Kalshi and Polymarket price
    the same FOMC decision independently - and takes the median, the way
    the gold price is handled. Either venue alone carries the number;
    both have to fail before the page goes quiet.
    """
    venues, errs = [], []
    for fn in (_kalshi_fed, _polymarket_fed):
        try:
            v = fn()
            if 0.0 <= v["pct"] <= 100.0:
                venues.append(v)
        except Exception as exc:                           # noqa: BLE001
            errs.append("%s: %s" % (fn.__name__, exc))
            print("   fed odds %s failed: %s" % (fn.__name__, exc))
    if not venues:
        raise ValueError("Fed odds: every venue failed (%s)" % "; ".join(errs))

    # They must be pricing the same meeting, or a median is meaningless.
    meeting = min(v["meeting"] for v in venues)
    venues = [v for v in venues if v["meeting"] == meeting]

    vals = sorted(v["pct"] for v in venues)
    n = len(vals)
    med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    per = {v["venue"]: v["pct"] for v in venues}
    spread = (max(vals) - min(vals)) if n > 1 else 0.0
    return {"value": round(med, 1), "each": per, "n_ok": n,
            "meeting": meeting, "their_date": meeting, "unit": "%",
            "spread": round(spread, 1),
            "source": ("%s (median of %d)" % (" and ".join(sorted(per)), n)
                       if n > 1 else "%s only" % list(per)[0]),
            "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


# One table of judgement calls, shared by the written summary and the driver
# cards. They used to be two sets of hardcoded cutoffs in two files, which is
# how the page came to describe oil at $91 as "middling" in one paragraph and
# "hurting gold" in the next. Tuple is (helping below, hurting above);
# anything between the two is honestly neutral.
# Above this, the written summary names the figure instead of describing it.
QUIET_MOVE_PCT = 0.3

DRIVER_BANDS = {
    "core_pce": (2.2, 3.0),    # Fed targets 2%; above 3% keeps it hiking
    "brent":    (85.0, 100.0), # cheap oil cools inflation; dear oil feeds it
    "dxy":      (100.0, 101.0),
    "fedfunds": (2.5, 3.5),    # gold pays nothing, so a high policy rate bites
    "real10":   (1.0, 2.0),    # gold's direct competition, inflation-adjusted
}


BRENT_MONTH_CODE = "FGHJKMNQUVXZ"   # Jan..Dec, standard futures month codes


def brent_front(rng="1y"):
    """Brent at the price the newspapers are quoting today.

    ICE Brent for a given month stops trading at the end of the month two
    months earlier, so through November the January contract is the one
    every headline means by "Brent". Yahoo's generic BZ=F symbol rolls to
    the next contract early: on 27 November it returned 90.84, the February
    contract, while Reuters, the WSJ and every wire reported Brent settling
    at 95.44. Quoting the far contract as "Brent crude oil" understates the
    price by the width of the curve - $4.60 that day - and makes the page
    look wrong to anyone who has read the news.

    So the contract is worked out from the calendar rather than taken on
    trust, and the generic symbol is kept alongside it to disclose the roll.
    """
    now = datetime.now(timezone.utc)
    m = now.month + 2
    y = now.year + (m - 1) // 12
    m = (m - 1) % 12 + 1
    sym = "BZ%s%02d.NYM" % (BRENT_MONTH_CODE[m - 1], y % 100)
    generic = None
    try:
        generic = yahoo("BZ=F", rng)
    except Exception:
        generic = None
    try:
        front = yahoo(sym, rng)
    except Exception:
        front = None
    # Never let the dated symbol invent a price: if it is missing or looks
    # nothing like the generic one, fall back rather than publish a guess.
    if not front or front.get("price") is None:
        if generic:
            generic["contract"] = "front month as quoted by the data provider"
        return generic
    if generic and generic.get("price"):
        gap = abs(front["price"] / generic["price"] - 1) * 100
        if gap > 25:
            return generic
        front["next_price"] = generic["price"]
        front["roll_gap_pct"] = round(
            (front["price"] / generic["price"] - 1) * 100, 2)
    front["contract"] = "%s %d" % (
        ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November",
         "December"][m - 1], y)
    front["symbol"] = sym
    return front


def spot_session():
    """The previous *session* close for spot gold, from a dated feed.

    The headline needs an honest answer to "how did gold do?". GC=F futures
    carry their own change figure, but it is a different instrument and it
    freezes on Friday, so by Saturday it describes Thursday. This walks a
    dated spot series back from yesterday until it finds a published close
    that is not today's, which gives a true session-over-session move for the
    same metal the headline quotes.
    """
    base = "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@%s/v1/currencies/xau.json"
    today = datetime.now(timezone.utc).date()
    seen = []
    for back in range(1, 10):
        d = today - timedelta(days=back)
        # This dataset publishes a value every calendar day, and on Saturday
        # and Sunday it simply carries Friday's figure forward with a few
        # cents of noise. Taking the first one found meant that on a Monday
        # the page measured the session against a Sunday "close" that no
        # exchange ever printed, and then labelled it Friday's. Walk past
        # the weekend to the last day the market was actually open.
        if d.weekday() >= 5:
            continue
        try:
            r = session("plain").get(base % d.isoformat(), timeout=(5, 8))
            if r.status_code != 200:
                continue
            j = r.json()
            v = (j.get("xau") or {}).get("usd")
            if not v:
                continue
            px = 1.0 / float(v) if float(v) < 1 else float(v)
            if not (100 < px < 20000):
                continue
            seen.append((j.get("date") or d.isoformat(), round(px, 2)))
            if len(seen) >= 2:
                break
        except Exception:
            continue
    if not seen:
        raise ValueError("spot session: no dated close could be read")
    their_date, close = seen[0]
    out = {"prev_close": close, "their_date": their_date,
           "source": "currency-api dated XAU/USD",
           "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if len(seen) > 1:
        out["prior_close"] = seen[1][1]
        out["prior_date"] = seen[1][0]
        # The move between the two most recent PUBLISHED closes. While the
        # market is shut that is the right answer to "how did gold do?".
        out["last_session_pct"] = round((close / seen[1][1] - 1) * 100, 2)
        out["session_pct"] = out["last_session_pct"]

    # While the market is OPEN this is the wrong answer, and the live
    # correction is applied in build_snapshot - NOT here. Fetching the live
    # price a second time inside this function made the page disagree with
    # itself by a couple of basis points, because the two reads happened a
    # second apart on a moving market. One price per build, read once.
    return out


SQ_QUOTE = {}


def _sq_xau():
    """Swissquote's public bank feed. Real dealable XAU/USD bid/ask."""
    r = session("plain").get(
        "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD",
        timeout=(5, 8))
    r.raise_for_status()
    best = None
    for blk in r.json():
        for sp in blk.get("spreadProfilePrices", []):
            bid, ask = float(sp["bid"]), float(sp["ask"])
            if ask <= bid:
                continue
            if best is None or (ask - bid) < best[1]:
                best = ((bid + ask) / 2.0, ask - bid, bid, ask)
    if best is None:
        raise ValueError("no swissquote quote")
    SQ_QUOTE["bid"], SQ_QUOTE["ask"] = round(best[2], 2), round(best[3], 2)
    return best[0]


def _fxr_xau():
    r = session("plain").get(
        "https://api.fxratesapi.com/latest?base=XAU&currencies=USD", timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["rates"]["USD"])


def _jsd_xau():
    """XAU/USD from the jsDelivr currency dataset - four decimals, CDN-backed."""
    r = session("plain").get(
        "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/xau.json",
        timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["xau"]["usd"])


def _goldapi_xau():
    r = session("plain").get("https://api.gold-api.com/price/XAU", timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["price"])


# "fine" = quotes to the cent. "coarse" = rounds hard (gold-api sat at exactly
# 3650.00 for twenty minutes while a bank feed moved), so it is kept only as a
# fallback and never allowed to pull a precise median off true.
# Grade by HOW FRESH a source is, not only how precise it is.
#
# The jsDelivr currency-api dataset publishes one value a day. All weekend
# that is identical to the live price, so averaging it into the median was
# invisible and every check passed. The moment the market reopened on
# Monday 30 Nov it was still carrying Friday's 3654.51 while the bank feed
# read 3669.99, and the median it produced - 3662.25 - was a price that
# existed nowhere. The page looked frozen while gold moved, which is
# exactly what the owner reported.
#
#   "live"  - quotes continuously; may be used for the displayed price
#   "daily" - one print per day; previous-close reference ONLY
#   "coarse"- live but rounded/jumpy; cross-check and browser anchor only
SPOT_SOURCES = [
    ("Swissquote bank feed", _sq_xau, "live"),
    ("jsDelivr XAU dataset", _jsd_xau, "daily"),
    ("gold-api.com", _goldapi_xau, "coarse"),
]


def _fx_fxratesapi():
    r = session("plain").get("https://api.fxratesapi.com/latest?base=USD&currencies=INR", timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["rates"]["INR"])


def _fx_erapi():
    r = session("plain").get("https://open.er-api.com/v6/latest/USD", timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["rates"]["INR"])


def _fx_frankfurter():
    r = session("plain").get("https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR", timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["rates"]["INR"])


def _fx_jsdelivr():
    r = session("plain").get(
        "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json",
        timeout=(5, 8))
    r.raise_for_status()
    return float(r.json()["usd"]["inr"])


INR_SOURCES = [
    ("open.er-api.com", _fx_erapi),
    ("Frankfurter", _fx_frankfurter),
    ("Currency-API", _fx_jsdelivr),
]


def fx_live():
    """USD/INR as the median of four feeds; USD/SAR is the official peg.

    Yahoo's FX quote can be fourteen hours stale by evening, which quietly
    shifts every rupee figure on the page. Four independent feeds disagree in
    the third decimal, so the middle one is used rather than whichever
    provider answered first.
    """
    quotes = []
    for name, fn in INR_SOURCES:
        try:
            v = float(fn())
            if 10 < v < 500:
                quotes.append({"name": name, "price": round(v, 4)})
        except Exception as exc:                           # noqa: BLE001
            print("   fx source %s failed: %s" % (name, exc))
    if not quotes:
        raise ValueError("every fx source failed")

    vals = sorted(q["price"] for q in quotes)
    n = len(vals)
    mid = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    for q in quotes:
        q["used"] = abs(q["price"] - mid) / mid <= 0.02
    spread = max(vals) - min(vals)

    return {
        "inr": round(mid, 4),
        "sar": 3.75,
        "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": quotes,
        "n_ok": len(quotes),
        "n_tried": len(INR_SOURCES),
        "spread": round(spread, 4),
        "spread_pct": round(spread / mid * 100, 3) if mid else 0.0,
    }


def _lpog(country):
    """livepriceofgold.com publishes a live per-gram table per country."""
    r = session("browser").get(
        "https://www.livepriceofgold.com/%s-gold-price.html" % country, timeout=(5, 8))
    r.raise_for_status()
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", r.text, flags=re.S | re.I)
    t = html_mod.unescape(re.sub(r"<[^>]+>", "|", t))
    t = re.sub(r"[|\s]*\|[|\s]*", "|", t)
    out = {}
    # Their summary table at the top only carries 24K, 22K and 21K. The 18K
    # figure - which this page quotes, because Saudi shops sell 18K - lives
    # further down in the per-gram breakdown under a different label. Reading
    # only the summary left 18K with a single source and no cross-check.
    pats = {
        24: [r"\|24K Gold/gram\|[^|]*\|([0-9][0-9,]*\.?[0-9]*)\|",
             r"\|1 GRAM GOLD 24K\|([0-9][0-9,]*\.?[0-9]*)\|"],
        22: [r"\|22K Gold/gram\|[^|]*\|([0-9][0-9,]*\.?[0-9]*)\|",
             r"\|GRAM 22K\|([0-9][0-9,]*\.?[0-9]*)\|"],
        21: [r"\|21K Gold/gram\|[^|]*\|([0-9][0-9,]*\.?[0-9]*)\|",
             r"\|GRAM 21K\|([0-9][0-9,]*\.?[0-9]*)\|"],
        18: [r"\|18K Gold/gram\|[^|]*\|([0-9][0-9,]*\.?[0-9]*)\|",
             r"\|GRAM 18K\|([0-9][0-9,]*\.?[0-9]*)\|"],
    }
    for k in (24, 22, 21, 18):
        for pat in pats[k]:
            m = re.search(pat, t)
            if not m:
                continue
            try:
                v = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if v > 1:
                out["%dk" % k] = v
                break
    if not out:
        raise ValueError("no table for %s" % country)
    return out


def published_rates():
    """What local gold price sites are quoting right now, per gram.

    The page used to work the local price out from spot and a currency rate.
    That is sound arithmetic, but it is not what somebody sees when they search
    for the price in their own country. This reads the published tables instead,
    from more than one site, and takes the middle value - so the figure on the
    page is the figure in the market, not a derivation of it.
    """
    feeds = [
        ("ksa", "goldpricetoday-saudi.com", _gpt_saudi),
        ("ksa", "livepriceofgold.com", lambda: _lpog("saudi-arabia")),
        ("india", "livepriceofgold.com", lambda: _lpog("india")),
    ]
    got = {}
    for market, name, fn in feeds:
        try:
            table = fn()
            got.setdefault(market, []).append({"source": name, "rows": table})
        except Exception as exc:                           # noqa: BLE001
            print("   published %s/%s failed: %s" % (market, name, exc))

    out = {}
    for market, entries in got.items():
        karats = {}
        for k in ("24k", "22k", "21k", "18k"):
            vals = sorted(e["rows"][k] for e in entries if k in e["rows"])
            if not vals:
                continue
            n = len(vals)
            karats[k] = {
                "value": round(vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0, 2),
                "n": n,
                "spread_pct": round((max(vals) - min(vals)) / vals[0] * 100, 3) if n > 1 else 0.0,
            }
        if karats:
            out[market] = {
                "karats": karats,
                "each": [{"source": e["source"], "rows": e["rows"]} for e in entries],
                "sources": [e["source"] for e in entries],
                "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
    if not out:
        raise ValueError("no published tables readable")
    return out


def _gpt_saudi():
    """Read the Saudi rate table that local price sites publish.

    The page computes its own number from spot. This fetches what a Saudi gold
    site is publishing at the same moment, so the two can be shown side by side
    and the reader can see the gap rather than be told it is small.
    """
    r = session("browser").get("https://goldpricetoday-saudi.com/en/", timeout=(5, 8))
    r.raise_for_status()
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", r.text, flags=re.S | re.I)
    txt = html_mod.unescape(re.sub(r"<[^>]+>", "|", txt))
    txt = re.sub(r"[|\s]*\|[|\s]*", "|", txt)
    out = {}
    for k in (24, 22, 21, 18):
        m = re.search(r"\|%dK\|[^|]*\|([0-9][0-9.,]*)\|" % k, txt)
        if m:
            try:
                v = float(m.group(1).replace(",", ""))
                if 10 < v < 5000:
                    out["%dk" % k] = v
            except ValueError:
                pass
    if not out:
        raise ValueError("could not read published table")
    return out


def intraday_spot(spot_price):
    """Today's actual path, so the page can show movement and not just a price.

    The owner kept saying he could not see the fluctuation other sites
    show, and he was right: this page printed one number and a percentage.
    There was no intraday record to draw from - the history file samples
    every fifteen minutes and stores the coarse feed, not bank spot.

    Kraken publishes five-minute candles for PAXG, which tracks gold
    one-for-one and trades all night. Shifting that series by the gap
    between it and the bank price gives today's real high, low and path
    in the same terms as the headline. Kraken returns the right
    cross-origin header, so the browser can keep extending it live.
    """
    r = session("plain").get(
        "https://api.kraken.com/0/public/OHLC?pair=PAXGUSD&interval=5",
        timeout=(5, 10))
    r.raise_for_status()
    res = (r.json() or {}).get("result") or {}
    key = next((k for k in res if k != "last"), None)
    if not key:
        raise ValueError("no OHLC series returned")
    today = datetime.now(timezone.utc).date()
    rows = []
    for c in res[key]:
        when = datetime.fromtimestamp(int(c[0]), timezone.utc)
        if when.date() != today:
            continue
        rows.append((int(c[0]), float(c[1]), float(c[2]), float(c[3]), float(c[4])))
    if len(rows) < 2:
        raise ValueError("not enough candles for today")

    # Put the token series into bank-spot terms using the one offset this
    # build measured. Without it the panel would quote a price $12 away
    # from the headline directly above it.
    offset = (spot_price - rows[-1][4]) if spot_price else 0.0
    if abs(offset) > (spot_price or 1) * 0.02:
        offset = 0.0

    hi = max(c[2] for c in rows) + offset
    lo = min(c[3] for c in rows) + offset
    op = rows[0][1] + offset
    last = rows[-1][4] + offset

    # one point every fifteen minutes keeps the sparkline small
    pts = [[c[0], round(c[4] + offset, 2)] for c in rows[::3]]
    if pts[-1][0] != rows[-1][0]:
        pts.append([rows[-1][0], round(last, 2)])

    return {
        "open": round(op, 2),
        "high": round(hi, 2),
        "low": round(lo, 2),
        "last": round(last, 2),
        "range_usd": round(hi - lo, 2),
        "range_pct": round((hi - lo) / lo * 100, 2) if lo else 0.0,
        "change_usd": round(last - op, 2),
        "change_pct": round((last / op - 1) * 100, 2) if op else 0.0,
        "points": pts,
        "n": len(rows),
        "source": "Kraken PAXG 5-minute candles, shifted to bank spot",
        "offset": round(offset, 2),
        "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def token_gold():
    """The gold market that never shuts: tokenised gold, median of three venues.

    When the OTC spot market is closed - every weekend - this is the only gold
    price on earth that is genuinely moving. It trades a little under spot, so
    it is never used as the shop price, but it is the honest answer to "what is
    gold doing right now" on a Saturday.
    """
    out = []
    try:
        t = list(session("plain").get(
            "https://api.kraken.com/0/public/Ticker?pair=PAXGUSD",
            timeout=(5, 8)).json()["result"].values())[0]
        out.append(("Kraken PAXG", (float(t["b"][0]) + float(t["a"][0])) / 2))
    except Exception:                                      # noqa: BLE001
        pass
    try:
        t = list(session("plain").get(
            "https://api.kraken.com/0/public/Ticker?pair=XAUTUSD",
            timeout=(5, 8)).json()["result"].values())[0]
        out.append(("Kraken XAUT", (float(t["b"][0]) + float(t["a"][0])) / 2))
    except Exception:                                      # noqa: BLE001
        pass
    try:
        d = session("plain").get(
            "https://www.okx.com/api/v5/market/ticker?instId=PAXG-USDT",
            timeout=(5, 8)).json()["data"][0]
        out.append(("OKX PAXG", float(d["last"])))
    except Exception:                                      # noqa: BLE001
        pass
    out = [(n, p) for n, p in out if 100 < p < 20000]
    if not out:
        raise ValueError("no token venue answered")
    vals = sorted(p for _, p in out)
    n = len(vals)
    mid = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    return {"price": round(mid, 2),
            "venues": [{"name": n_, "price": round(p, 2)} for n_, p in out],
            "n_ok": len(out),
            "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def sona_rates():
    """Sona Gold & Diamonds - a real Eastern Province retailer, scraped live.

    Branches in Dammam, Khobar, Jubail and Hofuf. They publish a dated counter
    rate per karat, which is what you would actually be charged - benchmark
    sites publish the metal value, which is not the same thing. Every figure is
    sanity-checked against live spot before it is allowed on the page.
    """
    # Their CDN throttles bursts and sometimes answers with a "Verifying your
    # connection..." interstitial. That page is HTTP 200, so checking the status
    # code alone is not enough - we must look at what came back.
    hdrs = {"Accept-Language": "en-US,en;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    r = None
    for attempt in (0, 1, 2):
        try:
            r = session("browser").get("https://sonagoldanddiamonds.com/",
                                       headers=hdrs, timeout=(6, 12))
            if r.status_code == 200 and "Verifying your connection" not in r.text \
                    and len(r.text) > 50000:
                break
            r = None
        except Exception:                                  # noqa: BLE001
            r = None
        if attempt < 2:
            time.sleep(2.0)
    if r is None:
        raise ValueError("Sona: site did not return its rate page")
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", r.text, flags=re.S | re.I)
    t = html_mod.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"\s+", " ", t)

    out = {}
    for k in (24, 22, 21, 18):
        m = re.search(r"%dk?\s*Gold\s*([\d,]+(?:\.\d+)?)\s*(?:SAR\s*)?/\s*(?:g|gm)" % k,
                      t, re.I)
        if m:
            try:
                out[str(k)] = float(m.group(1).replace(",", ""))
            except ValueError:
                pass
    if not out:
        raise ValueError("Sona: no karat rows parsed")

    # Their own publication stamp, e.g. "Last updated on 28-11-26"
    stamp = None
    ms = re.search(r"Last updated on\s*([\d]{1,2}-[\d]{1,2}-[\d]{2,4})", t, re.I)
    if ms:
        stamp = ms.group(1)

    sil = None
    msv = re.search(r"925\s*Silver\s*([\d,]+(?:\.\d+)?)\s*(?:SAR\s*)?/\s*(?:g|gm)", t, re.I)
    if msv:
        try:
            sil = float(msv.group(1).replace(",", ""))
        except ValueError:
            sil = None

    # Refuse anything that is not plausibly a retail gold price in SAR/gram.
    try:
        spot = (cached("spot", spot_gold) or {}).get("price")
    except Exception:                                      # noqa: BLE001
        spot = None
    prem = {}
    if spot:
        for k, v in list(out.items()):
            metal = spot / TROY_OZ_G * 3.75 * (int(k) / 24.0)
            ratio = v / metal if metal else 0
            if not (0.85 < ratio < 1.80):
                out.pop(k, None)
                continue
            prem[k] = round((ratio - 1) * 100, 2)
    if not out:
        raise ValueError("Sona: every row failed the sanity check")

    return {"rates": out, "premium_pct": prem, "silver": sil,
            "their_stamp": stamp, "name": "Sona Gold & Diamonds",
            "cities": "Dammam, Khobar, Jubail, Hofuf",
            "url": "https://sonagoldanddiamonds.com/",
            "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def india_retail():
    """The Indian domestic gold rate, read from Indian publishers.

    This is NOT the world price converted. Indian retail carries 6% import
    duty, 3% GST and a local market premium, so a converted figure understates
    it by roughly 15%. Two independent Indian publishers are read and the
    median taken; their disagreement is reported rather than hidden.
    """
    ua = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/122 Safari/537.36")
    each, dates = {}, {}

    def flat(resp):
        # decode explicitly: requests guesses latin-1 here and destroys the rupee sign
        txt = resp.content.decode("utf-8", "replace")
        t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", txt, flags=re.S | re.I)
        return re.sub(r"[|\s]*\|[|\s]*", "|", html_mod.unescape(re.sub(r"<[^>]+>", "|", t)))

    # --- goodreturns: a dated 10-day per-gram series, newest row first
    try:
        t = flat(session("browser").get("https://www.goodreturns.in/gold-rates/",
                                        headers={"User-Agent": ua}, timeout=(6, 12)))
        m = re.search(r"\(1 gram\)\|Date\|24K\|22K\|([A-Za-z]{3} \d{1,2}, \d{4})\|"
                      r"\u20b9([\d,]+)\|\([^)]*\)\|\u20b9([\d,]+)\|", t)
        if m:
            each["goodreturns.in"] = {
                "24": float(m.group(2).replace(",", "")),
                "22": float(m.group(3).replace(",", "")),
            }
            dates["goodreturns.in"] = m.group(1)
    except Exception:                                      # noqa: BLE001
        pass

    # --- bankbazaar: per-8-gram city table (22K, 24K, 18K); median across cities
    try:
        t = flat(session("browser").get("https://www.bankbazaar.com/gold-rate.html",
                                        headers={"User-Agent": ua}, timeout=(6, 14)))
        rows = re.findall(r"\|[A-Z][a-zA-Z ]{3,18}\|\u20b9 ([\d,]+)\|\([^)]*\)\|"
                          r"\u20b9 ([\d,]+)\|\([^)]*\)\|\u20b9 ([\d,]+)\|", t)
        if len(rows) >= 20:
            v22 = sorted(float(a.replace(",", "")) / 8.0 for a, _b, _c in rows)
            v24 = sorted(float(b.replace(",", "")) / 8.0 for _a, b, _c in rows)
            each["bankbazaar.com"] = {"24": v24[len(v24) // 2], "22": v22[len(v22) // 2]}
            md = re.search(r"Today: 18K, 22K & 24K - ([\d]{1,2} [A-Za-z]{3} \d{4})", t)
            dates["bankbazaar.com"] = md.group(1) if md else None
    except Exception:                                      # noqa: BLE001
        pass

    if not each:
        raise ValueError("India: no publisher could be read")

    out, spread = {}, {}
    for k in ("24", "22"):
        vals = sorted(v[k] for v in each.values() if v.get(k))
        if not vals:
            continue
        n = len(vals)
        out[k] = round(vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0, 2)
        spread[k] = round((vals[-1] / vals[0] - 1) * 100, 3) if vals[0] else 0.0

    return {"rates": out, "each": each, "spread_pct": spread,
            "sources": sorted(each.keys()), "their_dates": dates,
            "n_ok": len(each),
            "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def gld_tonnes():
    """Gold held by the SPDR Gold Trust, derived live instead of typed in.

    State Street publishes the fund's net assets daily. Dividing that by the
    gold price gives the tonnage in the vault, so this number now moves with
    the market and with real inflows instead of sitting at whatever was last
    entered by hand.
    """
    ua = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/122 Safari/537.36")
    r = session("browser").get(
        "https://www.ssga.com/us/en/intermediary/etfs/spdr-gold-shares-gld",
        headers={"User-Agent": ua}, timeout=(6, 14))
    r.raise_for_status()
    # the embedded JSON arrives HTML-entity encoded, so unescape before parsing
    t = html_mod.unescape(r.content.decode("utf-8", "replace"))
    m = re.search(r'"aum"\s*:\s*\{[^{}]*?"originalValue"\s*:\s*"([\d.]+)"', t)
    if not m:
        raise ValueError("GLD: assets figure not found")
    aum = float(m.group(1))
    d = re.search(r'"aum"\s*:\s*\{[^{}]*?"asOfDateSimple"\s*:\s*"([^"]+)"', t)

    spot = (cached("spot", spot_gold) or {}).get("price")
    if not spot:
        raise ValueError("GLD: no spot price to convert with")
    oz_per_tonne = 32150.7466
    tonnes = aum / (spot * oz_per_tonne)
    if not (200 < tonnes < 3000):
        raise ValueError("GLD: implausible tonnage %.1f" % tonnes)
    return {"value": round(tonnes, 1), "aum_usd": aum,
            "their_date": d.group(1) if d else None,
            "unit": "tonnes", "source": "State Street (GLD net assets) / live spot",
            "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def market_state():
    """Is the spot gold market trading right now?

    Spot gold is over-the-counter, not an exchange. It runs from Sunday 22:00
    UTC to Friday 22:00 UTC. Outside that there is no live price anywhere in
    the world - every website is showing Friday's last tick or its own frozen
    estimate. Saying "live" at the weekend is simply untrue, so the page stops
    saying it.
    """
    now = datetime.now(timezone.utc)
    wd, hr = now.weekday(), now.hour            # Mon=0 .. Sun=6
    is_open = not (
        (wd == 4 and hr >= 22) or               # Friday after 22:00
        wd == 5 or                              # all Saturday
        (wd == 6 and hr < 22)                   # Sunday before 22:00
    )
    nxt = now.replace(minute=0, second=0, microsecond=0)
    for _ in range(1, 24 * 8):
        nxt = nxt + timedelta(hours=1)
        w, h = nxt.weekday(), nxt.hour
        o = not ((w == 4 and h >= 22) or w == 5 or (w == 6 and h < 22))
        if o != is_open:
            break
    return {
        "open": is_open,
        "next_change": nxt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "next_change_epoch": int(nxt.timestamp()),
        "asof": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def spot_gold():
    """Spot gold (XAU/USD) from three independent feeds, median of whatever answers.

    One feed can round, freeze at a weekend value, or simply go down. Taking the
    median of three means any single bad source is outvoted rather than believed,
    and the page can show you how closely they agree.

    GC=F is a COMEX futures contract and trades ~0.5% above spot because of carry,
    so the per-gram tables use spot, never futures.
    """
    quotes = []
    for name, fn, grade in SPOT_SOURCES:
        try:
            p = float(fn())
            if 200 < p < 20000:
                quotes.append({"name": name, "price": round(p, 2), "grade": grade})
        except Exception as exc:                           # noqa: BLE001
            print("   spot source %s failed: %s" % (name, exc))

    if not quotes:
        raise ValueError("every spot source failed")

    def _median(vals):
        v = sorted(vals)
        n = len(v)
        return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0

    live = [q for q in quotes if q["grade"] == "live"]
    daily = [q for q in quotes if q["grade"] == "daily"]
    basis = "live"
    if live:
        pool = live
    elif daily:
        # Nothing is quoting. Show the last published close and say so,
        # rather than silently averaging a stale number into a live one.
        pool = daily
        basis = "last published close - no live feed answered"
    else:
        pool = quotes
        basis = "coarse feed only"
    mid = _median([q["price"] for q in pool])

    # outvote anything more than 1% away, then re-take the middle
    for q in quotes:
        q["used"] = (q in pool) and abs(q["price"] - mid) / mid <= 0.01
    kept = [q["price"] for q in quotes if q["used"]]
    if kept:
        mid = _median(kept)

    # A single live feed carries the page, so it does not get to be wrong
    # unchallenged. PAXG and XAUT trade against gold around the clock on
    # venues with nothing to do with Swissquote; if the bank feed disagrees
    # with that market by more than 2%, the last published close is safer.
    sanity = None
    try:
        # token_gold() returns a dict with a "venues" list - not tuples.
        # Unpacking it as tuples raised, the except swallowed it, and the
        # safety net silently did nothing. Read the shape, do not guess it.
        _tg = token_gold() or {}
        toks = [float(v["price"]) for v in (_tg.get("venues") or [])
                if v.get("price") and 200 < float(v["price"]) < 20000]
        if toks:
            sanity = _median(toks)
    except Exception as _exc:                              # noqa: BLE001
        print("   spot sanity check unavailable: %s" % _exc)
        sanity = None
    if sanity and mid and abs(mid / sanity - 1) > 0.02 and daily:
        gap = abs(mid / sanity - 1) * 100
        for q in quotes:
            q["used"] = q in daily
        kept = [q["price"] for q in daily]
        mid = _median(kept)
        basis = ("live feed disagreed with the 24h token market by %.1f%% "
                 "- showing the last published close instead" % gap)

    used = kept
    spread = (max(used) - min(used)) if len(used) > 1 else 0.0

    return {
        "price": round(mid, 2),
        "asof": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bid": SQ_QUOTE.get("bid"),
        "ask": SQ_QUOTE.get("ask"),
        "sources": quotes,
        "n_ok": len(used),
        "n_tried": len(SPOT_SOURCES),
        "spread_usd": round(spread, 2),
        "spread_pct": round(spread / mid * 100, 3) if mid else 0.0,
        "basis": basis,
        "token_check": round(sanity, 2) if sanity else None,
    }


TROY_OZ_G = 31.1034768


def local_prices(indicators, cfg):
    """Convert the world gold price into what it actually costs locally.

    The world quotes gold in US dollars per troy ounce. Nobody in Dammam or
    Delhi buys that way - Saudi dealers price per gram, Indian ones per ten
    grams, both by karat. This does the arithmetic so the page shows a number
    you could walk into a shop and compare against.
    """
    futures = (indicators.get("gold") or {}).get("price")
    spot = (indicators.get("spot") or {}).get("price")
    gold = spot or futures          # shops price off spot, not the futures contract
    if not gold:
        return {}

    conf = cfg.get("local") or {}
    live = indicators.get("fxlive") or {}

    # Saudi gold shops price off the official 3.75 peg, not the interbank rate
    # that drifts to 3.7512. Using the market rate put every riyal figure
    # 0.03% high against every price site in the country.
    peg = (conf.get("ksa") or {}).get("peg", 3.75)
    fx = {
        "usdsar": peg,
        "usdinr": live.get("inr") or (indicators.get("usdinr") or {}).get("price"),
        "usdsar_market": (indicators.get("usdsar") or {}).get("price"),
        "inr_asof": live.get("asof", ""),
    }
    out = {
        "fx": fx,
        "world_usd_oz": round(gold, 2),
        "basis": "spot" if spot else "futures",
        "futures_usd_oz": round(futures, 2) if futures else None,
        "markets": [],
    }

    pub_all = indicators.get("published") or {}

    def rows(market_key, karats, premium_pct, rate, grams):
        """Prefer the rate local price sites are publishing; compute only as backup."""
        pub = ((pub_all.get(market_key) or {}).get("karats") or {})
        res = []
        for k in karats:
            purity = k / 24.0
            computed = gold / TROY_OZ_G * grams * purity * rate
            p = pub.get("%dk" % k)
            # one lone site is not a market. Published wins only when at least two
            # of them agree closely; otherwise the arithmetic off live spot is better.
            if p and p.get("value") and p.get("n", 1) >= 2 and p.get("spread_pct", 99) < 0.1:
                base = float(p["value"]) * grams          # published figures are per gram
                src = "published"
                n_src = p.get("n", 1)
            else:
                base = computed
                src = "computed"
                n_src = 0
            if p and p.get("value"):
                res_pub = float(p["value"]) * grams
            else:
                res_pub = None
            res.append({
                "karat": "%dk" % k,
                "purity_pct": round(purity * 100, 1),
                "purity": purity,
                "raw": round(base, 2),
                "computed": round(computed, 2),
                "gap_pct": round((base / computed - 1) * 100, 3) if computed else 0.0,
                "basis": src,
                "n_sources": n_src,
                "published": round(res_pub, 2) if res_pub else None,
                "with_premium": round(base * (1 + premium_pct / 100.0), 2),
            })
        return res

    ksa = conf.get("ksa")
    if ksa and fx["usdsar"]:
        out["markets"].append({
            "key": "ksa",
            "label": ksa.get("label", "Saudi Arabia"),
            "currency": ksa.get("currency", "SAR"),
            "unit": ksa.get("unit", "per gram"),
            "fx_rate": round(fx["usdsar"], 10),
            "fx_label": "1 USD = %.2f SAR (the official peg, which is what Saudi gold shops price off)" % fx["usdsar"],
            "grams": 1,
            "premium_pct": ksa.get("dealer_premium_pct", 0),
            "premium_label": "typical dealer premium",
            "premium_assumed": True,
            "premium_entered": ksa.get("dealer_premium_entered"),
            "rows": rows("ksa", ksa.get("karats", [24]), ksa.get("dealer_premium_pct", 0),
                         fx["usdsar"], 1),
            "note": ksa.get("note", ""),
        })
        # A real counter rate beats an assumed premium. When the retailer feed is
        # healthy, every "what you would pay" figure on the page becomes measured
        # rather than estimated, so no two sections can disagree.
        try:
            shop = (cached("retail", sona_rates) or {})
            srates = shop.get("rates") or {}
        except Exception:                                  # noqa: BLE001
            srates = {}
        if srates:
            mk = out["markets"][-1]
            hit = 0
            for r in mk["rows"]:
                kk = r["karat"].rstrip("k")
                if kk in srates:
                    r["with_premium"] = round(float(srates[kk]), 2)
                    r["prem_measured"] = round((srates[kk] / r["raw"] - 1) * 100, 2) \
                        if r.get("raw") else None
                    hit += 1
            if hit:
                mk["premium_measured"] = True
                mk["premium_assumed"] = False
                mk["premium_source"] = shop.get("name", "local retailer")
                mk["premium_stamp"] = shop.get("their_stamp")
                mk["premium_label"] = "%s counter rate" % shop.get("name", "shop")
                prems = [r["prem_measured"] for r in mk["rows"]
                         if r.get("prem_measured") is not None]
                mk["premium_pct"] = round(sum(prems) / len(prems), 2) if prems else \
                    mk["premium_pct"]

    ind = conf.get("india")
    if ind and fx["usdinr"]:
        out["markets"].append({
            "key": "india",
            "label": ind.get("label", "India"),
            "currency": ind.get("currency", "INR"),
            "unit": ind.get("unit", "per 8 g (1 pavan)"),
            "grams": int(ind.get("grams", 8)),
            "fx_rate": round(fx["usdinr"], 10),
            "fx_label": "1 USD = %.2f INR" % fx["usdinr"],
            "premium_pct": ind.get("import_duty_gst_pct", 0),
            "premium_label": "import duty + GST",
            "premium_assumed": True,
            "premium_entered": ind.get("import_duty_entered"),
            "rows": rows("india", ind.get("karats", [24]), ind.get("import_duty_gst_pct", 0),
                         fx["usdinr"], int(ind.get("grams", 8))),
            "note": ind.get("note", ""),
        })
        # Same rule as Saudi: a published Indian rate beats an assumed duty.
        try:
            inr_shop = (cached("inretail", india_retail) or {})
            irates = inr_shop.get("rates") or {}
        except Exception:                                  # noqa: BLE001
            inr_shop, irates = {}, {}
        if irates:
            mk = out["markets"][-1]
            gms = int(ind.get("grams", 1))
            hit = 0
            for r in mk["rows"]:
                kk = r["karat"].rstrip("k")
                if kk in irates and r.get("raw"):
                    r["with_premium"] = round(float(irates[kk]) * gms, 2)
                    r["prem_measured"] = round((r["with_premium"] / r["raw"] - 1) * 100, 2)
                    hit += 1
            if hit:
                mk["premium_measured"] = True
                mk["premium_assumed"] = False
                mk["premium_source"] = ", ".join(inr_shop.get("sources") or [])
                mk["premium_label"] = "Indian market rate (%s)" % (
                    ", ".join(inr_shop.get("sources") or []) or "published")
                mk["premium_spread_pct"] = inr_shop.get("spread_pct") or {}
                prems = [r["prem_measured"] for r in mk["rows"]
                         if r.get("prem_measured") is not None]
                if prems:
                    mk["premium_pct"] = round(sum(prems) / len(prems), 2)

    # What the next planned buy level looks like in local money.
    plan = cfg.get("plan") or {}
    nxt = next((t for t in plan.get("tranches", [])
                if t.get("status") != "done" and t.get("trigger_high")), None)
    if nxt:
        trig = float(nxt["trigger_high"])
        out["next_buy"] = {
            "usd_oz": trig,
            "ksa_gram_24k": round(trig / TROY_OZ_G * (fx["usdsar"] or 3.75), 2),
            "india_10g_24k": round(trig / TROY_OZ_G * 10 * fx["usdinr"], 2) if fx["usdinr"] else None,
        }
    return out


def build_snapshot():
    cfg = load_config()

    indicators = {}

    # Yahoo tolerates parallel requests fine.
    market_jobs = {
        "gold":   lambda: cached("gold",   lambda: yahoo("GC=F")),
        "silver": lambda: cached("silver", lambda: yahoo("SI=F", "1y")),
        "brent":  lambda: cached("brent",  lambda: brent_front("1y")),
        "dxy":    lambda: cached("dxy",    lambda: yahoo("DX-Y.NYB", "1y")),
        "ndx":    lambda: cached("ndx",    lambda: yahoo("%5ENDX", "1y")),
        "gld":    lambda: cached("gld",    lambda: yahoo("GLD", "1y")),
        "nvda":   lambda: cached("nvda",   lambda: yahoo("NVDA", "1y")),
        "orcl":   lambda: cached("orcl",   lambda: yahoo("ORCL", "1y")),
        "usdsar": lambda: cached("usdsar", lambda: yahoo("SAR=X", "1mo")),
        "usdinr": lambda: cached("usdinr", lambda: yahoo("INR=X", "1mo")),
        "spot":   lambda: cached("spot",   spot_gold),
        "fxlive": lambda: cached("fxlive", fx_live),
        "spotchg": lambda: cached("spotchg", spot_change),
        "spotsess": lambda: cached("spotsess", spot_session),
        "fedodds": lambda: cached("fedodds", fed_odds),
        "session": lambda: market_state(),
        "token":   lambda: cached("token", token_gold),
        "retail":  lambda: cached("retail", sona_rates),
        "inretail": lambda: cached("inretail", india_retail),
        "gldt":    lambda: cached("gldt", gld_tonnes),
        "published": lambda: cached("published", published_rates),
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {k: pool.submit(v) for k, v in market_jobs.items()}
        for k, fut in futures.items():
            try:
                indicators[k] = fut.result(timeout=30) or {}
            except Exception:
                indicators[k] = {}

    # "How did gold do?" has two different correct answers.
    #
    # The dated XAU dataset prints once a day, so the move between its two
    # most recent closes is the right answer while the market is shut. On
    # Monday 30 Nov, with the market open, it was still comparing Friday
    # with Thursday and reporting 0.00% - the page read flat while gold was
    # up eleven dollars, which is what the owner saw and reported. When the
    # market is open, measure the live price against the last close, using
    # the same single spot figure the rest of the page quotes.
    _ss = indicators.get("spotsess") or {}
    _sp = (indicators.get("spot") or {}).get("price")
    if _ss.get("session_pct") is not None:
        _ss.setdefault("last_session_pct", _ss["session_pct"])
    if (indicators.get("session") or {}).get("open") and _sp and _ss.get("prev_close"):
        _ss["session_pct"] = round((_sp / _ss["prev_close"] - 1) * 100, 2)
        _ss["live_vs_close"] = True
        _ss["basis"] = ("live price against the %s close"
                        % _ss.get("their_date", "previous"))
        indicators["spotsess"] = _ss

    # Today's path, in the same terms as the headline. It needs the spot
    # price, so it runs after the pool rather than inside it - and it is
    # never allowed to stop a build: a page without the movement panel is
    # worth publishing, a page that fails to publish is not.
    try:
        indicators["intraday"] = intraday_spot(_sp) if _sp else {}
    except Exception as _exc:                              # noqa: BLE001
        print("   intraday series unavailable: %s" % _exc)
        indicators["intraday"] = {}

    # FRED throttles bursts — run these one at a time, cached for an hour.
    macro_jobs = [
        ("dgs30",    "dgs30",  lambda: fred("DGS30")),
        ("dgs10",    "dgs10",  lambda: fred("DGS10")),
        ("dgs2",     "dgs2",   lambda: fred("DGS2")),
        ("real10",   "real10", lambda: fred("DFII10")),
        ("fedfunds", "ff",     lambda: fred("DFF")),
        ("bill1m",   "b1m",    lambda: fred("DGS1MO")),
        ("core_pce", "pce",    lambda: fred_yoy("PCEPILFE")),
    ]
    for name, key, fn in macro_jobs:
        indicators[name] = cached(key, fn, ttl=TTL_MACRO) or {}

    # Deltas first: the Brent re-basing needs that contract's own history,
    # and the trim below throws it away. Computing them after the trim meant
    # the re-base silently never ran and the stale cross-contract figure
    # stayed on the page.
    deltas = compute_deltas(indicators, None, cfg.get("baseline", {}))

    # trim heavy series out of everything but gold
    for k, v in indicators.items():
        if isinstance(v, dict):
            v.pop("rows", None)
            if k != "gold":
                v.pop("series", None)

    manual = cfg["manual"]
    # Spot, not the futures contract. Everything the reader sees - the
    # headline, the action box, the shop prices - is priced off spot, but
    # the forecast tracker and the email alerts were still reading GC=F,
    # about fifteen dollars adrift. That made the published error_pct
    # (1.76%) disagree with the one printed on the page (1.36%), and it
    # meant an alert set at $3,450 would fire off a number the user is not
    # buying at. One instrument, everywhere.
    gold_price = ((indicators.get("spot") or {}).get("price")
                  or (indicators.get("gold") or {}).get("price"))
    posterior, signals = run_engine(indicators, manual)
    _save_disk_cache()

    return {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "indicators": indicators,
        "manual": manual,
        "scenarios": SCENARIOS,
        "priors": {k: round(v * 100, 1) for k, v in PRIORS.items()},
        "posterior": posterior,
        "signals": signals,
        "forecast": track_forecast(gold_price, cfg),
        "alerts": build_alerts(indicators, manual, gold_price, cfg),
        "thresholds": cfg["thresholds"],
        "baseline": cfg.get("baseline", {}),
        "deltas": _with_posterior(deltas, posterior,
                                  cfg.get("baseline", {})),
        "local": local_prices(indicators, cfg),
        "plain": plain_summary(indicators, posterior,
                               track_forecast(gold_price, cfg), cfg),
        "plain_labels": PLAIN_LABELS,
        # Plain-English names, carrying the colour and the end-2027 target
        # from the technical definitions so one scenario has one identity
        # wherever it is rendered.
        "scenarios_plain": {
            k: dict(v, colour=SCENARIOS.get(k, {}).get("colour", "#777"),
                    end2027=SCENARIOS.get(k, {}).get("end2027"))
            for k, v in SCENARIOS_PLAIN.items()},
    }


@app.route("/api/snapshot")
def snapshot():
    return jsonify(build_snapshot())


@app.route("/api/news")
def news():
    cfg = load_config()
    fed = cached("rss_fed",
                 lambda: fetch_rss("https://www.federalreserve.gov/feeds/press_monetary.xml", 6),
                 ttl=600) or []
    wires = cached("rss_news",
                   lambda: fetch_rss("https://news.google.com/rss/search?"
                                     "q=gold+price+OR+%22federal+reserve%22+OR+brent+crude"
                                     "&hl=en-US&gl=US&ceid=US:en", 10),
                   ttl=600) or []
    return jsonify({"fed": newest_first(fed, max_age_days=120),
                    "wires": newest_first(wires),
                    "events": event_calendar(cfg)})


@app.route("/api/history")
def history():
    rows = read_history()
    return jsonify({
        "rows": rows,
        "count": len(rows),
        "since": rows[0]["ts"] if rows else None,
        "interval_s": HISTORY_EVERY,
    })


@app.route("/api/manual", methods=["POST"])
def update_manual():
    """Patch a hand-maintained value (CDS spread, tonnage, etc)."""
    body = request.get_json(force=True)
    key, val = body.get("key"), body.get("value")
    cfg = load_config()
    if key not in cfg["manual"]:
        return jsonify({"ok": False, "error": "unknown key"}), 400
    cfg["manual"][key]["value"] = float(val)
    cfg["manual"][key]["asof"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)
    return jsonify({"ok": True, "manual": cfg["manual"]})


@app.route("/")
def index():
    """Serve the page with a proof-of-origin stamp.

    The workspace file viewer can also render static/index.html, but it does so
    in a network-less sandbox where fetch() always fails. Sniffing location /
    origin is unreliable across browsers, so instead the live server injects a
    marker. No marker == the page was opened as a file, and it says so plainly
    instead of claiming the server is down.
    """
    path = os.path.join(app.static_folder, "index.html")
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    stamp = (
        "<script>window.__SERVED_BY_APP__=true;"
        f"window.__SERVED_AT__={json.dumps(datetime.now(timezone.utc).strftime('%H:%M:%S UTC'))};"
        "</script>"
    )
    html = html.replace("<script>", stamp + "<script>", 1)
    return Response(html, mimetype="text/html",
                    headers={"Cache-Control": "no-store"})


def warm_cache():
    """Pre-fetch the slow FRED series in the background.

    Runs off-thread so the server binds its port immediately — FRED can take
    tens of seconds when it is throttling, and a blocked bind kills the preview.
    """
    time.sleep(1)
    for sid, key in [("DGS30", "dgs30"), ("DGS10", "dgs10"), ("DGS2", "dgs2"),
                     ("DFII10", "real10"), ("DFF", "ff")]:
        cached(key, lambda s=sid: fred(s), ttl=TTL_MACRO)
        time.sleep(0.6)  # be polite, avoid the throttle
    cached("pce", lambda: fred_yoy("PCEPILFE"), ttl=TTL_MACRO)
    ok = sum(1 for k in ("dgs30", "dgs10", "dgs2", "real10", "ff", "pce") if _cache.get(k))
    _save_disk_cache()
    print(f"[warm] {ok}/6 macro series cached", flush=True)


if __name__ == "__main__":
    _load_disk_cache()
    threading.Thread(target=warm_cache, daemon=True).start()
    threading.Thread(target=history_worker, daemon=True).start()
    port = int(os.environ.get("PORT", "3000"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
