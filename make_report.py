#!/usr/bin/env python3
"""Build a completely self-contained gold report.

Why this exists
---------------
The live Flask app works, but it can only be viewed through a preview panel.
When that panel is unavailable, the user is left with nothing. This script
pulls the same live data and bakes it into ONE static HTML file with no
JavaScript fetching, no external CSS, no fonts and no images - so it renders
correctly in the workspace file viewer, which has no network access.

Trade-off: it is a photograph, not a video. Re-run it to get a fresh one.

    cd ~/gold-watch && python3 make_report.py
"""

import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone

BASE = os.environ.get("GOLD_BASE", "http://127.0.0.1:8000")
OUT = os.environ.get("GOLD_OUT", "/home/user/gold-now.html")

C = {
    "bull": "#2f9e44", "bear": "#d6336c", "warn": "#e8900c",
    "neutral": "#666", "critical": "#d6336c",
}


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read().decode())


def e(x):
    return html.escape(str(x))


def money(v, dp=0):
    try:
        return "$" + format(float(v), ",." + str(dp) + "f")
    except (TypeError, ValueError):
        return "-"


def load_cfg():
    """Read config.json once, tolerate it being missing."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:                                      # noqa: BLE001
        return {}


def _per_gram(usd_oz, fx=3.75):
    """Dollars an ounce into riyals a gram of 24k - what a counter quotes."""
    try:
        return float(usd_oz) / 31.1034768 * fx
    except (TypeError, ValueError):
        return None


def per_g_pre(usd_oz, fx):
    """Dollars an ounce to riyals a gram, for copy written before the
    local lambda is in scope."""
    return format(usd_oz / 31.1034768 * fx, ",.2f")


def entry_summary(price, fx=3.75):
    """Answer the only question a first-time buyer is actually asking.

    Everything here is computed from today's price and the config levels,
    so it cannot drift out of date the way a typed-in sentence would.
    """
    cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except Exception:
        return ""
    al = cfg.get("alerts") or {}
    buy = al.get("buy_second")
    chase = al.get("dont_chase")
    stop = al.get("invalidate")
    if not (price and buy and chase and stop):
        return ""

    # Which slice is actually next. This card used to say "the first buy
    # level" whatever the state of the plan, so once a purchase was
    # recorded it would still be giving instructions to someone starting
    # from zero. Note the explicit "is not None" tests: the final tranche
    # carries a trigger of 0 meaning "no price trigger, timing based", and
    # a plain truthiness test cannot tell that apart from a missing value.
    tranches = ((cfg.get("plan") or {}).get("tranches") or [])
    done = [t for t in tranches if t.get("status") == "done"]
    pending = [t for t in tranches if t.get("status") != "done"]
    priced = [t for t in pending
              if t.get("trigger_high") is not None
              and float(t.get("trigger_high") or 0) > 0]
    if tranches and not priced:
        # Everything with a price trigger is bought; what is left is a date.
        nxt = pending[0] if pending else None
        return (
            '<div style="border:1px solid #e3e3e3;border-left:4px solid '
            '#2f9e44;border-radius:8px;padding:13px 16px;margin:0 0 14px;'
            'background:#fff">'
            '<div style="font-size:11px;letter-spacing:1.6px;color:#666;'
            'font-weight:700;margin-bottom:6px">WHEN TO BUY</div>'
            '<div style="font-size:17px;font-weight:700;color:#2f9e44;'
            'margin-bottom:7px">Nothing to buy on price right now.</div>'
            '<div style="font-size:13.5px;color:#444;line-height:1.6">'
            'You have recorded %d of %d buys. The one that is left is not '
            'triggered by a price: %s<br>Gold is <b>$%s</b> (%s SAR a gram '
            'for 24k metal).</div></div>'
            % (len(done), len(tranches),
               e((nxt or {}).get("note", "timing based.")),
               format(price, ",.0f"), format(per_g_pre(price, fx))))
    which = "The first buy level is" if not done else "Your next buy level is"
    gap = price - buy
    gap_pct = gap / price * 100.0
    per_g = lambda u: u / 31.1034768 * fx
    if price <= stop:
        verdict, colour = "Do not buy. The plan is broken below $%s." % format(stop, ",.0f"), "#d6336c"
    elif price <= buy:
        verdict, colour = "This is the buy level. The plan says buy here.", "#2f9e44"
    elif price >= chase:
        verdict, colour = "Too high to start. Wait for it to come back.", "#e8a33d"
    else:
        verdict, colour = ("Not yet. Wait for $%s or below." % format(buy, ",.0f")), "#1a1a1a"
    return (
        '<div style="border:1px solid #e3e3e3;border-left:4px solid %s;border-radius:8px;'
        'padding:13px 16px;margin:0 0 14px;background:#fff">'
        '<div style="font-size:11px;letter-spacing:1.6px;color:#666;font-weight:700;'
        'margin-bottom:6px">WHEN TO BUY</div>'
        '<div style="font-size:17px;font-weight:700;color:%s;margin-bottom:7px">%s</div>'
        '<div style="font-size:13.5px;color:#444;line-height:1.6">'
        'Gold is <b>$%s</b> (%s SAR a gram for 24k metal). %s '
        '<b>$%s</b> &mdash; %s SAR a gram &mdash; which is <b>%s%%</b> below today, '
        'a fall of $%s an ounce.<br>'
        'If it never falls that far and instead runs above <b>$%s</b>, do not chase it. '
        'If it falls below <b>$%s</b>, stop buying altogether.'
        '</div></div>'
        % (colour, colour, e(verdict),
           format(price, ",.0f"), format(per_g(price), ",.2f"), which,
           format(buy, ",.0f"), format(per_g(buy), ",.2f"),
           format(gap_pct, ".1f"), format(gap, ",.0f"),
           format(chase, ",.0f"), format(stop, ",.0f")))


def _wires_block(rows):
    """Render the headlines section, or nothing at all if there are none.

    The news list is decorative. It must never be the reason the page looks
    half-built, and it must never be the reason the page fails to publish.
    """
    if not (rows or "").strip():
        return ""
    return ('<h2 id="s-latest-headlines" style="font-size:19px;margin:0 0 10px">'
            'Latest headlines</h2>'
            '<ul style="padding-left:20px;font-size:13.5px;margin-bottom:30px">'
            '%s</ul>' % rows)


def pct_ints(posterior):
    """Whole-number percentages that add up to 100.

    Rounding each weight on its own put 48 + 34 + 14 + 5 on the first
    screen, which adds to 101. Four probabilities for one future have to
    sum to one; a reader who adds them up and gets 101 is right to stop
    trusting the rest of the page. Largest-remainder: round everything
    down, then hand the leftover points to whoever was closest to the
    next whole number.
    """
    if not posterior:
        return {}
    floors = {k: int(v) for k, v in posterior.items()}
    short = 100 - sum(floors.values())
    if short > 0:
        order = sorted(posterior, key=lambda k: (-(posterior[k] - floors[k]), k))
        for k in order[:short]:
            floors[k] += 1
    elif short < 0:
        order = sorted(posterior, key=lambda k: (posterior[k] - floors[k], k))
        for k in order[:-short]:
            floors[k] -= 1
    return floors


def movement_block(snap):
    """Today's high, low and path - the fluctuation other sites show.

    The owner compared this page with livepriceofgold and said, plainly,
    that the movement their table shows was missing here. It was. This
    page printed one price and a percentage; it never showed that gold
    had travelled fifty-eight dollars between its low and its high
    today, which is the thing a buyer actually feels.

    The series is Kraken's five-minute PAXG candles shifted into bank
    spot terms, so the numbers here and the headline above agree. The
    browser extends it live.
    """
    ind = (snap.get("indicators") or {})
    d = ind.get("intraday") or {}
    if not d or not d.get("points"):
        return ""
    lo, hi = d.get("low"), d.get("high")
    last, op = d.get("last"), d.get("open")
    if not (lo and hi and last and hi > lo):
        return ""

    fx = 3.75
    for m in ((snap.get("local") or {}).get("markets") or []):
        if m.get("key") == "ksa":
            fx = m.get("fx_rate") or 3.75
    per_g = (d.get("change_usd") or 0.0) / 31.1034768 * fx

    W, H = 660, 64
    pts = d["points"]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    span = (x1 - x0) or 1
    rng = (hi - lo) or 1

    def px(t):
        return 2 + (t - x0) / span * (W - 4)

    def py(v):
        return 4 + (hi - v) / rng * (H - 8)

    line = " ".join("%.1f,%.1f" % (px(t), py(v)) for t, v in pts)
    up = (d.get("change_usd") or 0) >= 0
    col = "#2f9e44" if up else "#d6336c"
    area = ("%s %.1f,%.1f %.1f,%.1f"
            % (line, px(xs[-1]), H, px(xs[0]), H))

    pos = max(0.0, min(1.0, (last - lo) / rng)) * 100.0

    return (
        '<div id="s-todays-movement" style="border:1px solid #e3e3e3;'
        'border-radius:9px;padding:15px 17px;margin:0 0 26px;background:#fff">'
        '<div style="display:flex;justify-content:space-between;'
        'align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:9px">'
        '<div style="font-size:10.5px;letter-spacing:1.6px;color:#8a8a8a;'
        'font-weight:700">TODAY&rsquo;S MOVEMENT</div>'
        '<div style="font-size:12px;color:#777">gold has travelled '
        '<b style="color:#333">$%s</b> between its low and its high today '
        '(%s%%)</div></div>'
        '<svg viewBox="0 0 %d %d" width="100%%" height="%d" '
        'preserveAspectRatio="none" style="display:block">'
        '<polygon points="%s" fill="%s" opacity="0.10"></polygon>'
        '<polyline points="%s" fill="none" stroke="%s" stroke-width="1.8" '
        'stroke-linejoin="round"></polyline></svg>'
        '<div style="position:relative;height:7px;border-radius:4px;'
        'background:linear-gradient(90deg,#f0f0f0,#e6e6e6);margin:9px 0 5px">'
        '<div id="mvMark" style="position:absolute;top:-4px;left:%.1f%%;'
        'width:3px;height:15px;border-radius:2px;background:#c9a227;'
        'transform:translateX(-1.5px)"></div></div>'
        '<div style="display:flex;justify-content:space-between;'
        'font-size:12px;color:#666">'
        '<span>low <b id="mvLow" style="color:#333">$%s</b></span>'
        '<span style="color:%s;font-weight:700">'
        '<span id="mvChg">%s$%s</span> since midnight '
        '(<span id="mvChgP">%s%s%%</span>) &middot; '
        '<span id="mvChgG">%s%s</span> SAR a gram</span>'
        '<span>high <b id="mvHigh" style="color:#333">$%s</b></span>'
        '</div></div>'
        % (format(d.get("range_usd") or 0, ",.2f"),
           format(d.get("range_pct") or 0, ".2f"),
           W, H, H, area, col, line, col, pos,
           format(lo, ",.2f"), col,
           "+" if up else "&minus;",
           format(abs(d.get("change_usd") or 0), ",.2f"),
           "+" if up else "&minus;",
           format(abs(d.get("change_pct") or 0), ".2f"),
           "+" if per_g >= 0 else "&minus;",
           format(abs(per_g), ",.2f"),
           format(hi, ",.2f"))
        + ('<script>(function(){'
           'var MV={lo:%r,hi:%r,op:%r,fx:%r};'
           'function f(n,d){n=n+(n<0?-1e-9:1e-9);'
           'return n.toLocaleString("en-US",{minimumFractionDigits:d,'
           'maximumFractionDigits:d});}'
           'function g(i){return document.getElementById(i);}'
           'window.lvHooks=window.lvHooks||[];'
           'window.lvHooks.push(function(p,m){'
           'if(!(p>100)||m&&m.closed)return;'
           'if(p<MV.lo){MV.lo=p;if(g("mvLow"))g("mvLow").textContent="$"+f(p,2);}'
           'if(p>MV.hi){MV.hi=p;if(g("mvHigh"))g("mvHigh").textContent="$"+f(p,2);}'
           'var r=(MV.hi-MV.lo)||1,pos=Math.max(0,Math.min(1,(p-MV.lo)/r))*100;'
           'if(g("mvMark"))g("mvMark").style.left=pos+"%%";'
           'var d=p-MV.op,up=d>=0,sg=up?"+":"\\u2212";'
           'if(g("mvChg"))g("mvChg").textContent=sg+"$"+f(Math.abs(d),2);'
           'if(g("mvChgP"))g("mvChgP").textContent=sg+f(Math.abs(d/MV.op*100),2)+"%%";'
           'if(g("mvChgG"))g("mvChgG").textContent=sg+f(Math.abs(d/31.1034768*MV.fx),2);'
           '});})();</script>'
           % (lo, hi, op, fx)))


def call_card(posterior, scen_defs, spot, dated_path=None):
    """A short version of the call, high on the page.

    The full write-up sits a third of the way down and the user said,
    fairly, that he could not see it. This is the one-breath version with
    a link to the rest.
    """
    if not posterior:
        return ""
    try:
        import outlook as _o
    except Exception:
        return ""
    lead = max(posterior, key=posterior.get)
    d = (scen_defs or {}).get(lead) or {}
    end = [m for _p, _l, _h, m, _w in _o.PATH][-1]
    # The low has to come from the dated path, which is the forecast the
    # page is actually scored against and the one the chart draws. Taking
    # the lowest midpoint of the quarterly bands instead put "$3,450 in
    # Q1 2027" on the first screen while the dated path a few sections
    # below marked $3,280 in February as "The low". Same page, same
    # forecast, two different answers to the one question a reader cares
    # about: how far does it fall.
    low_val, low_when = None, None
    for _p in (dated_path or []):
        g = _p.get("gold")
        if g and (low_val is None or g < low_val):
            low_val, low_when = g, _p.get("date")
    if low_val is None:
        _lo = min(_o.PATH, key=lambda x: x[3])
        low_val, low_when = _lo[3], _lo[0]
    else:
        try:
            import datetime as _dt
            low_when = _dt.date.fromisoformat(low_when).strftime("%B %Y")
        except Exception:
            pass
    pct = ((end - spot) / spot * 100.0) if spot else 0.0
    _shown = pct_ints(posterior)
    rows = ""
    for k in sorted(posterior, key=lambda x: -posterior[x]):
        dd = (scen_defs or {}).get(k) or {}
        rows += ('<span style="display:inline-block;margin:0 14px 4px 0;'
                 'white-space:nowrap"><b style="color:%s">%.0f%%</b> '
                 '<span style="color:#444">%s</span></span>'
                 % (dd.get("colour", "#777"), _shown.get(k, posterior[k]),
                    e(dd.get("name", k))))
    return (
        '<div style="border:2px solid #4a4a4a;border-radius:10px;'
        'padding:18px 20px;margin-bottom:26px;background:#fafaf7">'
        '<div style="font-size:10.5px;letter-spacing:2px;color:#4a4a4a;'
        'font-weight:700;margin-bottom:7px">MY CALL &middot; WRITTEN %s</div>'
        '<div style="font-size:16.5px;line-height:1.55;margin-bottom:10px">'
        'I expect gold to fall further before it rises. I think the low of '
        'this cycle prints near <b>$%s</b> in <b>%s</b>, and that gold ends '
        '2027 around <b>$%s</b> &mdash; about <b>%+.0f%%</b> from here, and '
        'deliberately below what the big banks are forecasting.</div>'
        '<div style="font-size:13.5px;margin-bottom:9px">%s</div>'
        '<div style="font-size:13px;color:#666">Most likely: <b>%s</b>. '
        '<a href="#s-what-i-think-happens-next" style="color:#1a56b8">'
        'Read the full call, the bank forecasts and what would prove it '
        'wrong &rarr;</a></div></div>'
        % (e(_o.CALL_DATE), format(low_val, ",.0f"), e(low_when),
           format(end, ",.0f"), pct, rows, e(d.get("name", lead))))


def outlook_block(spot, posterior, priors, scen_defs):
    """Render the dated call against the ONE set of scenario weights.

    This block carries no probabilities of its own. It shows my starting
    view (the prior, from config) beside what the engine makes of it after
    today's data (the posterior), for the same four scenarios the rest of
    the page uses. Two sets of numbers for one judgement is how the page
    came to claim a 58% most-likely path in one section and 30% in another.
    """
    try:
        import outlook as _o
    except Exception:
        return ""
    import datetime as _dt
    try:
        age = (_dt.date.today() - _dt.date.fromisoformat(_o.CALL_DATE)).days
    except Exception:
        age = 0
    posterior = posterior or {}
    priors = priors or {}

    rows = ""
    for per, lo, hi, mid, why in _o.PATH:
        arrow = ""
        if spot:
            pct = (mid - spot) / spot * 100.0
            if abs(pct) < 0.5:
                arrow = "about where it is now"
            else:
                arrow = ("&#9650;" if pct > 0 else "&#9660;") + " %+.0f%%" % pct
        rows += (
            '<tr><td style="padding:7px 8px;border-bottom:1px solid #eee;'
            'font-weight:600;white-space:nowrap">%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;'
            'font-variant-numeric:tabular-nums;white-space:nowrap">'
            '$%s &ndash; $%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;'
            'font-weight:700;font-variant-numeric:tabular-nums;'
            'white-space:nowrap">$%s<div style="font-size:11px;'
            'font-weight:500;color:#777">%s</div></td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;'
            'font-size:12.5px;color:#555">%s</td></tr>'
            % (e(per), format(lo, ",.0f"), format(hi, ",.0f"),
               format(mid, ",.0f"), arrow, e(why)))

    scen = ""
    _shown = pct_ints(posterior)
    for k in sorted(posterior, key=lambda x: -posterior[x]):
        d = (scen_defs or {}).get(k) or {}
        colour = d.get("colour", "#777")
        now = posterior.get(k)
        was = priors.get(k)
        move = ""
        if was is not None and now is not None:
            diff = now - was
            if abs(diff) >= 0.5:
                move = ('<span style="font-size:11.5px;color:#777"> '
                        '(my starting view %s%%, today&rsquo;s data moved it '
                        '%s%.1f)</span>'
                        % (format(was, ".0f"), "+" if diff > 0 else "&minus;",
                           abs(diff)))
            else:
                move = ('<span style="font-size:11.5px;color:#777"> '
                        '(unchanged from my starting view)</span>')
        scen += (
            '<div style="border:1px solid #e8e8e8;border-left:4px solid %s;'
            'border-radius:7px;padding:11px 14px;margin-bottom:9px">'
            '<div style="font-weight:700;font-size:14.5px;margin-bottom:3px">'
            '<span style="color:%s">%s%%</span> &nbsp;%s%s</div>'
            '<div style="font-size:12px;color:#777;margin-bottom:4px">%s</div>'
            '<div style="font-size:13px;color:#555;line-height:1.55">%s</div>'
            '</div>'
            % (colour, colour,
               format(_shown[k], "d") if now is not None else "?",
               e(d.get("name", k)), move, e(d.get("gold", "")),
               e(_o.NARRATIVE.get(k, ""))))

    # What my own scenario weights imply for end-2027, so the headline
    # number in the table above cannot drift away from the probabilities
    # the rest of the page is using.
    implied = None
    num = den = 0.0
    for k, p in posterior.items():
        tgt = ((scen_defs or {}).get(k) or {}).get("end2027")
        if tgt:
            num += (p / 100.0) * tgt
            den += p / 100.0
    if den > 0:
        implied = num / den
    mine = [m for _p, _l, _h, m, _w in _o.PATH][-1]
    implied_html = ""
    if implied:
        gap = mine - implied
        implied_html = (
            '<div style="border:1px solid #e3e3e3;border-radius:7px;'
            'padding:10px 13px;margin:0 0 16px;background:#fbfbf8;'
            'font-size:13px;color:#555;line-height:1.55">'
            '<b>Cross-check.</b> Weighting the four scenarios above by the '
            'probabilities the page is actually using gives <b>$%s</b> for '
            'end-2027. My own number is <b>$%s</b>, which is %s. The gap is '
            'deliberate: the credit scenario reaches its target late and '
            'violently, and I would rather be early and wrong about the '
            'size than late and wrong about the direction.</div>'
            % (format(implied, ",.0f"), format(mine, ",.0f"),
               ("$%s lower" % format(abs(gap), ",.0f")) if gap < 0
               else ("$%s higher" % format(abs(gap), ",.0f"))))

    cons = ""
    for who, px, note in _o.CONSENSUS:
        gap = "%+.0f%%" % ((px - spot) / spot * 100.0) if spot else ""
        cons += (
            '<tr><td style="padding:5px 8px;border-bottom:1px solid #f0f0f0">'
            '%s</td>'
            '<td style="padding:5px 8px;border-bottom:1px solid #f0f0f0;'
            'text-align:right;font-variant-numeric:tabular-nums;'
            'font-weight:600">$%s</td>'
            '<td style="padding:5px 8px;border-bottom:1px solid #f0f0f0;'
            'text-align:right;font-variant-numeric:tabular-nums;'
            'color:#777;white-space:nowrap">%s</td>'
            '<td style="padding:5px 8px;border-bottom:1px solid #f0f0f0;'
            'font-size:12px;color:#777">%s</td></tr>'
            % (e(who), format(px, ",.0f"), gap, e(note)))

    trig = ""
    for what, then, colour in _o.TRIGGERS:
        trig += ('<li style="margin-bottom:9px"><b style="color:%s">%s</b><br>'
                 '<span style="color:#555">%s</span></li>'
                 % (colour, e(what), e(then)))

    warn = ""
    if age > _o.CALL_STALE_DAYS:
        warn = ('<div style="background:#fff4e5;border:1px solid #e8c9a0;'
                'border-radius:6px;padding:8px 11px;margin-bottom:10px;'
                'font-size:12.5px;color:#9a6b2f">This call is %d days old '
                'and was due to be rewritten after the December Fed '
                'meeting. Treat it as history, not advice.</div>' % age)

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">What I think happens next</h2>'
        '<div style="color:#777;font-size:12.5px;margin-bottom:10px">'
        'My own call, written down on %s so it can be marked wrong later. '
        'The percentages are the same ones the rest of the page uses: my '
        'starting view after the engine applies the latest readings. The words are '
        'opinion; everything above this section is measurement.</div>'
        '%s'
        '<table style="width:100%%;border-collapse:collapse;margin-bottom:16px;'
        'font-size:13.5px">'
        '<tr style="font-size:11px;letter-spacing:.8px;color:#777;'
        'text-transform:uppercase"><td style="padding:0 8px 5px">Period</td>'
        '<td style="padding:0 8px 5px">Range</td>'
        '<td style="padding:0 8px 5px">Central</td>'
        '<td style="padding:0 8px 5px">Why</td></tr>%s</table>'
        '<div style="font-size:13px;font-weight:700;margin:0 0 7px">'
        'How it could play out</div>%s'
        '%s'
        '<div style="font-size:13px;font-weight:700;margin:16px 0 7px">'
        'What the big banks expect by the end of 2027</div>'
        '<div style="overflow-x:auto"><table style="width:100%%;'
        'border-collapse:collapse;font-size:13px;min-width:430px">%s</table></div>'
        '<div style="font-size:12px;color:#777;margin:7px 0 0">Gathered '
        '27&ndash;29 November 2026. Every one of them is above today&rsquo;s '
        'price; the lowest is RBC at $4,225. My own end-2027 number is '
        'deliberately below the median of this list.</div>'
        '<div style="font-size:13px;font-weight:700;margin:18px 0 7px">'
        'What would prove this wrong</div>'
        '<ul style="padding-left:19px;margin:0 0 30px;font-size:13.5px;'
        'line-height:1.5">%s</ul>'
        % (e(_o.CALL_DATE), warn, rows, scen, implied_html, cons, trig))


def plan_block(price, basis_label="Today's price", fx=3.75,
               shop_name=None, shop_prem=None):
    """Render the user's own buying plan, measured against today's price.

    `basis_label` names the number being compared, so the sentence can never
    be read against the headline figure when the two are different things.

    Every dollar-an-ounce figure is also given in riyals a gram, because that
    is the only number any of this can be acted on with. Nobody standing at a
    counter in Dammam is quoted dollars an ounce.
    """
    cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            plan = json.load(fh).get("plan")
    except Exception:                                      # noqa: BLE001
        return ""
    if not plan:
        return ""

    cards = []
    for t in plan.get("tranches", []):
        done = t.get("status") == "done"
        col = C["bull"] if done else "#b0a06a"
        if done:
            _g = _per_gram(t.get("price"), fx)
            head = ("DONE &middot; %s at %s%s"
                    % (e(t.get("when", "")), money(t.get("price")),
                       ("  &middot;  %s SAR/g" % format(_g, ",.0f")) if _g else ""))
            dist = ""
            if price and t.get("price"):
                diff = float(price) - float(t["price"])
                updown = "above" if diff >= 0 else "below"
                dist = ('<div style="font-size:12.5px;color:%s;margin-top:4px">'
                        "%s is %s %s what you paid.</div>"
                        % (C["bull"] if diff >= 0 else C["bear"],
                           basis_label, money(abs(diff)), updown))
        else:
            lo, hi = t.get("trigger_low"), t.get("trigger_high")
            if lo and hi:
                _gl, _gh = _per_gram(lo, fx), _per_gram(hi, fx)
                head = ("WAITING &middot; buy at %s - %s%s"
                        % (money(lo), money(hi),
                           ("  &middot;  %s - %s SAR/g"
                            % (format(_gl, ",.0f"), format(_gh, ",.0f")))
                           if _gl and _gh else ""))
                dist = ""
                if price:
                    gap = float(price) - float(hi)
                    if gap > 0:
                        dist = ('<div style="font-size:12.5px;color:#8a7a3a;margin-top:4px">'
                                "Still %s too expensive. Do nothing.</div>" % money(gap))
                    else:
                        dist = ('<div style="font-size:13px;color:%s;font-weight:700;margin-top:4px">'
                                "IN RANGE NOW - this is your buy.</div>" % C["bull"])
            else:
                head = "WAITING &middot; no price trigger - timing based"
                dist = ""
        cards.append(
            '<div style="border:1px solid #e3e3e3;border-left:4px solid %s;border-radius:7px;'
            'padding:12px 14px;margin-bottom:9px;background:#fff">'
            '<div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">'
            '<b style="font-size:15px">%s</b>'
            '<span style="font-size:11.5px;letter-spacing:1px;color:%s;font-weight:700">%s</span></div>'
            '<div style="color:#555;font-size:13px;margin-top:5px;line-height:1.5">%s</div>%s</div>'
            % (col, e(t.get("label", "Tranche")), col, head, e(t.get("note", "")), dist)
        )

    def _annotate(txt):
        """Add the riyal-per-gram equivalent after any $ level in a rule."""
        def sub(m):
            g = _per_gram(m.group(1).replace(",", ""), fx)
            return ("%s (about %s SAR a gram of 24k)" % (m.group(0), format(g, ",.0f"))) \
                if g else m.group(0)
        return re.sub(r"\$([0-9][0-9,]{2,})", sub, txt)

    rules = "".join('<li style="margin-bottom:7px">%s</li>' % _annotate(e(r))
                    for r in plan.get("rules", []))
    notes = "".join('<li style="margin-bottom:7px">%s</li>' % e(n) for n in plan.get("buying_notes", []))

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">A suggested plan</h2><div style="border:1px solid #d9c38a;background:#fffdf4;border-radius:7px;padding:10px 13px;margin:0 0 12px;font-size:12.5px;color:#6b5a1f;line-height:1.55"><b>You have not told me that you own any gold, and nothing here says you do.</b> This is a suggested way to buy, not a record of anything you have done. Change any level you disagree with.</div>'
        '%s'
        '<div style="color:#777;font-size:12.5px;margin-bottom:12px">%s<br>%s</div>'
        '%s'
        '<div style="color:#888;font-size:12px;margin:-2px 0 10px;line-height:1.5">'
        'The riyal-per-gram figures are the <b>metal value</b> of 24k at that world '
        'price%s. A shop adds its making charge on top, so what you hand over at the '
        'counter is always higher.</div>'
        '<div style="border:1px solid #e3e3e3;border-radius:7px;padding:14px 16px;margin:14px 0 8px;background:#fcfcfa">'
        '<div style="font-size:11px;letter-spacing:1.5px;color:#8a7a3a;font-weight:700;margin-bottom:8px">SUGGESTED RULES</div>'
        '<ul style="padding-left:19px;margin:0;font-size:13.5px">%s</ul></div>'
        '<div style="border:1px solid #e3e3e3;border-radius:7px;padding:14px 16px;margin-bottom:30px;background:#fcfcfa">'
        '<div style="font-size:11px;letter-spacing:1.5px;color:#8a7a3a;font-weight:700;margin-bottom:8px">'
        'BUYING IT IN SAUDI ARABIA</div>'
        '<ul style="padding-left:19px;margin:0;font-size:13.5px">%s</ul></div>'
        % (entry_summary(price, fx), e(plan.get("who", "")),
           e(plan.get("style", "")), "".join(cards),
           ((" &mdash; at %s today that is <b>+%s%%</b> on 24k" %
             (e(shop_name), format(shop_prem, ".1f")))
            if shop_name and shop_prem else ""),
           rules, notes)
    )


def local_block(snap):
    """Show the world price converted into Saudi and Indian shop prices."""
    loc = snap.get("local") or {}
    if not loc.get("markets"):
        return ""

    cards = []
    for m in loc["markets"]:
        rows = []
        _sess = (snap.get("indicators") or {}).get("session") or {}
        n_pub = sum(1 for r in m["rows"] if r.get("basis") == "published")
        if n_pub:
            srcs = ((snap.get("indicators") or {}).get("published") or {}).get(m.get("key"), {})
            names = ", ".join(srcs.get("sources") or [])
            head = ("Read straight off %s - the rate being published in the market right now, "
                    "not worked out from the dollar price." % (names or "local price sites"))
        elif m.get("premium_measured"):
            # the left column is converted from spot, but the right-hand column
            # is a real published rate - say exactly that, nothing vaguer
            head = ("Left column converted from live spot. Right column read straight off "
                    "%s, so it already includes duty, tax and the local premium."
                    % (m.get("premium_source") or "local publishers"))
        else:
            head = ("Local sites could not be read this time, so these are converted from "
                    "the spot price instead.")
        rows.append('<tr><td colspan="3" style="padding:2px 8px 9px;color:#777;font-size:12px">'
                    + e(head) + '</td></tr>')

        grams = int(m.get("grams") or (10 if "10" in (m.get("unit") or "") else 1))
        dp = 0 if grams == 10 else 2
        # The browser repaints these cells as
        #   published spot / troy oz * grams * purity * fx * (1+prem) * cal
        # and the only spot it has is the rounded one printed on the page.
        # cal used to be calibrated against the unrounded figure the build
        # worked with, so the two never quite cancelled: on an Indian
        # 22k cell that left the browser showing 11,745.01 against a
        # published 11,745.00. Half a paisa, but it is the page disagreeing
        # with itself, which is the fault the owner keeps finding.
        # Calibrate against the exact number the browser will multiply.
        _pub_spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")
        for r in m["rows"]:
            cal = (r["raw"] / r["computed"]) if r.get("computed") else 1.0
            if _pub_spot and r.get("raw"):
                _pur = r.get("purity", r["purity_pct"] / 100.0)
                _js = (_pub_spot / 31.1034768 * grams * _pur
                       * (m["fx_rate"] or 1.0))
                if _js:
                    cal = r["raw"] / _js
            attrs = ('data-lv="1" data-fx="%s" data-g="%s" data-pur="%s" data-dp="%s" data-cal="%s"'
                     % (m["fx_rate"], grams, r.get("purity", r["purity_pct"] / 100.0), dp,
                        round(cal, 12)))
            rows.append(
                '<tr>'
                '<td style="padding:7px 8px;border-bottom:1px solid #eee"><b>%s</b>'
                '<span style="color:#999;font-size:11.5px"> %s%%</span></td>'
                '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
                'font-family:ui-monospace,Menlo,monospace" %s data-prem="0">%s</td>'
                '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
                'font-family:ui-monospace,Menlo,monospace;color:#8a7a3a" %s data-prem="%s">'
                '<b>%s</b></td>'
                '</tr>'
                % (e(r["karat"]), r["purity_pct"],
                   attrs, format(r["raw"], ",.2f"),
                   attrs,
                   repr(round((r["with_premium"] / r["raw"] - 1) * 100, 10)
                        if r.get("raw") else (m["premium_pct"] or 0)),
                   format(r["with_premium"], ",.2f"))
            )
        cards.append(
            '<div style="border:1px solid #e3e3e3;border-radius:8px;padding:14px 16px;'
            'margin-bottom:12px;background:#fff">'
            '<div style="display:flex;justify-content:space-between;align-items:baseline;'
            'flex-wrap:wrap;gap:8px">'
            '<b style="font-size:16px">%s</b>'
            '<span style="color:#888;font-size:11.5px">%s</span></div>'
            '<div style="color:#777;font-size:12px;margin:3px 0 9px">%s &middot; %s</div>'
            '<table style="width:100%%;border-collapse:collapse;font-size:13.5px">'
            '<tr><th style="text-align:left;padding:4px 8px;font-size:11px;color:#999;'
            'text-transform:uppercase;letter-spacing:.8px">Purity</th>'
            '<th style="text-align:right;padding:4px 8px;font-size:11px;color:#999;'
            'text-transform:uppercase;letter-spacing:.8px">Benchmark</th>'
            '<th style="text-align:right;padding:4px 8px;font-size:11px;color:#8a7a3a;'
            'text-transform:uppercase;letter-spacing:.8px">%s</th></tr>'
            '%s</table>'
            '<div style="color:#666;font-size:12.5px;margin-top:9px;line-height:1.5">%s</div>'
            '</div>'
            % (e(m["label"]), e(m["fx_label"]), e(m["currency"]), e(m["unit"]),
               (e(m["premium_label"]) if m.get("premium_measured")
                else "+ %s %s%% (estimate)" % (e(m["premium_label"]), m["premium_pct"])),
               "".join(rows),
               (e(m["note"]) + (
                   '<br><b style="color:#b56a00">The %s%% add-on in the right-hand column is '
                   'an estimate typed in by hand on %s, not a live reading &mdash; '
                   'treat that column as a guide only.</b>'
                   % (m["premium_pct"], e(m.get("premium_entered") or "an earlier date"))
                   if m.get("premium_assumed") and not m.get("premium_measured") else "")))
        )

    nb = loc.get("next_buy") or {}
    target = ""
    if nb.get("ksa_gram_24k"):
        india = (" &middot; <b>%s INR</b> per 10g in India" % format(nb["india_10g_24k"], ",.0f")) \
                if nb.get("india_10g_24k") else ""
        target = (
            '<div style="border:1px dashed #b0a06a;border-radius:8px;padding:12px 15px;'
            'margin-bottom:30px;background:#fcfcfa;font-size:13.5px">'
            '<b style="color:#8a7a3a">Your next buy level in local money:</b> when gold reaches '
            '$%s an ounce, that is about <b>%s SAR</b> per gram of 24k in Saudi Arabia%s '
            '<span style="color:#888">(before dealer premium).</span></div>'
            % (format(nb["usd_oz"], ",.0f"), format(nb["ksa_gram_24k"], ",.2f"), india)
        )

    _open = bool(((snap.get("indicators") or {}).get("session") or {}).get("open"))
    badge_col, badge_txt = ("#2f9e44", "LIVE") if _open else ("#9aa0a6", "FRIDAY&rsquo;S CLOSE")
    src_line = ("Converted from the live <b>spot</b> gold price" if _open else
                "Friday&rsquo;s closing <b>spot</b> gold price")

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">What it costs where you are '
        '<span style="font-size:10.5px;letter-spacing:1.5px;color:%s;'
        'font-weight:700;vertical-align:middle">&#9679; %s</span></h2>'
        '<div style="color:#777;font-size:12.5px;margin-bottom:12px">'
        '%s ($%s an ounce) - the benchmark shops price off, not the futures '
        'contract quoted at the top of this page.</div>'
        '%s%s'
        % (badge_col, badge_txt, src_line,
           format(loc.get("world_usd_oz", 0), ",.2f"), "".join(cards), target)
    )


SOURCE_OF = {
    "spot":     ("Spot gold (XAU/USD)",        "", "spot"),
    "gold":     ("Gold futures (COMEX GC=F)",  "Yahoo Finance", "market"),
    "spotchg":  ("Gold move since midnight",   "Kraken, 24-hour market", "market24"),
    "spotsess": ("Gold move, last full session", "currency-api dated XAU/USD", "market"),
    "fedodds":  ("Next FOMC hike odds", "Kalshi and Polymarket order books", "published_rate"),
    "brent":    ("Brent crude oil",            "Yahoo Finance", "market"),
    "dxy":      ("US dollar index",            "Yahoo Finance", "market"),
    "silver":   ("Silver",                     "Yahoo Finance", "market"),
    "ndx":      ("Nasdaq 100",                 "Yahoo Finance", "market"),
    "gld":      ("GLD gold ETF",               "Yahoo Finance", "market"),
    "orcl":     ("Oracle share price",         "Yahoo Finance", "market"),
    "nvda":     ("Nvidia share price",         "Yahoo Finance", "market"),
    "dgs30":    ("30-year Treasury yield",     "US Federal Reserve (FRED)", "fred"),
    "dgs10":    ("10-year Treasury yield",     "US Federal Reserve (FRED)", "fred"),
    "dgs2":     ("2-year Treasury yield",      "US Federal Reserve (FRED)", "fred"),
    "real10":   ("10-year real yield",         "US Federal Reserve (FRED)", "fred"),
    "fedfunds": ("Fed funds rate",             "US Federal Reserve (FRED)", "fred"),
    "core_pce": ("US core inflation",          "US Federal Reserve (FRED)", "monthly"),
}


def _age_hours(stamp):
    """Hours since a timestamp, whatever shape it arrived in."""
    t = str(stamp or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M UTC", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(t[:len(datetime.now().strftime(fmt))], fmt)
            return (datetime.utcnow() - dt).total_seconds() / 3600.0
        except Exception:                                  # noqa: BLE001
            continue
    return None


def _fill_live(txt, snap):
    """Substitute live figures into event copy.

    An event blurb that hardcodes "~98% priced" becomes a second, staler
    opinion the moment the sources table carries the real number. One figure,
    one origin: the copy asks for it by name and gets today's value.
    """
    if not txt or "{" not in txt:
        return txt
    ind = (snap or {}).get("indicators") or {}
    fo = ind.get("fedodds") or {}
    v = fo.get("value")
    return txt.replace("{FEDODDS}",
                       ("about %s%%" % format(v, ".0f")) if v is not None
                       else "mostly")


# Publishers whose terms ask to be credited with a working link. The source
# cell is escaped like everything else, so the link is added here rather than
# by smuggling raw HTML through the data.
SOURCE_LINKS = {
    "Kalshi": "https://kalshi.com/markets/kxfeddecision",
    "Polymarket": "https://polymarket.com/",
    "Sona Gold & Diamonds": "https://sonagoldanddiamonds.com/",
}


def _src_html(src):
    """Escape a source label, then make any creditable name clickable."""
    out = e(str(src or ""))
    for name, url in SOURCE_LINKS.items():
        tag = e(name)
        if tag in out:
            out = out.replace(
                tag,
                '<a href="%s" target="_blank" rel="noopener noreferrer" '
                'style="color:#8a7a3a">%s</a>' % (e(url), tag), 1)
    return out


def _why_of(ev):
    """The blurb that fits where the event actually is in time.

    An event that has begun must stop describing itself as something that
    is about to happen. The OPEC+ row would otherwise have spent the whole
    afternoon saying a rollover "is already in the price - only a surprise
    moves oil" about a meeting that had already decided.
    """
    if ev.get("started") and ev.get("why_started"):
        return ev["why_started"]
    return ev.get("why", "")


def _vs_world(pct):
    """How the local shop band sits against the world price, in words.

    Printing "they sit -0.0% above the world price" is three mistakes in one
    phrase: a negative zero, a minus sign fighting the word "above", and a
    precision the number does not have. Near parity, say so plainly.
    """
    if abs(pct) < 0.05:
        return (' &nbsp;&middot;&nbsp; they are <b>in line with</b> '
                'the world price')
    word = "above" if pct > 0 else "below"
    return (' &nbsp;&middot;&nbsp; they sit <b>%.1f%%</b> %s the world price'
            % (abs(pct), word))


def _stamp_txt(stamp):
    """Render a timestamp without amputating a publisher's own wording.

    ISO stamps are cut to minute precision because the seconds are noise.
    But a publisher's own stamp is prose - "their stamp 29-11-26" - and the
    same blind slice turned it into "their stamp 29-1", which reads like a
    broken date rather than a source's publication day.
    """
    s = str(stamp or "-").replace("T", " ")
    if re.match(r"^\d{4}-\d{2}-\d{2}[ ]\d{2}:\d{2}", s):
        return s[:16]
    return s


def _freshness(kind, hrs, mkt_open=True):
    """Say in plain words why a number carries the timestamp it does."""
    if kind == "published_rate":
        return ("today&rsquo;s published rate", "#2f9e44")
    if hrs is None:
        return ("&mdash;", "#999")
    if kind == "derived":
        return ("computed live", "#2f9e44")
    if kind == "spot" and not mkt_open:
        # the OTC market is shut: our fetch is recent, the PRICE is Friday's
        return ("Friday&rsquo;s close", "#9aa0a6")
    if kind == "spot":
        return ("live", "#2f9e44")
    if hrs < 2:
        return ("live", "#2f9e44")
    if kind == "market24":
        return ("%.0fh ago" % hrs, "#e8a33d" if hrs > 6 else "#2f9e44")
    if kind == "market":
        if hrs < 26:
            return ("last close", "#2f9e44")
        return ("market shut since Friday", "#2f9e44" if hrs < 80 else "#e8a33d")
    if kind == "fred":
        return ("latest FRED has", "#2f9e44" if hrs < 120 else "#e8a33d")
    if kind == "manual":
        return ("entered by hand", "#e8a33d" if hrs < 720 else "#d6336c")
    if kind == "monthly":
        return ("monthly release", "#2f9e44" if hrs < 1500 else "#e8a33d")
    return ("%.0fh ago" % hrs, "#999")



def history_block(snap, cfg):
    """A plain line chart of what gold has actually done since records began.

    Drawn as inline SVG on the server: no chart library, no network call, no
    JavaScript. It therefore renders identically in an email, with scripts
    blocked, and on a phone with a bad signal. The owner's own buy price and
    the two alert levels are drawn across it so the picture answers the only
    question that matters - am I above or below where I acted.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.jsonl")
    try:
        with open(path) as fh:
            raw = [json.loads(x) for x in fh.read().splitlines() if x.strip()]
    except Exception:                                  # noqa: BLE001
        return ""

    # ONE instrument for the whole line. The early rows of our own log predate
    # the spot feed and carry only a COMEX futures price, which sits about $15
    # away from spot. Falling back to it made the line start on one metal
    # quote and finish on another, and the caption then reported the gap
    # between the two as if gold had moved. Pick a series and stay in it.
    pts = []
    for r in raw:
        v = r.get("spot")
        if not v:
            continue
        try:
            t = datetime.fromisoformat(r["ts"])
        except Exception:                              # noqa: BLE001
            continue
        pts.append((t, float(v), r.get("act")))

    # Real published daily closes give the line genuine depth - months rather
    # than the hours this page has been running. Same instrument, same source
    # family as the live spot feed, so the two join honestly.
    daily = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spot_daily.json")
    try:
        with open(daily) as fh:
            dmap = json.load(fh)
    except Exception:                                  # noqa: BLE001
        dmap = {}
    own_days = {p[0].date().isoformat() for p in pts}
    for d, v in sorted(dmap.items()):
        if not v or d in own_days:
            continue
        try:
            t = datetime.fromisoformat(d + "T21:00:00+00:00")
        except Exception:                              # noqa: BLE001
            continue
        pts.append((t, float(v), None))

    series_label = "Spot gold, dollars per ounce"
    if len(pts) < 2:
        # No spot anywhere: fall back to futures, but say so rather than
        # passing a different contract off as the world price.
        pts = []
        for r in raw:
            v = r.get("gold")
            if not v:
                continue
            try:
                t = datetime.fromisoformat(r["ts"])
            except Exception:                          # noqa: BLE001
                continue
            pts.append((t, float(v), r.get("act")))
        series_label = "COMEX gold futures, dollars per ounce"
    if len(pts) < 2:
        return ""
    pts.sort(key=lambda x: x[0])

    # This file gains a row every time the page rebuilds - about twenty-four a
    # day, for ever. Drawing all of them would bloat the page and draw a line
    # too dense to read, so thin it out evenly while always keeping the first
    # and the last point, which are the two the caption talks about.
    CAP = 240
    if len(pts) > CAP:
        step = len(pts) / float(CAP - 1)
        thinned = [pts[int(i * step)] for i in range(CAP - 1)]
        thinned.append(pts[-1])
        seen = set()
        deduped = []
        for p in thinned:
            if p[0] not in seen:
                seen.add(p[0])
                deduped.append(p)
        pts = deduped

    plan = (cfg or {}).get("plan") or {}
    alerts = (cfg or {}).get("alerts") or {}
    buy = None
    for _t in (plan.get("tranches") or []):
        if _t.get("status") == "done" and _t.get("price"):
            buy = _t["price"]
            break
    lines = []
    for lab, val, col in (("you bought here", buy, "#2f9e44"),
                          ("buy the second third", alerts.get("buy_second"), "#1c7ed6"),
                          ("plan is wrong below this", alerts.get("invalidate"), "#d6336c")):
        if val:
            lines.append((lab, float(val), col))

    # Scale to the PRICE, not to the reference levels. A line sitting 10% away
    # would otherwise flatten the real movement into a straight line and the
    # chart would say nothing. Levels that fall outside the frame are listed
    # underneath with their distance instead of being drawn.
    pv = [p[1] for p in pts]
    lo, hi = min(pv), max(pv)
    mid = (lo + hi) / 2.0
    floor_span = mid * 0.015                     # never less than 1.5% of price
    if (hi - lo) < floor_span:
        lo, hi = mid - floor_span / 2.0, mid + floor_span / 2.0
    pad = (hi - lo) * 0.18
    lo, hi = lo - pad, hi + pad
    for _lab, _v, _c in lines:                   # grow a little to catch a near level
        if hi < _v <= hi + (hi - lo) * 0.35:
            hi = _v + (hi - lo) * 0.06
        elif lo > _v >= lo - (hi - lo) * 0.35:
            lo = _v - (hi - lo) * 0.06
    W, H, L, R, T, B = 660.0, 190.0, 46.0, 12.0, 12.0, 26.0
    t0, t1 = pts[0][0].timestamp(), pts[-1][0].timestamp()
    span = max(t1 - t0, 1.0)

    def X(t):
        return L + (t.timestamp() - t0) / span * (W - L - R)

    def Y(v):
        return T + (hi - v) / (hi - lo) * (H - T - B)

    poly = " ".join("%.1f,%.1f" % (X(t), Y(v)) for t, v, _ in pts)
    area = "%.1f,%.1f %s %.1f,%.1f" % (X(pts[0][0]), H - B, poly, X(pts[-1][0]), H - B)

    rules = []
    for lab, val, col in lines:
        if not (lo < val < hi):
            continue
        y = Y(val)
        rules.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
            'stroke-width="1" stroke-dasharray="4 3" opacity=".75"/>'
            '<text x="%.1f" y="%.1f" font-size="9.5" fill="%s">%s</text>'
            % (L, y, W - R, y, col, L + 3, y - 3, col, e(lab)))

    grid = []
    for frac in (0.0, 0.5, 1.0):
        v = lo + (hi - lo) * frac
        y = Y(v)
        grid.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#eee" stroke-width="1"/>'
            '<text x="4" y="%.1f" font-size="9.5" fill="#999">%s</text>'
            % (L, y, W - R, y, y + 3, format(v, ",.0f")))

    def when(t):
        return t.strftime("%d %b %H:%M")

    first, last = pts[0], pts[-1]
    chg = last[1] - first[1]
    chgpct = chg / first[1] * 100.0 if first[1] else 0.0
    col = "#2f9e44" if chg >= 0 else "#d6336c"
    arrow = "&#9650;" if chg >= 0 else "&#9660;"

    hours = (last[0] - first[0]).total_seconds() / 3600.0
    if hours < 48:
        span_txt = "%.0f hours" % hours
    else:
        span_txt = "%.0f days" % (hours / 24.0)

    dots = ('<circle cx="%.1f" cy="%.1f" r="3" fill="#8a7a3a"/>'
            % (X(last[0]), Y(last[1])))

    away = []
    for lab, val, _c in lines:
        if lo < val < hi:
            continue
        d = (val - last[1]) / last[1] * 100.0
        away.append("%s %s is %s%% %s" % (e(lab[:1].upper() + lab[1:]), money(val),
                                          format(abs(d), ".1f"),
                                          "above" if d > 0 else "below"))
    offscreen = (" Off the top or bottom of this chart: " + "; ".join(away) + "."
                 ) if away else ""

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">How the price has moved</h2>'
        '<div style="color:#666;font-size:13px;margin-bottom:10px">'
        'Every published close for the last %s, plus this page&rsquo;s own '
        'readings since midnight &mdash; %s points in all. '
        '<b style="color:%s">%s %s (%s%%)</b> over that stretch.</div>'
        '<div style="border:1px solid #e3e3e3;border-radius:8px;padding:10px 8px 4px;'
        'background:#fff;margin-bottom:8px;overflow-x:auto">'
        '<svg viewBox="0 0 %d %d" width="100%%" preserveAspectRatio="xMidYMid meet" '
        'style="display:block;min-width:300px" role="img" '
        'aria-label="Gold price history chart">'
        '%s'
        '<polygon points="%s" fill="#8a7a3a" opacity=".07"/>'
        '<polyline points="%s" fill="none" stroke="#8a7a3a" stroke-width="1.8" '
        'stroke-linejoin="round" stroke-linecap="round"/>'
        '%s%s'
        '<text x="%.1f" y="%.1f" font-size="9.5" fill="#999">%s</text>'
        '<text x="%.1f" y="%.1f" font-size="9.5" fill="#999" text-anchor="end">%s</text>'
        '</svg></div>'
        '<div style="color:#888;font-size:12px;margin-bottom:30px">'
        '%s. Daily closes up to yesterday, then this page&rsquo;s own readings '
        'for today.%s</div>'
        % (span_txt, len(pts), col, arrow, money(abs(chg)), format(chgpct, "+.2f"),
           int(W), int(H),
           "".join(grid), area, poly, "".join(rules), dots,
           L, H - 8, e(when(first[0])),
           W - R, H - 8, e(when(last[0])), e(series_label), offscreen)
    )



def countdown_block(snap, news):
    """A live countdown to the next thing that can actually move the price.

    The event table already lists dates, but a date is not urgency. This ticks
    down second by second so the owner can see the Fed meeting approaching
    without doing arithmetic in their head. Server-rendered first, so it is
    correct before any JavaScript runs.
    """
    # "today" counts. An OPEC+ meeting three hours away is the next thing
    # that can move the price; it was being skipped because only events
    # dated after today were considered, so the box pointed at a Fed
    # meeting ten days out while the real catalyst was the same morning.
    evs = [x for x in (news.get("events") or [])
           if x.get("status") in ("upcoming", "today") and x.get("date")]
    if not evs:
        return ""
    key = next((x for x in evs if x.get("key")), evs[0])
    nxt = evs[0]

    def _at(ev):
        """The event's own start time where it has one, else the US afternoon."""
        hh, mm = 19, 0
        if ev.get("utc"):
            try:
                hh, mm = (int(p) for p in str(ev["utc"]).split(":"))
            except (TypeError, ValueError):
                hh, mm = 19, 0
        return datetime.strptime(ev["date"], "%Y-%m-%d").replace(
            hour=hh, minute=mm, tzinfo=timezone.utc)

    try:
        when = _at(key)
    except Exception:                                        # noqa: BLE001
        return ""
    # If the flagged event has already begun, fall through to the next one
    # rather than printing a countdown that has run out.
    if (when - datetime.now(timezone.utc)).total_seconds() <= 0:
        later = [x for x in evs if _at(x) > datetime.now(timezone.utc)]
        if not later:
            return ""
        key = next((x for x in later if x.get("key")), later[0])
        nxt = later[0]
        when = _at(key)
    secs = (when - datetime.now(timezone.utc)).total_seconds()
    if secs <= 0:
        return ""
    d = int(secs // 86400)
    h = int((secs % 86400) // 3600)
    m = int((secs % 3600) // 60)

    other = ""
    if nxt is not key:
        other = ('<div style="font-size:12.5px;color:#777;margin-top:6px">'
                 'Before that: <b>%s</b>, %s &mdash; %s</div>' 
                 % (e(nxt.get("label", "")),
                    e("today at %s GMT" % nxt["utc"]) if nxt.get("utc")
                    and nxt.get("days") == 0 else e("on " + nxt.get("date", "")),
                    e(_fill_live(_why_of(nxt), snap))))

    return (
        '<div style="border:1px solid #e3d9b0;background:#fffdf5;border-radius:8px;'
        'padding:12px 15px;margin-bottom:22px">'
        '<div style="font-size:11px;letter-spacing:.9px;text-transform:uppercase;'
        'color:#8a7a3a;font-weight:700;margin-bottom:3px">Next thing that can move the price</div>'
        '<div style="display:flex;justify-content:space-between;align-items:baseline;'
        'gap:10px;flex-wrap:wrap">'
        '<div style="font-size:16px;font-weight:700">%s</div>'
        '<div id="cdClock" style="font-family:ui-monospace,Menlo,monospace;'
        'font-size:17px;font-weight:800;color:#8a7a3a">%s</div></div>'
        '<div style="font-size:13px;color:#555;margin-top:3px">%s</div>'
        '%s'
        '</div>'
        '<script>'
        '(function(){'
        'var target=%d*1000, el=document.getElementById("cdClock");'
        'if(!el) return;'
        'function tick(){'
        'var s=Math.floor((target-Date.now())/1000);'
        'if(s<=0){ el.textContent="happening now"; return; }'
        'var d=Math.floor(s/86400), h=Math.floor((s%%86400)/3600),'
        'm=Math.floor((s%%3600)/60), ss=s%%60;'
        'el.textContent = d+"d "+h+"h "+(m<10?"0":"")+m+"m "+(ss<10?"0":"")+ss+"s";'
        '}'
        'tick(); setInterval(tick,1000);'
        '})();'
        '</script>'
        % (e(key.get("label", "")),
           ("%dd %dh" % (d, h)) if d else ("%dh %02dm" % (h, m)),
           e(_fill_live(_why_of(key), snap)), other,
           int(when.timestamp()))
    )



def fed_expect_block(snap):
    """What the bond market is actually pricing for the Fed, from live data.

    Everyone quotes CME FedWatch, which has no free feed. But the Treasury
    bill market answers the same question and FRED publishes it daily: a
    one-month bill yielding well above the Fed's own overnight rate means
    traders are positioned for that rate to rise within the month. This is a
    reading, not a guess, and it is stated as a direction rather than a fake
    probability - a bill curve cannot tell you the odds to one decimal place.
    """
    ind = snap.get("indicators") or {}
    b = ind.get("bill1m") or {}
    f = ind.get("fedfunds") or {}
    bv, fv = b.get("value"), f.get("value")
    if bv is None or fv is None:
        return ""
    gap = (bv - fv) * 100.0                              # basis points

    if gap >= 18:
        verdict = ("Short-term lenders are demanding noticeably more than the Fed "
                   "is paying. The bill market is positioned for the Fed to raise "
                   "rates within the month.")
        tone, col = "Priced for a rise", "#d6336c"
    elif gap >= 6:
        verdict = ("Bills yield a little above the Fed's own rate &mdash; a lean "
                   "towards higher rates, but nothing emphatic.")
        tone, col = "Leaning higher", "#e8a33d"
    elif gap > -6:
        verdict = ("Bills and the Fed's own rate are in line. The market expects "
                   "no change in the next month.")
        tone, col = "Priced for no change", "#2f9e44"
    else:
        verdict = ("Bills yield less than the Fed is paying, which is how the "
                   "market behaves when it expects a cut. That would normally "
                   "be good for gold.")
        tone, col = "Priced for a cut", "#1c7ed6"

    return (
        '<div style="border:1px solid #e3e3e3;border-radius:8px;padding:12px 15px;'
        'background:#fff;margin:0 0 30px">'
        '<div style="display:flex;justify-content:space-between;align-items:baseline;'
        'gap:10px;flex-wrap:wrap;margin-bottom:5px">'
        '<b style="font-size:15px">What the bond market expects from the Fed</b>'
        '<span style="font-size:12px;font-weight:700;color:%s">%s</span></div>'
        '<div style="font-size:13.5px;color:#444;line-height:1.55">%s</div>'
        '<div style="font-size:12.5px;color:#777;margin-top:7px">'
        'One-month Treasury bill <b>%s%%</b> (%s) against the Fed&rsquo;s own '
        'overnight rate <b>%s%%</b> (%s) &mdash; a gap of <b>%s basis points</b>. '
        'Both read live from the US Federal Reserve&rsquo;s own database.</div>'
        '</div>'
        % (col, e(tone), verdict,
           format(bv, ".2f"), e(b.get("date") or "latest"),
           format(fv, ".2f"), e(f.get("date") or "latest"),
           format(gap, "+.0f"))
    )


def sources_block(snap):
    """Every number on the page, with its own timestamp, source and freshness.

    Built from the data itself rather than a hand-kept list, so a row can never
    quietly go missing again when an indicator changes shape.
    """
    ind = snap.get("indicators") or {}
    loc = snap.get("local") or {}
    _mkt_open = bool((ind.get("session") or {}).get("open"))
    _manual = (snap.get("manual") or {})
    rows, oldest, oldest_name = [], 0.0, ""

    def add(label, val, stamp, src, kind):
        nonlocal oldest, oldest_name
        hrs = _age_hours(stamp)
        tag, colour = _freshness(kind, hrs, _mkt_open)
        if hrs is not None and kind in ("market24", "market") and hrs > oldest:
            oldest, oldest_name = hrs, label
        rows.append(
            '<tr>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee">%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace">%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;color:#777;'
            'font-size:11.5px">%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;font-size:11.5px;'
            'color:%s">%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;color:#999;'
            'font-size:11.5px">%s</td></tr>'
            % (e(label), e(val), e(_stamp_txt(stamp)),
               colour, tag, _src_html(src))
        )

    for key, (label, src, kind) in SOURCE_OF.items():
        v = ind.get(key) or {}
        if key == "spotchg":
            val = v.get("change_pct")
            val = ("%+.2f%%" % val) if val is not None else None
        elif key == "spotsess":
            val = v.get("session_pct")
            val = ("%+.2f%%" % val) if val is not None else None
        elif key == "fedodds":
            val = v.get("value")
            val = ("%s%%" % format(val, ".1f")) if val is not None else None
        else:
            val = v.get("price", v.get("value"))
        stamp = v.get("asof") or v.get("date")
        if key == "fedodds":
            stamp = v.get("their_date") or stamp
        if key == "spotsess":
            # the row describes a past session, so it must carry THAT date,
            # not the moment we happened to fetch it - otherwise a Friday
            # figure renders as "live"
            stamp = v.get("their_date") or stamp
        if val is None or not stamp:
            continue
        if key == "spot":
            src = "median of %s independent feeds" % (v.get("n_ok") or "?")
        if key == "fedodds":
            src = v.get("source") or src
        if key == "brent" and v.get("contract"):
            # Say which contract. "Brent" means a different number the week
            # the front one expires, and the page was quoting the far one.
            src = "%s, %s contract" % (src, v["contract"])
        add(label, val, stamp, src, kind)

    # the exchange rates actually used, not the ones merely fetched
    fx = loc.get("fx") or {}
    fxl = ind.get("fxlive") or {}
    if fx.get("usdsar"):
        add("US dollar / Saudi riyal", fx["usdsar"], "fixed by SAMA",
            "official peg - what Saudi gold shops price off", "peg")
    if fx.get("usdinr"):
        add("US dollar / Indian rupee", round(fx["usdinr"], 4),
            fxl.get("asof") or "-", "median of %s feeds" % (fxl.get("n_ok") or "?"), "market24")

    # the published local rate tables the page now reads directly
    pub = ind.get("published") or {}
    for mkey, mlabel in (("ksa", "Saudi 24k, per gram"),
                         ("india", "Gold in rupees at the world price, per gram")):
        blk = pub.get(mkey) or {}
        k = (blk.get("karats") or {}).get("24k") or {}
        if k.get("value"):
            add(mlabel, format(k["value"], ",.2f"), blk.get("asof"),
                ", ".join(blk.get("sources") or []) or "local price sites", "spot")

    gt = ind.get("gldt") or {}
    if gt.get("value"):
        add("Gold held by the GLD trust", "%s t" % format(gt["value"], ",.1f"),
            gt.get("asof"),
            "State Street net assets (%s) divided by live spot" % (gt.get("their_date") or "daily"),
            "derived")

    # Anything not read from a market is named as such, with the day it was typed.
    # The label and unit come from config so they can never drift away from the
    # number they describe.
    for _mk in ("oracle_cds_bp", "cb_buying_tonnes_q", "coreweave_2031_yield"):
        _m = (_manual or {}).get(_mk) or {}
        if _m.get("value") is None:
            continue
        _u = _m.get("unit") or ""
        _val = ("%s%s" % (format(float(_m["value"]), ",.1f").rstrip("0").rstrip("."), _u)
                if _u == "%" else
                "%s %s" % (format(float(_m["value"]), ",.1f").rstrip("0").rstrip("."), _u))
        add(_m.get("label") or _mk, _val.strip(), _m.get("asof"),
            "%s - no free live feed, typed in by hand" % (_m.get("source") or "press reports"),
            "manual")

    inr_r = ind.get("inretail") or {}
    if (inr_r.get("rates") or {}).get("24"):
        _dts = [v for v in (inr_r.get("their_dates") or {}).values() if v]
        add("India market rate, 24k/g", format(inr_r["rates"]["24"], ",.2f"),
            "their stamp %s" % (_dts[0] if _dts else "today"),
            "%s (median of %s)" % (", ".join(inr_r.get("sources") or []), inr_r.get("n_ok")),
            "published_rate")

    ret = ind.get("retail") or {}
    # Trace every karat the page quotes, 24k first. The live box, the
    # break-even table and the dealer checker all lead with 24k, so tracing
    # only the 22k left the most-read number on the page unsourced.
    for _k in ("24", "22", "21", "18"):
        if (ret.get("rates") or {}).get(_k):
            add("Shop counter rate, %sk" % _k, format(ret["rates"][_k], ",.2f"),
                "their stamp %s" % (ret.get("their_stamp") or "today"),
                "%s, read from their site" % ret.get("name", "local retailer"),
                "published_rate")

    if not rows:
        return ""

    note = ("Every figure above carries the moment it was published and the freshness is "
            "spelled out, so nothing here has to be taken on trust. ")
    if oldest > 26:
        note += ("The market numbers show Friday because the exchanges are shut for the "
                 "weekend - that is correct, not stuck. ")
    note += ("Treasury yields come from the Federal Reserve, which publishes with a lag and "
             "skipped the Thanksgiving holiday; inflation is a monthly release.")

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">Where these numbers come from</h2>'
        '<div style="color:#777;font-size:12.5px;margin-bottom:10px">%s</div>'
        '<table style="width:100%%;border-collapse:collapse;font-size:13px;margin-bottom:26px">'
        '<tr>'
        '<th style="text-align:left;padding:4px 8px;font-size:10.5px;color:#999;'
        'text-transform:uppercase;letter-spacing:.8px">What</th>'
        '<th style="text-align:right;padding:4px 8px;font-size:10.5px;color:#999;'
        'text-transform:uppercase;letter-spacing:.8px">Value</th>'
        '<th style="text-align:left;padding:4px 8px;font-size:10.5px;color:#999;'
        'text-transform:uppercase;letter-spacing:.8px">Published</th>'
        '<th style="text-align:left;padding:4px 8px;font-size:10.5px;color:#999;'
        'text-transform:uppercase;letter-spacing:.8px">State</th>'
        '<th style="text-align:left;padding:4px 8px;font-size:10.5px;color:#999;'
        'text-transform:uppercase;letter-spacing:.8px">Source</th></tr>'
        '%s</table>' % (note, "".join(rows))
    )


def live_block(snap):
    """A ticker that keeps moving between hourly rebuilds.

    The page itself is static - GitHub rebuilds it roughly hourly. But gold
    never stops: tokenised gold (PAXG) trades 24/7, so its bid/ask moves even
    on a Saturday when COMEX is shut. This block runs in the reader's browser,
    polls two open feeds directly, and updates the number in front of them.

    If either feed is unreachable the static numbers simply stay put - nothing
    on the page breaks.
    """
    loc = snap.get("local") or {}
    fx = loc.get("fx") or {}
    sar = fx.get("usdsar") or 3.75
    inr = fx.get("usdinr") or 0
    base = loc.get("world_usd_oz") or (snap.get("indicators", {}).get("gold") or {}).get("price") or 0
    if not base:
        return ""

    import urllib.request as _u

    def _get(url):
        _rq = _u.Request(url, headers={"User-Agent": "curl/8.5.0", "Accept": "*/*"})
        return json.load(_u.urlopen(_rq, timeout=8))

    # how far the published local rate sits from our own arithmetic, so the live
    # figures tick from the published level rather than drifting back to ours
    cal_sar, cal_inr, cal_sar22, cal_inr22 = 1.0, 1.0, 1.0, 1.0
    for _m in ((snap.get("local") or {}).get("markets") or []):
        for _r in (_m.get("rows") or []):
            if not _r.get("computed"):
                continue
            _c = round(_r["raw"] / _r["computed"], 6)
            _k, _mk = _r.get("karat"), _m.get("key")
            if _mk == "ksa" and _k == "24k":
                cal_sar = _c
            elif _mk == "ksa" and _k == "22k":
                cal_sar22 = _c
            elif _mk == "india" and _k == "24k":
                cal_inr = _c
            elif _mk == "india" and _k == "22k":
                cal_inr22 = _c

    # The counter rate the owner would actually be charged, taken from the
    # retailer feed - never the metal value wearing a shop label.
    _ret = (snap.get("indicators") or {}).get("retail") or {}
    _srates = _ret.get("rates") or {}
    _shop_name = _ret.get("name") or "your shop"
    _shop_ok = bool(_srates.get("24") and _srates.get("22"))
    _shop24 = format(_srates["24"], ",.2f") if _srates.get("24") else "-"
    _shop22 = format(_srates["22"], ",.2f") if _srates.get("22") else "-"

    # When the bank market is shut the "live market implies" line must start on
    # the 24-hour token price, not on Friday's metal value - otherwise a reader
    # whose JavaScript has not run yet sees a stale figure under a live label.
    _sess_open = bool(((snap.get("indicators") or {}).get("session") or {}).get("open"))
    _tok = ((snap.get("indicators") or {}).get("token") or {}).get("price")
    _lbase = base if (_sess_open or not _tok) else _tok
    if _sess_open:
        _lvchg = '<span style="color:#888">connecting to the live feed&hellip;</span>'
    else:
        _dd = _lbase - base
        _lvchg = ('<span style="color:%s;font-weight:700">%s $%s</span> '
                  '<span style="color:#888">vs Friday&rsquo;s close of $%s</span>'
                  % ("#2f9e44" if _dd >= 0 else "#d6336c",
                     "&#9650;" if _dd >= 0 else "&#9660;",
                     format(abs(_dd), ",.2f"), format(base, ",.2f")))

    # The spot-to-token basis, taken from the one pair this build already
    # measured at the same instant. It used to re-fetch Kraken PAXG here, a
    # second call to a moving market several seconds after the snapshot was
    # taken, and against one venue instead of the median of three. The two
    # numbers then disagreed by ten to forty cents at random, which is both
    # the page disagreeing with itself and - once the browser started using
    # this basis to price the headline - a real error in the number on
    # screen. One price per build: reuse it, do not re-ask.
    _sp_i = (snap.get("indicators") or {}).get("spot") or {}
    _tc = _sp_i.get("token_check")
    basis = round(base - float(_tc), 2) if (_tc and float(_tc) > 100) else 0.0

    # The browser cannot reach Swissquote (no CORS), so it anchors on the feed it
    # can reach and applies the standing offset to that feed's own median error.
    adj_fx, adj_ga = 0.0, 0.0
    try:
        _v = float(_get("https://api.gold-api.com/price/XAU")["price"])
        if 100 < _v < 20000:
            adj_ga = round(base - _v, 2)
    except Exception:
        pass

    sess = (snap.get("indicators") or {}).get("session") or {}
    spot_i = (snap.get("indicators") or {}).get("spot") or {}
    bid, ask = spot_i.get("bid"), spot_i.get("ask")
    bidask = ("buy at $%s  /  sell at $%s" % (format(ask, ",.2f"), format(bid, ",.2f"))
              if bid and ask else "")

    cfg_js = json.dumps({"sar": sar, "inr": inr, "base": base, "oz": 31.1034768,
                         "open": bool(sess.get("open")),
                         "nextChange": sess.get("next_change_epoch") or 0,
                         "k22": 22.0 / 24.0, "basis": basis,
                         "calSar": cal_sar, "calInr": cal_inr,
                         "calSar22": cal_sar22, "calInr22": cal_inr22, "inrUnitG": 1,
                         "adjFx": adj_fx, "adjGa": adj_ga,
                         "builtAt": datetime.now(timezone.utc).strftime(
                             "%H:%M UTC")})

    return ("""
<div id="lvBox" style="border:1px solid #e3e3e3;border-left:4px solid #c9a227;border-radius:8px;
     padding:14px 16px;margin:0 0 22px;background:#fffdf7">
  <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:10px">
    <div>
      <div style="font-size:10.5px;letter-spacing:1.8px;color:#8a7a3a;font-weight:700">
        <span id="lvDot" style="display:inline-block;width:7px;height:7px;border-radius:50%;
              background:#2f9e44;margin-right:6px"></span><span id="lvBadge">BADGETXT_JS</span>
      </div>
      <div style="font-size:30px;font-weight:800;color:#1a1a1a;line-height:1.15;
           font-family:ui-monospace,Menlo,monospace" id="lvPrice">$LVPRICE_JS</div>
      <div style="font-size:12.5px;margin-top:2px" id="lvChg">LVCHG_JS</div>
    </div>
    <div style="text-align:right;font-size:12.5px;color:#555;line-height:1.7">
      <div id="lvShopHead" style="display:SHOWSHOP_JS;font-size:10px;letter-spacing:1.2px;
           color:#8a7a3a;font-weight:700">SHOP_NAME_JS &mdash; WHAT YOU PAY</div>
      <div id="lvShop" style="display:SHOWSHOP_JS;line-height:1.6">
        <b>SHOP24_JS</b> <span style="color:#777">SAR / gram 24k</span><br>
        <b>SHOP22_JS</b> <span style="color:#777">SAR / gram 22k</span>
      </div>
      <div id="lvMetalHead" style="display:SHOWCLOSED_JS;font-size:10px;letter-spacing:1.2px;
           color:#9aa0a6;font-weight:700;margin-top:7px">METAL ONLY, FRIDAY&rsquo;S CLOSE</div>
      <div id="lvMetal" style="display:SHOWCLOSED_JS;line-height:1.6">
        <b>PREFILL_SAR</b> <span style="color:#777">SAR / gram 24k</span><br>
        <b>PREFILL_SAR22</b> <span style="color:#777">SAR / gram 22k</span>
      </div>
      <div id="lvLiveHead" style="display:SHOWCLOSED_JS;font-size:10px;letter-spacing:1.2px;
           color:#2f9e44;font-weight:700;margin-top:7px">LIVE MARKET IMPLIES</div>
      <div><b id="lvSar">LIVE24_JS</b> <span style="color:#777">SAR / gram 24k</span></div>
      <div><b id="lvSar22">LIVE22_JS</b> <span style="color:#777">SAR / gram 22k</span></div>
      <div style="height:6px"></div>
      <div><b id="lvInr">LIVEINR_JS</b> <span style="color:#777">INR / gram 24k</span></div>
      <div><b id="lvInr22">LIVEINR22_JS</b> <span style="color:#777">INR / gram 22k</span></div>
      <div style="color:#999;font-size:11px;margin-top:3px" id="lvTime"></div>
      <div style="color:#999;font-size:11px" id="lvVen"></div>
    </div>
  </div>
  <svg id="lvSpark" width="100%" height="34" viewBox="0 0 300 34" preserveAspectRatio="none"
       style="margin-top:10px;display:block"><polyline id="lvLine" fill="none"
       stroke="#c9a227" stroke-width="1.6" points=""></polyline></svg>
  <div id="lvQuote" style="color:#555;font-size:12.5px;margin-top:7px;
       font-family:ui-monospace,Menlo,monospace">BIDASK</div>
  <div style="color:#888;font-size:11.5px;margin-top:6px" id="lvNote">
    Priced off the median of three independent spot feeds, with movement from the 24-hour gold token market - so it keeps
    ticking at weekends when COMEX is shut. Spot feeds differ by a dollar or two between
    providers, so a search may show a figure within about 0.1% of this one.
  </div>
</div>
<script>
(function(){
  var C = CONFIG_JSON;
  var $ = function(i){ return document.getElementById(i); };
  var ticks = [], last = null;
  function f(n, d){ /* Python rounds a dead-on half to even, JS rounds it away from zero, so a value landing exactly on 337.995 printed 338.00 from the server and 337.99 in the browser. Nudge by a billionth of a unit so both sides fall the same way; it cannot move any figure a reader can see. */ n = n + (n < 0 ? -1e-9 : 1e-9); return n.toLocaleString(undefined, {minimumFractionDigits:d, maximumFractionDigits:d}); }

  function draw(){
    if (ticks.length < 2) return;
    var lo = Math.min.apply(null, ticks), hi = Math.max.apply(null, ticks);
    var span = (hi - lo) || 1, n = ticks.length;
    var pts = ticks.map(function(v, i){
      return (i * (300 / (n - 1))).toFixed(1) + ',' + (31 - ((v - lo) / span) * 28).toFixed(1);
    }).join(' ');
    $('lvLine').setAttribute('points', pts);
    $('lvLine').setAttribute('stroke', ticks[n-1] >= ticks[0] ? '#2f9e44' : '#d6336c');
  }

  function paint(p){
    $('lvPrice').textContent = '$' + f(p, 2);
    var d = p - C.base, up = d >= 0;
    $('lvChg').innerHTML = '<span style="color:' + (up ? '#2f9e44' : '#d6336c') + ';font-weight:700">'
      + (up ? '\u25b2' : '\u25bc') + ' $' + f(Math.abs(d), 2) + ' (' + (up ? '+' : '-')
      + f(Math.abs(d / C.base * 100), 2) + '%)</span> <span style="color:#888">since this page was built</span>';
    var gSar = p / C.oz * C.sar;
    $('lvSar').textContent = f(gSar * (C.calSar || 1), 2);
    $('lvSar22').textContent = f(gSar * C.k22 * (C.calSar22 || 1), 2);
    if (C.inr){
      var tInr = p / C.oz * C.inrUnitG * C.inr;
      $('lvInr').textContent = f(tInr * (C.calInr || 1), 0);
      $('lvInr22').textContent = f(tInr * C.k22 * (C.calInr22 || 1), 0);
    }

    if (window.lvHooks){ for (var hk = 0; hk < window.lvHooks.length; hk++){
      try { window.lvHooks[hk](p, {closed: false, spot: p}); } catch(e){} } }

    var cells = document.querySelectorAll('[data-lv]');
    for (var i = 0; i < cells.length; i++){
      var el = cells[i], ds = el.dataset;
      var v = p / C.oz * parseFloat(ds.g) * parseFloat(ds.pur) * parseFloat(ds.fx)
              * (1 + parseFloat(ds.prem) / 100) * parseFloat(ds.cal || 1);
      var dp = parseInt(ds.dp, 10);
      var txt = f(v, dp);
      var tgt = el.querySelector('b') || el;
      if (tgt.textContent !== txt){
        tgt.textContent = txt;
        el.style.transition = 'none';
        el.style.background = (last !== null && p > last) ? '#e8f7ec' : '#fdeaf1';
        (function(n){ setTimeout(function(){ n.style.transition = 'background 1s'; n.style.background = 'transparent'; }, 50); })(el);
      }
    }
    $('lvTime').textContent = 'updated ' + new Date().toLocaleTimeString();
    if (last !== null && p !== last){
      var c = p > last ? '#2f9e44' : '#d6336c';
      $('lvPrice').style.transition = 'none'; $('lvPrice').style.color = c;
      setTimeout(function(){ $('lvPrice').style.transition = 'color 1.2s'; $('lvPrice').style.color = '#1a1a1a'; }, 60);
    }
    last = p;
    ticks.push(p); if (ticks.length > 150) ticks.shift();
    draw();
  }

  function fail(){
    $('lvDot').style.background = '#d6336c';
    $('lvChg').innerHTML = '<span style="color:#888">live feed unreachable - the figures below are still valid</span>';
  }

  // The 24/7 token feed gives movement; the spot feed gives the correct level.
  // We hold the gap between them and re-anchor only when spot genuinely changes,
  // so the number both MOVES and matches what you see when you search.
  var basis = C.basis, spotNow = null, reanchor = false, lastMid = null;
  // The bank price and the token median taken at the same instant by the
  // same build. Their difference is the real spot-to-token basis, and it
  // is the only thing the browser needs: live token price plus basis is a
  // live bank price. Re-measuring the basis against a stale spot - which
  // is what the old re-anchor did - is what put the headline $5 out.
  var anchorSpot = null, anchorTok = null;

  function setSpot(v){
    if (v > 100 && v !== spotNow){ spotNow = v; reanchor = true; }
  }
  // How old the number on screen is, and whether anything is updating it.
  // Without this the page looks identical whether it is ticking live or
  // frozen solid - which is exactly what it looks like inside a sandboxed
  // preview with no network, and why the owner could not see any change.
  var lastGood = 0, liveEverWorked = false, snapAge = null;
  function stampLive(ok, snapAgeMin){
    if (ok){ lastGood = Date.now(); liveEverWorked = true; }
    if (typeof snapAgeMin === 'number') snapAge = snapAgeMin;
    var el = $('lvDot');
    if (el) el.style.background = ok ? '#2f9e44' : '#d6336c';
    var age = lastGood ? Math.round((Date.now() - lastGood) / 1000) : null;
    var badge = $('liveBadge');
    if (!badge) return;
    if (!liveEverWorked){
      badge.textContent = 'NOT UPDATING \u2014 showing the price from ' + C.builtAt;
      badge.style.background = '#fdecef'; badge.style.color = '#b02a37';
      badge.style.border = '1px solid #f0b6bf';
    } else if (age !== null && age < 30 && snapAge !== null && snapAge > 75){
      // The price is tracking, but the robot that refreshes everything
      // else on this page has not run. Say so - the headline being right
      // is not the same as the page being current.
      //
      // The threshold is 75 minutes, not the 15 the schedule asks for.
      // Measured over thirty scheduled runs on 30 Nov, GitHub actually
      // started them a median of 58 minutes apart and at worst 94: it
      // throttles frequent crons under load. Warning at 45 would have
      // painted this amber most of the day for normal behaviour, and a
      // warning that is always on is not a warning.
      var hh = Math.floor(snapAge / 60), mm = Math.round(snapAge % 60);
      badge.textContent = 'PRICE LIVE \u00b7 rest of the page last refreshed '
        + (hh ? hh + 'h ' + mm + 'm' : mm + 'm') + ' ago';
      badge.style.background = '#fff4e5'; badge.style.color = '#9a6b2f';
      badge.style.border = '1px solid #e8c9a0';
    } else if (age !== null && age < 30){
      badge.textContent = 'LIVE \u00b7 updated ' + age + 's ago';
      badge.style.background = '#e9f7ec'; badge.style.color = '#1d6b2b';
      badge.style.border = '1px solid #b7e2c1';
    } else {
      badge.textContent = 'PAUSED \u2014 last update ' + age + 's ago';
      badge.style.background = '#fff4e5'; badge.style.color = '#9a6b2f';
      badge.style.border = '1px solid #e8c9a0';
    }
  }

  function pullSpot(){
    // Two problems had to be solved together.
    //
    // The browser is not allowed to read the bank feed directly - that
    // server sends no cross-origin header - so the only trustworthy spot
    // price it can see is the one this site publishes itself. But that
    // snapshot is only rewritten every fifteen minutes, and gold moves in
    // between; anchoring on it alone leaves the headline a few dollars
    // behind by the end of each interval.
    //
    // gold-api can be read from the browser and updates continuously, but
    // it is coarse: it ran about $27 above the bank feed this morning. The
    // old code froze that gap at build time, and a frozen gap goes wrong
    // within minutes - that is what put the headline $5 under the market.
    //
    // The snapshot records both numbers taken at the same instant, so the
    // gap can be re-measured every time the snapshot refreshes instead of
    // once per build. Live price = published spot + (gold-api now -
    // gold-api when that spot was published). The coarse feed supplies the
    // movement, the bank feed supplies the level.
    fetch('data.json?t=' + Date.now(), {cache:'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        var sp = j && j.indicators && j.indicators.spot;
        if (!sp || !(sp.price > 100)) throw new Error('no spot in snapshot');
        C.adjGa = null;              // the published price supersedes it

        // The published price is correct but up to fifteen minutes old, so
        // the movement since it was taken has to come from somewhere the
        // browser is allowed to read. gold-api is the obvious candidate and
        // the wrong one: measured against the bank feed on 30 Nov it wandered
        // $7.38 in sixty seconds, and feeding that into the anchor put the
        // headline $5 under the market. The gold-backed tokens this page
        // already polls every five seconds drifted $0.81 over the same
        // minute - nine times steadier - and the snapshot records the token
        // median taken at the same instant as the bank price, so the two
        // line up exactly.
        var tc = parseFloat(sp.token_check);
        if (tc > 100){
          anchorSpot = parseFloat(sp.price);
          anchorTok  = tc;
        } else {
          setSpot(parseFloat(sp.price));   // no token reference this build
        }

        var mins = null;
        if (sp.asof){
          var t = Date.parse(sp.asof);
          if (!isNaN(t)) mins = (Date.now() - t) / 60000;
        }
        stampLive(true, mins);
      })
      .catch(function(){
        // Same-origin snapshot unreachable - last resort is the coarse feed
        // plus whatever offset the build recorded. Noisy, but better than a
        // price that has stopped.
        fetch('https://api.gold-api.com/price/XAU', {cache:'no-store'})
          .then(function(r){ return r.json(); })
          .then(function(g){
            if (C.adjGa !== null && parseFloat(g.price) > 100){
              setSpot(parseFloat(g.price) + C.adjGa);
              stampLive(true);
            } else { stampLive(false); }
          })
          .catch(function(){ stampLive(false); });
      });
  }

function closedText(){
    var secs = C.nextChange - Math.floor(Date.now()/1000);
    if (secs < 0) return '';
    var h = Math.floor(secs/3600), m = Math.floor((secs%3600)/60);
    return 'Gold trading reopens in ' + h + 'h ' + m + 'm.';
  }

  // Three independent 24-hour venues, median of whatever answers. One venue
  // going down must never take the page down, and must never move the price.
  function kr(j){ var t = j.result[Object.keys(j.result)[0]];
                  return (parseFloat(t.b[0]) + parseFloat(t.a[0])) / 2; }
  var VENUES = [
    ['https://api.kraken.com/0/public/Ticker?pair=PAXGUSD', kr],
    ['https://api.kraken.com/0/public/Ticker?pair=XAUTUSD', kr],
    ['https://www.okx.com/api/v5/market/ticker?instId=PAXG-USDT',
     function(j){ return parseFloat(j.data[0].last); }]
  ];

  function pull(){
    Promise.all(VENUES.map(function(v){
      return fetch(v[0], {cache:'no-store'})
        .then(function(r){ return r.json(); })
        .then(function(j){ var x = v[1](j); return (x > 100 && x < 20000) ? x : null; })
        .catch(function(){ return null; });
    })).then(function(vals){
      var ok = vals.filter(function(x){ return x !== null; }).sort(function(a,b){ return a - b; });
      if (!ok.length){ fail(); return; }
      var n = ok.length, mid = n % 2 ? ok[(n - 1) / 2] : (ok[n / 2 - 1] + ok[n / 2]) / 2;
      lastMid = mid;
      $('lvDot').style.background = '#2f9e44';
      if ($('lvVen')) $('lvVen').textContent = n + ' of 3 venues agreeing';
      if (C.open){
        if (anchorSpot && anchorTok && Math.abs(anchorSpot - anchorTok) / anchorSpot < 0.02){
          basis = anchorSpot - anchorTok;
        } else if (reanchor && spotNow){
          basis = spotNow - mid; reanchor = false;
        }
        paint(mid + basis);
      } else {
        paintToken(mid);
        // The weekend path has to stamp the badge too. stampLive used to be
        // reachable only from pullSpot, which only runs while the market is
        // open - so from Friday night to Monday morning the badge sat on
        // "checking for live prices" for ever, which is the exact
        // can't-tell-if-it-is-alive problem it was added to solve.
        stampLive(true);
      }
    }).catch(fail);
  }
  function paintToken(p){
    $('lvPrice').textContent = '$' + f(p, 2);
    var d = p - C.base;
    $('lvChg').innerHTML = '<span style="color:' + (d >= 0 ? '#2f9e44' : '#d6336c')
      + ';font-weight:700">' + (d >= 0 ? '\u25b2' : '\u25bc') + ' $' + f(Math.abs(d), 2)
      + '</span> <span style="color:#888">vs Friday\u2019s close of $' + f(C.base, 2)
      + ' \u00b7 ' + closedText() + '</span>';
    $('lvSar').textContent   = f(p / C.oz * C.sar * (C.calSar || 1), 2);
    $('lvSar22').textContent = f(p / C.oz * C.sar * C.k22 * (C.calSar22 || 1), 2);
    if (C.inr){
      $('lvInr').textContent   = f(p / C.oz * C.inrUnitG * C.inr * (C.calInr || 1), 0);
      $('lvInr22').textContent = f(p / C.oz * C.inrUnitG * C.inr * C.k22 * (C.calInr22 || 1), 0);
    }
    $('lvTime').textContent = 'updated ' + new Date().toLocaleTimeString();
    // Fan out to the rest of the page exactly as paint() does, flagging that the
    // bank market is shut: the headline follows the live token price, while
    // anything that answers "what would I pay / get" stays on Friday's close.
    if (window.lvHooks){ for (var hk = 0; hk < window.lvHooks.length; hk++){
      try { window.lvHooks[hk](p, {closed: true, spot: C.base}); } catch(e){} } }
    if (last !== null && p !== last){
      var c = p > last ? '#2f9e44' : '#d6336c';
      $('lvPrice').style.transition = 'none'; $('lvPrice').style.color = c;
      setTimeout(function(){ $('lvPrice').style.transition = 'color 1.2s';
                             $('lvPrice').style.color = '#1a1a1a'; }, 60);
    }
    last = p;
    ticks.push(p); if (ticks.length > 150) ticks.shift();
    draw();
  }

  pullSpot();
  pull();
  setInterval(pull, 5000);
  if (C.open){ pullSpot(); setInterval(pullSpot, 60000); }
  // Nothing has answered yet: say so rather than leaving the reassuring
  // "checking" text up for ever on a page whose scripts cannot reach out.
  setTimeout(function(){ if (!liveEverWorked) stampLive(false); }, 12000);

  if (!C.open){
    // The bank market is shut, but tokenised gold trades around the clock and
    // genuinely moves. Show that as the live number, and keep the Friday close
    // alongside it, because the Friday close is what a shop will quote today.
    // the server already rendered these correctly; nothing to toggle here
    $('lvNote').innerHTML = 'The bank market for gold is shut until <b>Sunday 22:00 UTC</b> '
      + '(Monday 01:00 in Saudi Arabia), so every price site - including the ones you would '
      + 'find by searching - is frozen on Friday\u2019s close. The number above is the gold '
      + 'token market, which trades 24 hours and is the only gold price actually moving right '
      + 'now. It runs a little under spot, so use the shop figures for a purchase today.';
  }
})();
</script>
""".replace("CONFIG_JSON", cfg_js)
             .replace("BIDASK", bidask)
             .replace("BADGETXT_JS", "LIVE NOW" if _sess_open
                      else "LIVE &middot; 24-HOUR GOLD MARKET")
             .replace("LVPRICE_JS", format(_lbase, ",.2f"))
             .replace("LVCHG_JS", _lvchg)
             .replace("SHOWSHOP_JS", "block" if (_shop_ok and not _sess_open) else "none")
             .replace("SHOWCLOSED_JS", "none" if _sess_open else "block")
             .replace("LIVE24_JS", format(_lbase / 31.1034768 * sar * cal_sar, ",.2f"))
             .replace("LIVE22_JS", format(_lbase / 31.1034768 * sar * (22.0 / 24.0) * cal_sar22, ",.2f"))
             .replace("LIVEINR22_JS", format(_lbase / 31.1034768 * (inr or 0) * (22.0 / 24.0) * cal_inr22, ",.0f"))
             .replace("LIVEINR_JS", format(_lbase / 31.1034768 * (inr or 0) * cal_inr, ",.0f"))
             .replace("SHOP_NAME_JS", e(_shop_name.upper()))
             .replace("SHOP24_JS", _shop24)
             .replace("SHOP22_JS", _shop22)
             .replace("SHOP_OK_JS", "true" if _shop_ok else "false")
             .replace("PREFILL_USD", format(base, ",.2f"))
             .replace("PREFILL_SAR22", format(base / 31.1034768 * sar * (22.0 / 24.0) * cal_sar22, ",.2f"))
             .replace("PREFILL_SAR", format(base / 31.1034768 * sar * cal_sar, ",.2f"))
             .replace("PREFILL_INR22", format(base / 31.1034768 * (inr or 0) * (22.0 / 24.0) * cal_inr22, ",.0f"))
             .replace("PREFILL_INR", format(base / 31.1034768 * (inr or 0) * cal_inr, ",.0f")))


def _spread_table(snap):
    """Show every price we can see for the same thing, side by side.

    Different gold sites disagree in the second decimal, always. Rather than
    pick one and defend it, this prints all of them - each named site, plus the
    figure worked out from live spot - and states the spread. If a reader's own
    search lands inside that band, nothing is wrong.
    """
    pub = (snap.get("indicators") or {}).get("published") or {}
    loc = snap.get("local") or {}
    inr = (snap.get("indicators") or {}).get("inretail") or {}
    out = []
    for m in (loc.get("markets") or []):
        mk = m.get("key")
        blk = pub.get(mk) or {}
        each = list(blk.get("each") or [])
        if mk == "india":
            # Indian publishers quote the DOMESTIC rate (duty + GST included),
            # which is a different quantity from the converted world price.
            for nm, vals in (inr.get("each") or {}).items():
                each.append({"source": nm,
                             "rows": {"24k": vals.get("24"), "22k": vals.get("22")}})
        rows = []
        for r in m.get("rows", []):
            if r.get("karat") not in ("24k", "22k"):
                continue
            # Two different quantities get printed here: what shops actually
            # charge locally, and the world price converted into local money.
            # In Saudi those are a fraction of a percent apart. In India the
            # gap is duty plus GST plus the local premium - 15% or more - so
            # calling it a "spread" between sources stated a disagreement that
            # does not exist and buried the real one. Keep them apart.
            vals, cells = [], []
            for src in each:
                v = (src.get("rows") or {}).get(r["karat"])
                if v:
                    v = v * (m.get("grams") or 1)
                    nm = src["source"].replace("www.", "").split("/")[0]
                    world = (mk == "india" and "livepriceofgold" in nm)
                    if not world:
                        vals.append(v)
                    cells.append((nm + (" (world price, not the shop rate)" if world else ""),
                                  v, world))
            world_v = None
            if r.get("computed"):
                world_v = r["computed"]
                cells.append(("the world price converted", r["computed"], True))
            if len([c for c in cells if not c[2]]) < 2:
                continue
            lo, hi = min(vals), max(vals)
            dp = 2 if (m.get("grams") or 1) == 1 and mk == "ksa" else 2
            inner = " &nbsp;&middot;&nbsp; ".join(
                '<span style="color:%s">%s <b style="font-family:ui-monospace,'
                'Menlo,monospace">%s</b></span>'
                % ("#999" if w else "inherit", e(n), format(v, ",.%df" % dp))
                for n, v, w in cells)
            rows.append(
                '<div style="padding:7px 0;border-bottom:1px solid #f0f0f0">'
                '<div style="font-size:12px;color:#888;letter-spacing:.3px">%s %s</div>'
                '<div style="font-size:13px;margin-top:2px">%s</div>'
                '<div style="font-size:11.5px;color:%s;margin-top:3px">'
                'the shops disagree by <b>%.3f%%</b> (%s &ndash; %s)%s</div></div>'
                % (e(m.get("label", "")), e(r["karat"]), inner,
                   "#2f9e44" if (hi / lo - 1) * 100 < 0.3 else "#e8a33d",
                   (hi / lo - 1) * 100, format(lo, ",.2f"), format(hi, ",.2f"),
                   ("" if world_v is None else _vs_world(
                       (((lo + hi) / 2.0) / world_v - 1) * 100)))
            )
        out.extend(rows)
    if not out:
        return ""
    return (
        '<div style="margin-top:16px;font-size:13px;color:#666">'
        'What each site publishes for the same gram, side by side. The '
        'percentage is how far the <b>shops</b> disagree with each other. '
        'Figures in grey are the world price converted into local money, not '
        'a shop rate &mdash; they are shown for comparison, not counted as '
        'disagreement. If the number you find sits inside the shop band, '
        'nothing is wrong.</div>'
        '<div style="margin-top:6px">%s</div>' % "".join(out)
    )


def accuracy_block(snap):
    """Show how closely the independent spot feeds agree, right now.

    Precision is not something the reader should take on faith. Three separate
    providers are queried every rebuild; this prints all three, says which were
    used, and states the spread between them in both dollars and riyals.
    """
    sp = (snap.get("indicators") or {}).get("spot") or {}
    srcs = sp.get("sources") or []
    if not srcs:
        return ""
    oz = 31.1034768
    fx = ((snap.get("local") or {}).get("fx") or {}).get("usdsar") or 3.75

    rows = []
    for q in srcs:
        ok = q.get("used")
        rows.append(
            '<tr>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee">%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace">$%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace">%s</td>'
            '<td style="padding:6px 8px;border-bottom:1px solid #eee;text-align:right;'
            'color:%s;font-size:12px">%s</td>'
            '</tr>'
            % (e(q.get("name", "")), format(q.get("price", 0), ",.2f"),
               format(q.get("price", 0) / oz * fx, ",.2f"),
               "#2f9e44" if ok else "#d6336c",
               "counted" if ok else "outvoted")
        )

    n_ok, n_tried = sp.get("n_ok", 0), sp.get("n_tried", 0)
    # 'answered' and 'counted' are different numbers: a provider that rounds
    # to whole dollars replies perfectly well, it is just excluded from the
    # median on purpose. Saying "2 of 3 answered" beside a table showing three
    # live quotes describes the wrong quantity.
    n_answered = sum(1 for _s in (sp.get("sources") or []) if _s.get("price"))
    spread_usd, spread_pct = sp.get("spread_usd", 0), sp.get("spread_pct", 0)
    spread_sar = spread_usd / oz * fx

    if n_ok >= 2 and spread_pct < 0.25:
        verdict, colour = "Feeds agree. The figure below is the middle one.", "#2f9e44"
    elif n_ok >= 2:
        verdict, colour = "Feeds disagree more than usual - treat the last decimal loosely.", "#e8a33d"
    else:
        verdict, colour = "Only one feed answered. Cross-check before you trade on it.", "#d6336c"

    check = _spread_table(snap)
    if True:
        pub = {}
    if pub:
        ksa_rows = []
        for m in ((snap.get("local") or {}).get("markets") or []):
            if m.get("key") == "ksa":
                ksa_rows = m.get("rows") or []
        lines, worst = [], 0.0
        for r in ksa_rows:
            p = pub.get(r.get("karat"))
            if not p:
                continue
            diff = (r["raw"] / p - 1) * 100
            worst = max(worst, abs(diff))
            lines.append(
                '<tr>'
                '<td style="padding:5px 8px;border-bottom:1px solid #eee">%s</td>'
                '<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right;'
                'font-family:ui-monospace,Menlo,monospace">%s</td>'
                '<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right;'
                'font-family:ui-monospace,Menlo,monospace">%s</td>'
                '<td style="padding:5px 8px;border-bottom:1px solid #eee;text-align:right;'
                'font-family:ui-monospace,Menlo,monospace;color:%s">%s%%</td>'
                '</tr>'
                % (e(r["karat"]), format(r["raw"], ",.2f"), format(p, ",.2f"),
                   "#2f9e44" if abs(diff) < 0.1 else "#e8a33d",
                   ("%+.3f" % diff) if abs(diff) > 0.0005 else "0.000")
            )
        if lines:
            check = (
                '<div style="margin-top:16px;font-size:13px;color:#666">'
                'And here is the page checking itself. Every rebuild it reads the rate table '
                'published by <b>%s</b> - a Saudi price site, the kind you would find by '
                'searching - and compares it against its own arithmetic.</div>'
                '<table style="width:100%%;border-collapse:collapse;font-size:13.5px;margin-top:8px">'
                '<tr style="text-align:left;color:#888;font-size:11.5px;letter-spacing:.4px">'
                '<th style="padding:0 8px 5px">Karat</th>'
                '<th style="padding:0 8px 5px;text-align:right">This page</th>'
                '<th style="padding:0 8px 5px;text-align:right">Published locally</th>'
                '<th style="padding:0 8px 5px;text-align:right">Gap</th></tr>%s</table>'
                '<div style="margin-top:8px;font-size:12.5px;color:%s">%s</div>'
                % (e(pub.get("source", "a Saudi price site")), "".join(lines),
                   "#2f9e44" if worst < 0.1 else "#e8a33d",
                   ("Largest gap <b>%.3f%%</b>. These are the same number." % worst) if worst < 0.1
                   else ("Largest gap <b>%.3f%%</b> - wider than usual today." % worst))
            )

    return (
        '<h2 style="font-size:19px;margin:26px 0 4px">How accurate is this right now</h2>'
        '<div style="color:#666;font-size:13px;margin:0 0 10px">'
        'Three independent providers are asked for the gold price every single rebuild. '
        'If one rounds its number or freezes at a weekend value, it gets outvoted by the '
        'other two instead of being believed.</div>'
        '<table style="width:100%%;border-collapse:collapse;font-size:13.5px">'
        '<tr style="text-align:left;color:#888;font-size:11.5px;letter-spacing:.4px">'
        '<th style="padding:0 8px 5px">Provider</th>'
        '<th style="padding:0 8px 5px;text-align:right">USD / ounce</th>'
        '<th style="padding:0 8px 5px;text-align:right">SAR / gram 24k</th>'
        '<th style="padding:0 8px 5px;text-align:right">&nbsp;</th></tr>'
        '%s</table>'
        '<div style="margin-top:10px;padding:10px 12px;border-left:3px solid %s;'
        'background:#fafafa;border-radius:0 6px 6px 0;font-size:13px">'
        '<b style="color:%s">%s</b><br>'
        '<span style="color:#666">%s of %s providers answered; <b>%s</b> counted '
        'toward the price &middot; widest gap among those counted '
        '<b>$%s</b> an ounce = <b>%s halalas</b> a gram &middot; that is <b>%s%%</b>. '
        'A dealer&rsquo;s own margin is many times larger than this.</span></div>'
        % ("".join(rows), colour, colour, verdict, n_answered, n_tried, n_ok,
           format(spread_usd, ",.2f"), format(spread_sar * 100, ",.0f"),
           format(spread_pct, ".3f"))
        + check
    )


# What the page promises to carry. Kept beside the renderer so the banner
# and the self-test cannot drift apart about what "missing" means.
EXPECTED_FEEDS = {
    "spot":      ["Spot gold"],
    "gold":      ["Gold futures"],
    "brent":     ["Brent crude"],
    "dxy":       ["US dollar index"],
    "silver":    ["Silver"],
    "ndx":       ["Nasdaq 100"],
    "gld":       ["GLD gold ETF"],
    "gldt":      ["Gold held by the GLD trust"],
    "orcl":      ["Oracle share price"],
    "nvda":      ["Nvidia share price"],
    "retail":    ["Sona Gold shop rates", "Shop counter rate, 24k"],
    "published": ["Saudi 24k published rates"],
    "spotsess":  ["Gold move, last full session"],
    "inretail":  ["India market rate"],
    "fedodds":   ["Dec FOMC hike odds"],
}


def missing_block(snap):
    """Say out loud when a source did not answer.

    The build used to refuse to publish at all if any one of these was
    absent, which meant a shop's website being down for an hour froze the
    whole page - the owner would read a day-old gold price with nothing
    telling him it was old. Publishing without it is better, but only if
    the gap is stated. Silence was the original bug.
    """
    ind = (snap or {}).get("indicators") or {}
    gone = []
    for key, name in EXPECTED_FEEDS.items():
        v = ind.get(key)
        if not v or (isinstance(v, dict) and not any(
                v.get(f) is not None
                for f in ("price", "value", "rates", "karats", "session_pct",
                          "ksa", "india"))):
            gone.extend(name)
    if not gone:
        return ""
    return (
        '<div style="border:1px solid #e8c9a0;background:#fff8ef;'
        'border-radius:8px;padding:11px 14px;margin:0 0 16px">'
        '<div style="font-size:11px;letter-spacing:.9px;text-transform:uppercase;'
        'color:#9a6b2f;font-weight:700;margin-bottom:3px">'
        'Could not reach %d source%s this time</div>'
        '<div style="font-size:13px;color:#555;line-height:1.5">'
        '%s did not answer when this page was built, so %s. '
        'Everything else on the page is current. '
        'It will try again within the hour.</div></div>'
        % (len(gone), "" if len(gone) == 1 else "s",
           e(", ".join(gone)),
           "that figure is missing below" if len(gone) == 1
           else "those figures are missing below"))


def staleness_block(snap):
    """Warn the reader if the robot has stopped refreshing this page.

    A static page cannot tell you it is stale - it just sits there looking
    confident. This compares the build time against the clock in the reader's
    own browser and says so plainly once the page is more than three hours old.
    """
    built = int(time.time())
    html = """
<div id="stale" style="display:none;border:1px solid #f1c0c7;background:#fff5f6;border-radius:8px;
     padding:11px 14px;margin:0 0 16px;font-size:13.5px;color:#9b2c3a"></div>
<script>
(function(){
  var built = BUILT_EPOCH * 1000;
  function check(){
    var hrs = (Date.now() - built) / 3600000;
    var el = document.getElementById('stale');
    if (hrs > 3){
      el.style.display = 'block';
      el.innerHTML = '<b>This page has not refreshed for ' + hrs.toFixed(1) + ' hours.</b><br>'
        + 'The hourly robot may be stuck. The live price box above is still correct because your '
        + 'browser fetches that itself, but the analysis below is going stale.';
    } else { el.style.display = 'none'; }
  }
  check(); setInterval(check, 60000);
})();
</script>
"""
    return html.replace("BUILT_EPOCH", str(built))


def position_block(snap, cfg):
    """What the reader's own gold is worth today, in riyals, live.

    Abstract dollar-per-ounce moves mean nothing to someone holding grams. This
    turns the plan's first tranche into: this is what you paid, this is what it
    is worth now, this is the difference.
    """
    plan = (cfg.get("plan") or {})
    done = [t for t in (plan.get("tranches") or []) if t.get("status") == "done" and t.get("price")]
    if not done:
        return ""
    t = done[0]
    entry = float(t["price"])
    fx = ((snap.get("local") or {}).get("fx") or {}).get("usdsar") or 3.75
    oz = 31.1034768
    entry_sar = entry / oz * fx

    html = """
<h2 style="font-size:19px;margin:26px 0 4px">What your gold is worth today
  <span style="font-size:10.5px;letter-spacing:1.5px;color:BADGE_COL;font-weight:700;
        vertical-align:middle">&#9679; BADGE_TXT</span></h2>
<div style="color:#666;font-size:13px;margin:0 0 10px">
  You bought your first third on ENTRY_WHEN at about $ENTRY_USD an ounce, which was
  <b>ENTRY_SAR riyals a gram</b> for 24k. Type in how many grams you actually bought and this
  works out the rest by itself.</div>
<div style="border:1px solid #e3e3e3;border-radius:8px;padding:14px 16px;background:#fafafa">
  <label style="font-size:13px;color:#555">Grams of 24k you hold
    <input id="pgGrams" type="number" value="100" min="0" step="1"
       style="width:92px;margin-left:8px;padding:5px 7px;border:1px solid #ccc;border-radius:5px;
              font-size:14px;font-family:ui-monospace,Menlo,monospace">
  </label>
  <table style="width:100%;border-collapse:collapse;font-size:14px;margin-top:12px">
    <tr><td style="padding:5px 0;color:#555">What you paid</td>
        <td id="pgCost" style="padding:5px 0;text-align:right;
            font-family:ui-monospace,Menlo,monospace">&mdash;</td></tr>
    <tr><td style="padding:5px 0;color:#555">What it is worth now</td>
        <td id="pgNow" style="padding:5px 0;text-align:right;
            font-family:ui-monospace,Menlo,monospace">&mdash;</td></tr>
    <tr><td style="padding:7px 0;border-top:1px solid #ddd"><b>Difference</b></td>
        <td id="pgPnl" style="padding:7px 0;border-top:1px solid #ddd;text-align:right;
            font-family:ui-monospace,Menlo,monospace;font-weight:700">&mdash;</td></tr>
  </table>
  <div style="color:#888;font-size:12px;margin-top:8px">
    Metal value only, at the benchmark price. It ignores what the dealer charged you on top,
    which you do not get back when you sell.</div>
</div>
<script>
(function(){
  var ENTRY = ENTRY_SAR_JS, oz = 31.1034768, fx = FX_JS;
  window.lvHooks = window.lvHooks || [];
  function f(n,d){ /* Python rounds a dead-on half to even, JS rounds it away from zero, so a value landing exactly on 337.995 printed 338.00 from the server and 337.99 in the browser. Nudge by a billionth of a unit so both sides fall the same way; it cannot move any figure a reader can see. */ n = n + (n < 0 ? -1e-9 : 1e-9); return n.toLocaleString(undefined, {minimumFractionDigits:d, maximumFractionDigits:d}); }
  var lastP = null;
  function upd(p, m){
    // What your gold is worth is what a shop would pay, so when the bank market
    // is shut this stays on Friday's close rather than the token price.
    if (m && m.closed) p = m.spot;
    lastP = p;
    var g = parseFloat(document.getElementById('pgGrams').value);
    if (!(g >= 0)) g = 0;
    var cost = ENTRY * g, now = p / oz * fx * g, d = now - cost;
    document.getElementById('pgCost').textContent = f(cost,2) + ' SAR';
    document.getElementById('pgNow').textContent  = f(now,2) + ' SAR';
    var el = document.getElementById('pgPnl');
    el.style.color = d >= 0 ? '#2f9e44' : '#d6336c';
    el.textContent = (d >= 0 ? '+' : '-') + f(Math.abs(d),2) + ' SAR  ('
                   + (d >= 0 ? '+' : '-') + f(Math.abs(cost ? d/cost*100 : 0),2) + '%)';
  }
  window.lvHooks.push(upd);
  document.getElementById('pgGrams').addEventListener('input', function(){ if (lastP) upd(lastP); });
})();
</script>
"""
    _open = bool(((snap.get("indicators") or {}).get("session") or {}).get("open"))
    html = (html.replace("BADGE_COL", "#2f9e44" if _open else "#9aa0a6")
                .replace("BADGE_TXT", "LIVE" if _open else "FRIDAY&rsquo;S CLOSE"))
    return (html.replace("ENTRY_WHEN", e(str(t.get("when", "your entry"))))
                .replace("ENTRY_USD", format(entry, ",.0f"))
                .replace("ENTRY_SAR_JS", repr(entry_sar))
                .replace("ENTRY_SAR", format(entry_sar, ",.2f"))
                .replace("FX_JS", repr(float(fx))))


def retail_block(snap):
    """What a real Eastern Province counter is charging today.

    Benchmark sites publish the metal value. A shop charges metal plus making.
    This is the gap, per karat, from a retailer the owner actually uses.
    """
    r = (snap.get("indicators") or {}).get("retail") or {}
    rates = r.get("rates") or {}
    if not rates:
        return ""
    prem = r.get("premium_pct") or {}
    spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")

    # Read the metal value out of the local price table rather than recomputing
    # it, so the same quantity can never appear twice with two different values.
    metal_of = {}
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") == "ksa":
            for rr in mk.get("rows") or []:
                metal_of[str(rr.get("karat", "")).rstrip("k")] = rr.get("raw")

    rows = []
    for k in ("24", "22", "21", "18"):
        if k not in rates:
            continue
        metal = metal_of.get(k)
        if metal is None and spot:
            metal = spot / 31.1034768 * 3.75 * (int(k) / 24.0)
        p = ((rates[k] / metal - 1) * 100) if metal else prem.get(k)
        col = "#2f9e44" if (p is not None and p <= 3) else (
            "#e8a33d" if (p is not None and p <= 6) else "#d6336c")
        rows.append(
            '<tr>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee"><b>%sk</b></td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace;font-weight:700">%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace;color:#777">%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-weight:700;color:%s">%s</td>'
            '</tr>' % (
                k, format(rates[k], ",.2f"),
                format(metal, ",.2f") if metal else "-",
                col, ("%+.2f%%" % p) if p is not None else "-"))

    stamp = r.get("their_stamp")
    sil = r.get("silver")
    return (
        '<h2 style="font-size:19px;margin:26px 0 4px">What your shop is charging today</h2>'
        '<div style="color:#777;font-size:12.5px;margin-bottom:10px">'
        '<a href="%s" style="color:#1a1a1a">%s</a> &mdash; %s. Read straight off their '
        'counter rate, not estimated. Their own stamp: <b>%s</b>.</div>'
        '<table style="width:100%%;border-collapse:collapse;font-size:13px">'
        '<tr style="text-align:left;color:#888;font-size:11px;text-transform:uppercase;'
        'letter-spacing:.5px">'
        '<th style="padding:4px 8px">Karat</th>'
        '<th style="padding:4px 8px;text-align:right">Shop, SAR/g</th>'
        '<th style="padding:4px 8px;text-align:right">Metal value</th>'
        '<th style="padding:4px 8px;text-align:right">Making charge</th></tr>'
        '%s</table>'
        '<div style="color:#777;font-size:12px;margin-top:8px;line-height:1.6">'
        'The last column is what you pay <i>above</i> the gold itself. Under 3%% is good '
        'for the Gulf; 24k carries a wider margin here than 22k, so if you are buying to '
        '<b>invest</b> rather than to wear, ask for the price on a <b>999 bar or coin</b> '
        '&mdash; that is usually quoted closer to the metal than the 24k counter rate.%s</div>'
        % (r.get("url", "#"), r.get("name", "Local retailer"),
           r.get("cities", ""), stamp or "not shown", "".join(rows),
           (' Their 925 silver is %s SAR/g.' % format(sil, ",.2f")) if sil else ""))



def breakeven_block(snap):
    """How far gold has to rise before a buyer gets their money back.

    A shop sells at metal plus making, and buys back at metal. That gap is a
    real loss the moment you walk out, and almost nobody is shown it. Here it
    is as one number per karat: the world price gold must reach before today's
    purchase is worth what was paid for it.
    """
    r = (snap.get("indicators") or {}).get("retail") or {}
    rates = r.get("rates") or {}
    spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")
    if not rates or not spot:
        return ""

    metal_of, fx = {}, 3.75
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") == "ksa":
            fx = mk.get("fx_rate") or 3.75
            for rr in (mk.get("rows") or []):
                metal_of[str(rr.get("karat", "")).rstrip("k")] = rr.get("raw")

    rows, best = [], None
    for k in ("24", "22", "21", "18"):
        if k not in rates or not metal_of.get(k):
            continue
        shop, metal = float(rates[k]), float(metal_of[k])
        gap = (shop / metal - 1) * 100.0
        need = spot * (shop / metal)              # world price that closes the gap
        rise = (need / spot - 1) * 100.0
        if best is None or gap < best[1]:
            best = (k, gap)
        col = "#2f9e44" if gap <= 2.5 else ("#e8a33d" if gap <= 4 else "#d6336c")
        rows.append(
            '<tr>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee"><b>%sk</b></td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace">%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace">%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-weight:700;color:%s">%s%%</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'font-family:ui-monospace,Menlo,monospace;font-weight:700">%s</td>'
            '<td style="padding:7px 8px;border-bottom:1px solid #eee;text-align:right;'
            'color:#777">+%s%%</td>'
            '</tr>'
            % (e(k), format(shop, ",.2f"), format(metal, ",.2f"),
               col, format(gap, ".2f"), money(need), format(rise, ".1f")))

    if not rows:
        return ""

    tip = ""
    if best:
        tip = ('<div style="background:#fffbe6;border:1px solid #f0e2a8;border-radius:8px;'
               'padding:11px 14px;font-size:13.5px;margin-bottom:10px">'
               'Of the karats on sale, <b>%sk loses you the least</b> &mdash; %s%% between '
               'buying and selling. A 999 bar or coin is normally the smallest gap of all, '
               'which is why it is the better way to hold gold as savings rather than as '
               'something to wear.</div>' % (e(best[0]), format(best[1], ".2f")))

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">If you sold it straight back</h2>'
        '<div style="color:#666;font-size:13px;margin-bottom:10px">'
        'A shop sells at metal plus a making charge and buys back at metal. '
        'So the day you buy, you are already behind by the making charge. '
        'This is how far the world gold price has to climb before you are level '
        'again &mdash; assuming the shop buys back at the full metal value, which '
        'is the best case. Many pay less.</div>'
        '%s'
        '<table style="width:100%%;border-collapse:collapse;font-size:14px;'
        'margin-bottom:8px">'
        '<tr style="background:#faf7ec">'
        '<th style="text-align:left;padding:5px 8px;font-size:11px;color:#8a7a3a;'
        'text-transform:uppercase;letter-spacing:.8px">Karat</th>'
        '<th style="text-align:right;padding:5px 8px;font-size:11px;color:#8a7a3a;'
        'text-transform:uppercase;letter-spacing:.8px">You pay</th>'
        '<th style="text-align:right;padding:5px 8px;font-size:11px;color:#8a7a3a;'
        'text-transform:uppercase;letter-spacing:.8px">Metal worth</th>'
        '<th style="text-align:right;padding:5px 8px;font-size:11px;color:#8a7a3a;'
        'text-transform:uppercase;letter-spacing:.8px">You are down</th>'
        '<th style="text-align:right;padding:5px 8px;font-size:11px;color:#8a7a3a;'
        'text-transform:uppercase;letter-spacing:.8px">Level again at</th>'
        '<th style="text-align:right;padding:5px 8px;font-size:11px;color:#8a7a3a;'
        'text-transform:uppercase;letter-spacing:.8px">Rise needed</th>'
        '</tr>%s</table>'
        '<div style="color:#888;font-size:12px;margin-bottom:30px">'
        'SAR per gram at %s. "Level again at" is the world price in dollars per ounce. '
        'Saudi VAT: investment bars and coins of 99.5%%+ purity are zero-rated, '
        'jewellery is not.</div>'
        % (tip, "".join(rows), e(r.get("name", "the shop")))
    )



def zakat_block(snap):
    """Zakat on gold, worked out at today's price.

    A Saudi saver holding gold almost certainly needs this number once a year,
    and it is pure arithmetic on a price this page already knows. Two inputs,
    nothing stored, nothing sent anywhere. The figures used are the ones in
    common use - 85 grams of pure gold as the nisab, 2.5% over a lunar year -
    and the page says plainly where scholars differ instead of pretending the
    question is settled.
    """
    spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")
    if not spot:
        return ""
    fx = 3.75
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") == "ksa":
            fx = mk.get("fx_rate") or 3.75
    # Use the SAME 24k metal value the tables above print. Saudi rates come
    # from published counter tables when two sites agree, so the displayed
    # figure is that published median, not the raw spot conversion. Working
    # zakat off the raw conversion put a different gram price under this
    # heading than the one printed three sections higher.
    g24 = spot / 31.1034768 * fx
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") != "ksa":
            continue
        for rr in (mk.get("rows") or []):
            if str(rr.get("karat", "")).startswith("24") and rr.get("raw"):
                g24 = float(rr["raw"])
                break
    # hand the browser the same calibration the other live cells use, so the
    # box cannot drift away from the tables as the price ticks
    _raw24 = spot / 31.1034768 * fx
    _zkcal = (g24 / _raw24) if _raw24 else 1.0
    nisab_sar = g24 * 85.0

    # Work the default case out here as well, so the box says something true
    # before any JavaScript runs. The script replaces this the moment the page
    # loads; with scripts blocked it stays, and it stays correct.
    _pure = 100.0 * (22.0 / 24.0)
    _val = _pure * g24
    _due = _val * 0.025
    _zk_default = (
        '<div style="font-size:12px;color:#8a7a3a;font-weight:700;letter-spacing:.6px;'
        'text-transform:uppercase;margin-bottom:3px">Example &mdash; 100 g of 22k</div>'
        '<div style="font-size:13px;color:#555">That would be <b>%s grams of pure gold</b>, '
        'worth <b>%s SAR</b> at the moment.</div>'
        '<div style="margin-top:6px;font-size:13px;color:#555">That is over the nisab, '
        'so zakat would apply if it had been held a full lunar year.</div>'
        '<div style="margin-top:4px;font-size:26px;font-weight:800;color:#8a7a3a">%s SAR'
        '<span style="font-size:14px;font-weight:600;color:#777"> due</span></div>'
        '<div style="font-size:13px;color:#777;margin-top:2px">Equal to about %s grams '
        'of 24k gold, if you would rather pay in metal.</div>'
        % (format(_pure, ",.1f"), format(_val, ",.0f"), format(_due, ",.0f"),
           format(_due / g24, ",.1f"))
    )

    return (
        '<h2 style="font-size:19px;margin:0 0 4px">Zakat on gold</h2>'
        '<div style="color:#666;font-size:13px;margin-bottom:10px">'
        'Worked out at today&rsquo;s price. Nothing you type here is saved or sent '
        'anywhere &mdash; it is all done inside your own phone.</div>'
        '<div style="border:1px solid #e3e3e3;border-radius:8px;padding:14px 16px;'
        'background:#fff;margin-bottom:8px">'
        '<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end">'
        '<label style="font-size:13px;color:#555">How many grams do you own?<br>'
        '<input id="zkG" type="number" inputmode="decimal" step="any" min="0" value="" placeholder="e.g. 100" '
        'style="margin-top:4px;padding:8px 10px;font-size:16px;width:130px;'
        'border:1px solid #ccc;border-radius:6px"></label>'
        '<label style="font-size:13px;color:#555">What karat?<br>'
        '<select id="zkK" style="margin-top:4px;padding:8px 10px;font-size:16px;'
        'border:1px solid #ccc;border-radius:6px">'
        '<option value="24">24k</option><option value="22" selected>22k</option>'
        '<option value="21">21k</option><option value="18">18k</option></select></label>'
        '</div>'
        '<div id="zkOut" style="margin-top:12px">%s</div>'
        '<div style="margin-top:11px;padding-top:10px;border-top:1px solid #eee;'
        'color:#777;font-size:12.5px;line-height:1.55">'
        'Based on the figures in common use: zakat becomes due once your gold reaches '
        '<b>85 grams of pure gold</b> (the nisab) and you have held it for a full '
        'lunar year, and the rate is <b>2.5%%</b> of its value. Today that threshold '
        'is worth about <b>%s SAR</b>. '
        'Scholars differ on jewellery that is genuinely worn day to day &mdash; some '
        'hold that no zakat is due on it, others that it is. This page cannot settle '
        'that for you; it only does the arithmetic. Ask someone qualified about your '
        'own situation, and remember the year is counted on the Hijri calendar, which '
        'is about 11 days shorter than the one on your phone.</div>'
        '</div>'
        '<div style="color:#888;font-size:12px;margin-bottom:30px">'
        'Updates with the gold price, like the rest of the page.</div>'
        '<script>'
        '(function(){'
        'var oz=31.1034768, fx=%s, live=null, ZKCAL=%s;'
        'window.lvHooks = window.lvHooks || [];'
        'function $(i){ return document.getElementById(i); }'
        'function f(n,d){ n = n + (n < 0 ? -1e-9 : 1e-9);'
        ' return n.toLocaleString(undefined,'
        '{minimumFractionDigits:d,maximumFractionDigits:d}); }'
        'function calc(){'
        'var out=$("zkOut"); if(!out) return;'
        'var g=parseFloat($("zkG").value), k=parseFloat($("zkK").value);'
        'if(!live){ out.innerHTML=\'<span style="color:#888">waiting for the live price&hellip;</span>\'; return; }'
        'if(!(g>0)){ out.innerHTML=\'<span style="color:#888">Enter how many grams you own.</span>\'; return; }'
        'var pur=k/24, pure=g*pur, per24=live/oz*fx*ZKCAL, val=pure*per24, due=val*0.025;'
        'var meets=pure>=85;'
        'var col=meets?"#8a7a3a":"#2f9e44";'
        'out.innerHTML='
        '\'<div style="font-size:13px;color:#555">That is <b>\'+f(pure,1)+\' grams of pure gold</b>, \''
        '+\'worth <b>\'+f(val,0)+\' SAR</b> at the moment.</div>\''
        '+(meets'
        '?\'<div style="margin-top:6px;font-size:13px;color:#555">You are over the nisab, so zakat applies \''
        '+\'if you have held it a full lunar year.</div>\''
        '+\'<div style="margin-top:4px;font-size:26px;font-weight:800;color:\'+col+\'">\''
        '+f(due,0)+\' SAR<span style="font-size:14px;font-weight:600;color:#777"> due</span></div>\''
        '+\'<div style="font-size:13px;color:#777;margin-top:2px">Equal to about \''
        '+f(due/per24,1)+\' grams of 24k gold, if you would rather pay in metal.</div>\''
        ':\'<div style="margin-top:6px;padding:8px 10px;border-left:3px solid \'+col'
        '+\';background:#fff;border-radius:0 5px 5px 0;font-size:13.5px">Below the nisab \''
        '+\'on gold alone &mdash; you hold \'+f(pure,1)+\'g of pure gold against a threshold of 85g. \''
        '+\'No zakat is due on this gold by itself, though it still counts towards your \''
        '+\'overall wealth if you hold cash or silver as well.</div>\');'
        '}'
        'window.lvHooks.push(function(p,m){ live=(m&&m.closed)?m.spot:p; calc(); });'
        'var a=$("zkG"), b=$("zkK");'
        'if(a) a.addEventListener("input",calc);'
        'if(b) b.addEventListener("change",calc);'
        '})();'
        '</script>'
        % (_zk_default, format(nisab_sar, ",.0f"), repr(round(fx, 10)),
           repr(round(_zkcal, 10)))
    )


def dealer_block(snap):
    """Check a shop's quote against the live benchmark, standing in the shop.

    This is the one number a physical buyer actually needs and can never work
    out on the spot: how much over the metal is this dealer charging me.
    """
    fx = ((snap.get("local") or {}).get("fx") or {}).get("usdsar") or 3.75
    html = """
<h2 style="font-size:19px;margin:26px 0 4px">Is the dealer&rsquo;s price fair?</h2>
<div style="color:#666;font-size:13px;margin:0 0 10px">
  In the shop, type in the price per gram they just quoted you and pick the karat.
  This tells you how much over the metal you are being asked to pay, against the live
  price this second.</div>
<div style="border:1px solid #e3e3e3;border-radius:8px;padding:14px 16px;background:#fafafa">
  <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
    <label style="font-size:13px;color:#555">Quoted SAR per gram
      <input id="dqPrice" type="number" value="" placeholder="e.g. 455" min="0" step="0.01"
        style="width:110px;margin-left:8px;padding:6px 8px;border:1px solid #ccc;border-radius:5px;
               font-size:15px;font-family:ui-monospace,Menlo,monospace"></label>
    <label style="font-size:13px;color:#555">Karat
      <select id="dqKarat" style="margin-left:6px;padding:6px 8px;border:1px solid #ccc;
              border-radius:5px;font-size:14px">
        <option value="24">24k</option><option value="22" selected>22k</option>
        <option value="21">21k</option><option value="18">18k</option></select></label>
  </div>
  <div id="dqOut" style="margin-top:12px;font-size:14px;color:#888">
    Enter a price to check it.</div>
</div>
<script>
(function(){
  var oz = 31.1034768, fx = FX_JS, live = null;
  var SHOP = SHOP_JS;   // today's counter rate per karat at the owner's retailer
  window.lvHooks = window.lvHooks || [];
  function f(n,d){ return n.toLocaleString(undefined,{minimumFractionDigits:d,maximumFractionDigits:d}); }
  function calc(){
    var out = document.getElementById('dqOut');
    var q = parseFloat(document.getElementById('dqPrice').value);
    var k = parseFloat(document.getElementById('dqKarat').value);
    if (!live){ out.innerHTML = '<span style="color:#888">waiting for the live price&hellip;</span>'; return; }
    if (!(q > 0)){
      var hint = SHOP[String(k)];
      out.innerHTML = hint
        ? '<span style="color:#888">Enter a price to check it. For reference your shop is '
          + 'asking <b>' + f(hint, 2) + '</b> SAR/g for ' + k + 'k today.</span>'
        : '<span style="color:#888">Enter a price to check it.</span>';
      return;
    }
    var bench = live / oz * fx * (k / 24);
    var prem = (q / bench - 1) * 100;
    var verdict, colour;
    if (prem < 0)       { verdict = 'Below the metal price. Check the karat and the weight carefully.'; colour = '#e8a33d'; }
    else if (prem <= 3) { verdict = 'Good. This is about as close to the metal as retail gets.'; colour = '#2f9e44'; }
    else if (prem <= 6) { verdict = 'Fair for a small bar or coin. Worth asking for a little off.'; colour = '#2f9e44'; }
    else if (prem <= 12){ verdict = 'High. Normal for jewellery, too much for a plain bar. Haggle or walk.'; colour = '#e8a33d'; }
    else                { verdict = 'Very high. You are paying mostly for making charges, not gold.'; colour = '#d6336c'; }
    out.innerHTML =
      '<div style="font-size:13px;color:#555">Metal is worth <b>' + f(bench,2) + ' SAR/gram</b> at ' + k + 'k right now.</div>'
      + '<div style="margin-top:4px;font-size:22px;font-weight:800;color:' + colour + '">'
      + (prem >= 0 ? '+' : '') + f(prem,1) + '% over the metal</div>'
      + '<div style="font-size:13px;color:#555;margin-top:2px">That is '
      + (prem >= 0 ? '' : 'minus ') + f(Math.abs(q - bench),2) + ' SAR a gram'
      + ' &middot; on 10 grams, ' + f(Math.abs(q - bench) * 10, 0) + ' SAR.</div>'
      + '<div style="margin-top:7px;padding:8px 10px;border-left:3px solid ' + colour
      + ';background:#fff;border-radius:0 5px 5px 0;font-size:13.5px">' + verdict + '</div>';
  }
  window.lvHooks.push(function(p, m){ live = (m && m.closed) ? m.spot : p; calc(); });
  document.getElementById('dqPrice').addEventListener('input', calc);
  document.getElementById('dqKarat').addEventListener('change', calc);
})();
</script>
"""
    shop = ((snap.get("indicators") or {}).get("retail") or {}).get("rates") or {}
    return (html.replace("FX_JS", repr(float(fx)))
                .replace("SHOP_JS", json.dumps(shop)))


def reactive_block(snap, cfg):
    """Re-decide the whole page on every tick, not once an hour.

    The live price was moving while the advice beside it stayed frozen until the
    next rebuild. Everything that depends on the price - the headline, the
    change, how far the plan is off, and above all WHAT TO DO TODAY - is worked
    out again in the browser each time the price moves, from the same thresholds
    the server uses.
    """
    # Read the SAME block the hourly emailer and the server-side banner
    # read. These were three different sources: thresholds.gold_invalidation
    # here, alerts.invalidate in the emailer, and the buy and chase levels
    # typed straight into the JavaScript as 3400 and 3750 while the config
    # said 3450. Between $3,400 and $3,450 the email said "buy" and the
    # live page said "hold".
    al = (cfg.get("alerts") or {})
    th = (cfg.get("thresholds") or {})
    inval = al.get("invalidate", th.get("gold_invalidation", 3268))
    buy2 = al.get("buy_second", 3450)
    chase = al.get("dont_chase", 3750)
    fc = (snap.get("forecast") or {}).get("expected_today")
    schg = (snap.get("indicators") or {}).get("spotchg") or {}
    open_usd = 0.0
    if schg.get("change_pct") is not None:
        spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price") or 0
        try:
            open_usd = spot / (1 + schg["change_pct"] / 100.0)
        except ZeroDivisionError:
            open_usd = 0.0

    cfg_js = json.dumps({"inval": inval, "buy2": buy2, "chase": chase,
                         "exp": fc or 0, "open": round(open_usd, 2)})
    return """
<script>
(function(){
  var C = CFG_JSON;
  window.lvHooks = window.lvHooks || [];
  function $(i){ return document.getElementById(i); }
  function f(n,d){ return n.toLocaleString(undefined,{minimumFractionDigits:d,maximumFractionDigits:d}); }

  function decide(g){
    if (g <= C.inval) return {l:'STOP BUYING', c:'#d6336c',
      t:'Gold has fallen below $' + f(C.inval,0) + '. That was the line where the whole plan was wrong. '
        + 'Do not buy more. Reassess from scratch.'};
    if (g <= C.buy2) return {l:'BUY ZONE REACHED', c:'#2f9e44',
      t:'At $' + f(g,0) + ' gold is in the zone the plan was waiting for '
        + '($' + f(C.buy2,0) + ' or below). This is where the plan says to buy.'};
    if (g < C.chase) return {l:'HOLD \u2014 NOTHING TO DO', c:'#1a1a1a',
      t:'$' + f(g,0) + ' sits inside the normal range and above the buying zone. '
        + 'The plan\\'s first buy is at $' + f(C.buy2,0) + ' or below, so there is nothing to do yet. '
        + 'The next real decision point is the Fed meeting on 9 December.'};
    return {l:"DON'T CHASE IT", c:'#e8a33d',
      t:'At $' + f(g,0) + ' gold has run above the buying zone. Do not pile in here. '
        + 'Wait for it to come back \u2014 there is always another entry.'};
  }

  var prevLabel = null;
  window.lvHooks.push(function(p, m){
    m = m || {closed: false, spot: p};
    var hp = $('heroPrice');
    if (hp) hp.textContent = '$' + f(p, 2);

    // The verdict and the plan error are judgements about SPOT. When the bank
    // market is shut, spot is Friday's close and they must not drift with the
    // token price - only the headline number moves.
    var basis = m.closed ? m.spot : p;

    if (m.closed && $('heroChg')){
      var dd = p - m.spot;
      $('heroChg').innerHTML = (dd >= 0 ? '\u25b2' : '\u25bc') + ' $' + f(Math.abs(dd), 2)
        + ' <span style="font-weight:400">vs Friday\u2019s close</span>';
      $('heroChg').style.color = dd >= 0 ? '#2f9e44' : '#d6336c';
    } else if (C.open > 0 && $('heroChg')){
      var pc = (p / C.open - 1) * 100;
      $('heroChg').textContent = (pc >= 0 ? '+' : '') + f(pc,2) + '% since midnight';
      $('heroChg').style.color = pc >= 0 ? '#2f9e44' : '#d6336c';
    }
    if (C.exp > 0 && $('heroErr')){
      var er = (basis / C.exp - 1) * 100;
      $('heroErr').textContent = (er >= 0 ? '+' : '') + f(er,2) + '%';
    }

    var d = decide(basis);
    if ($('actLabel')){
      $('actLabel').textContent = d.l; $('actLabel').style.color = d.c;
      $('actText').textContent  = d.t;
      if ($('actHead')) $('actHead').style.color = d.c;
      if (prevLabel && prevLabel !== d.l){
        var box = $('actLabel').parentNode;
        if (box && box.style){
          box.style.transition = 'none'; box.style.boxShadow = '0 0 0 3px ' + d.c;
          setTimeout(function(){ box.style.transition = 'box-shadow 1.5s'; box.style.boxShadow = 'none'; }, 60);
        }
      }
      prevLabel = d.l;
    }
  });
})();
</script>
""".replace("CFG_JSON", cfg_js)



def _slug(txt):
    out = []
    for ch in txt.lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return ("s-" + "".join(out).strip("-"))[:40]



def wrap_tables(doc):
    """Let wide tables scroll sideways on a phone instead of collapsing.

    The old rule stacked every cell on small screens while leaving the header
    row alone, which turned a six-column table into six unlabelled lines. A
    scroller keeps each column next to its heading, which is the only thing
    that makes a table readable at all.
    """
    out, i = [], 0
    for m in re.finditer(r"<table\b.*?</table>", doc, re.S):
        before = doc[max(0, m.start() - 140):m.start()]
        out.append(doc[i:m.start()])
        if "overflow-x" in before:
            out.append(m.group(0))
        else:
            out.append('<div style="overflow-x:auto;-webkit-overflow-scrolling:touch">'
                       + m.group(0) + '</div>')
        i = m.end()
    out.append(doc[i:])
    return "".join(out)


def add_nav(doc):
    """Give every section an anchor and build a jump menu from the real headings.

    Generated from the finished page rather than written by hand, so a new
    section appears in the menu automatically and the menu can never list
    something that is not there.
    """
    seen, items = set(), []

    def tag(m):
        whole, attrs, inner = m.group(0), m.group(1), m.group(2)
        label = html.unescape(re.sub(r"<[^>]+>", "", inner))
        label = re.sub(r"\s+", " ", label).strip()
        label = re.sub(r"\s*[\u25cf\u2022].*$", "", label).strip()   # drop status pills
        if not label:
            return whole
        sid = _slug(label)
        n = 2
        while sid in seen:
            sid, n = "%s-%d" % (_slug(label), n), n + 1
        seen.add(sid)
        items.append((sid, label))
        if "id=" in attrs:
            return whole
        return "<h2%s id=\"%s\">%s</h2>" % (attrs, sid, inner)

    doc = re.sub(r"<h2([^>]*)>(.*?)</h2>", tag, doc, flags=re.S)
    if len(items) < 4:
        return doc.replace("<!--NAV-->", "")

    chips = "".join(
        '<a href="#%s" style="display:inline-block;padding:5px 10px;margin:0 5px 5px 0;'
        'border:1px solid #e0d8bd;border-radius:999px;background:#fffdf5;color:#6b5f33;'
        'text-decoration:none;font-size:12.5px;white-space:nowrap">%s</a>'
        % (sid, html.escape(lab)) for sid, lab in items)

    nav = ('<nav aria-label="Jump to a section" style="margin:0 0 24px">'
           '<div style="font-size:11px;letter-spacing:.9px;text-transform:uppercase;'
           'color:#9a8f66;font-weight:700;margin-bottom:6px">Jump to</div>'
           '<div>%s</div></nav>' % chips)
    return doc.replace("<!--NAV-->", nav)


def render(snap, news):
    """Turn one snapshot + news bundle into a standalone HTML page."""
    ind = snap["indicators"]
    plain = snap["plain"]
    labels = snap["plain_labels"]
    scen = snap["scenarios_plain"]
    post = snap["posterior"]
    fc = snap["forecast"]
    deltas = snap.get("deltas", {})
    # measured 24k making charge at the owner's own retailer, read once here
    _shop_prem24 = None
    _r24 = ((ind.get("retail") or {}).get("rates") or {}).get("24")
    for _mk in ((snap.get("local") or {}).get("markets") or []):
        if _mk.get("key") == "ksa":
            for _rr in (_mk.get("rows") or []):
                if str(_rr.get("karat", "")).startswith("24") and _rr.get("raw") and _r24:
                    _shop_prem24 = (float(_r24) / float(_rr["raw"]) - 1) * 100.0

    gold = ind.get("gold", {})
    spot_i = ind.get("spot", {})
    # the headline must be the number that is actually live today
    headline = spot_i.get("price") or gold.get("price")

    # the change and the timestamp must describe the headline number, not a
    # futures contract that stopped trading on Friday evening
    schg = ind.get("spotchg") or {}
    # The movement panel further down measures the same midnight-to-now
    # move from today's own candle series. Two feeds measuring one
    # quantity drift apart by a few hundredths between fetches, and the
    # page would then print -1.03% at the top and -1.07% below it. Prefer
    # the series the panel draws, so there is one answer.
    _intra = ind.get("intraday") or {}
    if _intra.get("change_pct") is not None and _intra.get("points"):
        chg_txt = "%+.2f%% since midnight" % _intra["change_pct"]
        chg_val = _intra["change_pct"]
    elif schg.get("change_pct") is not None:
        chg_txt = "%+.2f%% since midnight" % schg["change_pct"]
        chg_val = schg["change_pct"]
    elif (ind.get("spotsess") or {}).get("session_pct") is not None:
        # spot's own session move - same metal as the headline above it
        chg_txt = "%+.2f%% in the last session" % ind["spotsess"]["session_pct"]
        chg_val = ind["spotsess"]["session_pct"]
    elif gold.get("change_pct") is not None:
        # last resort: a different instrument, so say which one
        chg_txt = "%+.2f%% (COMEX futures, Friday)" % gold["change_pct"]
        chg_val = gold["change_pct"]
    else:
        chg_txt, chg_val = "-", 0
    asof_txt = (spot_i.get("asof") or gold.get("asof") or "-").replace("T", " ").replace("Z", " UTC")
    _sess = (ind.get("session") or {})
    _mkt_open = bool(_sess.get("open"))

    # With the bank market shut, the only honest headline is the 24-hour token
    # market. Render it server-side too, so the page is already correct for a
    # reader whose JavaScript has not run - or never runs.
    spot_close = headline
    _tokp = (ind.get("token") or {}).get("price")
    if (not _mkt_open) and _tokp:
        headline = _tokp
        _d = _tokp - (spot_close or _tokp)
        chg_txt = "%s $%s vs Friday\u2019s close" % (
            "\u25b2" if _d >= 0 else "\u25bc", format(abs(_d), ",.2f"))
        chg_val = _d
    if _mkt_open:
        stamp_txt = "market timestamp " + asof_txt
    else:
        # the market has not printed since Friday - do not imply otherwise
        stamp_txt = ("spot last traded Fri 22:00 UTC &middot; "
                     "page refreshed " + asof_txt)
    act = plain["action"]
    acol = C.get(act.get("tone"), "#666")
    now = datetime.now(timezone.utc)

    # ---------- what's going on ----------
    lines = "".join(
        '<li style="margin:0 0 11px 0;color:%s">%s</li>'
        % (C.get(l.get("tone"), "#333"), e(l["text"]))
        for l in plain["lines"]
    )

    # ---------- four futures ----------
    rows = []
    for k in "ABCD":
        s = scen.get(k, {})
        p = post.get(k, 0)
        bar = max(2, round(p * 2.4))
        rows.append(
            '<tr>'
            '<td style="padding:11px 10px;border-bottom:1px solid #eee;vertical-align:top;width:30%%">'
            '<b style="font-size:15px">%s</b><br>'
            '<span style="color:#777;font-size:12.5px">%s</span></td>'
            '<td style="padding:11px 10px;border-bottom:1px solid #eee;vertical-align:top;width:17%%;white-space:nowrap">'
            '<b style="font-size:19px">%.1f%%</b><br>'
            '<span style="display:inline-block;height:7px;width:%dpx;background:#c9a227;border-radius:4px;margin-top:4px"></span></td>'
            '<td style="padding:11px 10px;border-bottom:1px solid #eee;vertical-align:top;font-size:13.5px;color:#444">%s</td>'
            '</tr>'
            % (e(s.get("name", k)), e(s.get("blurb", "")), p, bar, e(s.get("gold", "")))
        )
    scen_rows = "".join(rows)

    # ---------- drivers ----------
    # Each driver is scored on two bands, not one, so that something sitting
    # in the middle is allowed to say so. A single cutoff forced every
    # reading into "helping" or "hurting", which is how the page ended up
    # calling oil at $91 "middling" in one paragraph and "hurting gold" in
    # the next. These bands are the same ones the written summary uses.
    # (good_below, bad_above) - between the two is genuinely neutral.
    import app as _app
    BANDS = dict(_app.DRIVER_BANDS)
    BANDS["dgs30"] = (None, None)
    # The AI-bubble gauges read a drawdown from the peak, which lives on the
    # share-price indicator itself. They used to be looked up under keys that
    # do not exist ("orcl_dd"/"ndx_dd"), so the two cards the summary calls
    # the thing to watch never rendered at all.
    DRAWDOWNS = {
        "orcl": ("Oracle, fall from its peak",
                 "The AI debt story in one number. A deep fall is what would "
                 "force the Fed to cut rates - that is the scenario that "
                 "sends gold sharply higher.", -50.0, -25.0),
        "ndx":  ("US tech index, fall from its peak",
                 "The wider tech market. A broad slide spreads the trouble "
                 "beyond one company.", -30.0, -10.0),
    }
    order = ["core_pce", "brent", "dxy", "fedfunds", "real10", "dgs30",
             "orcl", "ndx"]
    dr = []
    for key in order:
        src = ind.get(key) or {}
        drawdown = key in DRAWDOWNS
        if drawdown:
            val = src.get("drawdown_pct")
            lab, why, good_below, bad_above = DRAWDOWNS[key]
        else:
            val = src.get("value", src.get("price"))
            lab, why = labels.get(key, (key, ""))
            good_below, bad_above = BANDS.get(key, (None, None))
        if val is None:
            continue
        try:
            fv = float(val)
        except (TypeError, ValueError):
            continue
        if key == "dgs30":
            verdict = "helping" if fv > 5.75 else "hurting"
        elif good_below is None:
            verdict = "hurting"
        elif fv < good_below:
            verdict = "helping"
        elif fv > bad_above:
            verdict = "hurting"
        else:
            verdict = "neutral"
        col = {"helping": C["bull"], "hurting": C["bear"],
               "neutral": "#8a8a8a"}[verdict]
        mark = {"helping": "helping gold", "hurting": "hurting gold",
                "neutral": "neither way right now"}[verdict]
        # A verdict badge must not look like a direction arrow: it sits
        # beside a signed change, and a triangle pointing up next to
        # "-1.66" reads as a contradiction.
        sym = {"helping": "&#10003;", "hurting": "&#10007;",
               "neutral": "&#8212;"}[verdict]
        d = deltas.get(key) or {}
        chg = ""
        if isinstance(d, dict) and d.get("diff") is not None:
            try:
                _dv = float(d["diff"])
                if abs(_dv) < 5e-3:
                    _dv = 0.0
                chg = (' <span style="color:#999;font-size:11.5px">'
                       '(%s since 27 Nov)</span>'
                       % ("no change" if _dv == 0.0 else "%+.2f" % _dv))
            except (TypeError, ValueError):
                chg = ""
        shown = (("%+.1f%%" % fv) if drawdown
                 else ("%.2f" % fv).rstrip("0").rstrip("."))
        dr.append(
            '<div style="border:1px solid #e3e3e3;border-left:4px solid %s;border-radius:7px;padding:12px 14px;margin-bottom:9px">'
            '<div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">'
            '<b style="font-size:14.5px">%s</b>'
            '<span style="font-family:ui-monospace,Menlo,monospace;font-size:14.5px"><b>%s</b>%s</span></div>'
            '<div style="color:%s;font-size:12px;font-weight:700;margin-top:3px">%s %s</div>'
            '<div style="color:#666;font-size:12.5px;margin-top:5px;line-height:1.5">%s</div></div>'
            % (col, e(lab), shown, chg, col, sym, mark, e(why))
        )
    drivers = "".join(dr)

    # ---------- calendar ----------
    ev = []
    for x in news.get("events", []):
        if x.get("status") == "past":
            continue
        _dd = x.get("days")
        when = ("today" if _dd == 0 else
                "tomorrow" if _dd == 1 else "in %s days" % _dd)
        if x.get("days") == 0 and x.get("utc"):
            when = ("today, started %s GMT" if x.get("started")
                    else "today at %s GMT") % x["utc"]
            if x.get("local"):
                when += " (%s your time)" % x["local"]
        ev.append(
            '<tr><td style="padding:9px 10px;border-bottom:1px solid #eee;white-space:nowrap">'
            '<b>%s</b><br><span style="color:#888;font-size:12px">%s</span></td>'
            '<td style="padding:9px 10px;border-bottom:1px solid #eee">'
            '<b style="font-size:14px">%s</b><br>'
            '<span style="color:#666;font-size:12.5px">%s</span></td></tr>'
            % (e(x.get("date")), e(when), e(x.get("label")), e(_fill_live(_why_of(x), snap)))
        )
    events = "".join(ev)

    # ---------- headlines ----------
    def feed(items, n=5):
        out = []
        for it in items[:n]:
            title, link = e(it.get("title", "")), (it.get("link") or "").strip()
            if link.startswith("http"):
                title = ('<a href="%s" target="_blank" rel="noopener noreferrer" '
                         'style="color:#1a1a1a;text-decoration:none;border-bottom:1px solid #d8d8d8">'
                         '%s</a>' % (e(link), title))
            out.append(
                '<li style="margin-bottom:7px;line-height:1.45">%s'
                '<span style="color:#999;font-size:11.5px"> &middot; %s</span></li>'
                % (title, e((it.get("published") or "")[:22]))
            )
        return "".join(out) or '<li style="color:#999">none returned</li>'

    # ---------- forecast path ----------
    pr = []
    for p in fc.get("path", []):
        pr.append(
            '<tr><td style="padding:7px 10px;border-bottom:1px solid #eee">%s</td>'
            '<td style="padding:7px 10px;border-bottom:1px solid #eee;'
            'font-family:ui-monospace,Menlo,monospace;text-align:right">%s</td></tr>'
            % (e(p.get("date")), money(p.get("gold")))
        )
    path_rows = "".join(pr)

    # The plan was written against SPOT, so the error must be measured against
    # spot. The stored figure is based on the futures price, which sits about
    # $15 higher - that is what made the static page and the live page disagree.
    _exp_today = fc.get("expected_today")
    if _exp_today and (spot_close or headline):
        err = ((spot_close or headline) / _exp_today - 1) * 100
    else:
        err = fc.get("error_pct")
    err_txt = ("%+.2f%%" % err) if isinstance(err, (int, float)) else "-"

    doc = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="manifest" href="data:application/manifest+json,%%7B%%22name%%22%%3A%%22Gold%%20Watch%%22%%2C%%22short_name%%22%%3A%%22Gold%%22%%2C%%22display%%22%%3A%%22standalone%%22%%2C%%22background_color%%22%%3A%%22%%23ffffff%%22%%2C%%22theme_color%%22%%3A%%22%%231a1a1a%%22%%2C%%22start_url%%22%%3A%%22.%%22%%7D">
<link rel="apple-touch-icon" href="data:image/svg+xml,%%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 192 192'%%3E%%3Crect width='192' height='192' rx='34' fill='%%231a1a1a'/%%3E%%3Ctext x='96' y='128' font-size='104' font-family='Georgia,serif' font-weight='bold' text-anchor='middle' fill='%%23c9a227'%%3EAu%%3C/text%%3E%%3C/svg%%3E">
<link rel="icon" href="data:image/svg+xml,%%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 192 192'%%3E%%3Crect width='192' height='192' rx='34' fill='%%231a1a1a'/%%3E%%3Ctext x='96' y='128' font-size='104' font-family='Georgia,serif' font-weight='bold' text-anchor='middle' fill='%%23c9a227'%%3EAu%%3C/text%%3E%%3C/svg%%3E">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Gold">
<meta name="theme-color" content="#1a1a1a">
<meta name="robots" content="noindex,nofollow">
<meta http-equiv="refresh" content="900">
<meta http-equiv="cache-control" content="no-cache, must-revalidate">
<meta http-equiv="pragma" content="no-cache">
<title>Gold - is it time to buy?</title>
<style>
  @media (max-width:600px){
    h1{font-size:24px !important}
    table{font-size:13px !important}
    table td,table th{padding-left:5px !important;padding-right:5px !important}
  }
</style>
<div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
            max-width:860px;margin:0 auto;padding:30px 22px 60px;color:#1a1a1a;line-height:1.6">

  <div style="border-bottom:3px solid #c9a227;padding-bottom:16px;margin-bottom:26px">
    <div style="font-size:11px;letter-spacing:2.5px;color:#c9a227;font-weight:700;text-transform:uppercase">
      Gold tracker
    </div>
    <h1 style="margin:6px 0 4px;font-size:30px;letter-spacing:-.5px">Is it time to buy?</h1>
    <div style="color:#777;font-size:13px">
      Last checked <b>%(asof)s</b>
    </div>
  </div>

  <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:12px;margin-bottom:24px">
    <div>
      <div style="font-size:12px;color:#888;text-transform:uppercase;letter-spacing:1.5px">%(herolabel)s</div>
      <div id="heroPrice" style="font-size:42px;font-weight:800;color:#c9a227;line-height:1.1">%(price)s</div>
      <div id="heroChg" style="color:%(chgcol)s;font-weight:700;font-size:14px">%(chg)s</div>
      <div id="liveBadge" style="display:inline-block;margin-top:7px;padding:3px 9px;
           border-radius:999px;font-size:11px;font-weight:700;letter-spacing:.6px;
           background:#f1f1f1;color:#666;border:1px solid #ddd">CHECKING FOR LIVE PRICES&hellip;</div>
    </div>
    <div style="text-align:right;color:#777;font-size:12.5px">
      %(stamp)s<br>
      plan expected %(exp)s &middot; off by <b id="heroErr">%(err)s</b>
    </div>
  </div>

  <div style="border:2px solid %(acol)s;border-radius:10px;padding:20px 22px;margin-bottom:30px;background:#fcfcfa">
    <div id="actHead" style="font-size:10.5px;letter-spacing:2px;color:%(acol)s;font-weight:700;margin-bottom:7px">WHAT TO DO TODAY</div>
    <div id="actLabel" style="font-size:26px;font-weight:800;color:%(acol)s;margin-bottom:10px;letter-spacing:-.4px">%(alabel)s</div>
    <div id="actText" style="font-size:15.5px">%(atext)s</div>
  </div>

  %(callcard)s

  %(reactive)s

  %(stale)s
  %(missing)s

  %(live)s

  %(movement)s

  %(countdown)s

  <!--NAV-->

  %(plan)s

  %(local)s

  %(retail)s

  %(breakeven)s

  <h2 style="font-size:19px;margin:0 0 6px">What's going on</h2>
  <div style="font-size:16px;font-weight:600;margin-bottom:12px">%(headline)s</div>
  <ul style="padding-left:20px;margin:0 0 30px;font-size:14.5px">%(lines)s</ul>

  %(outlook)s

  <h2 style="font-size:19px;margin:0 0 10px">What's pushing the price around</h2>
  %(drivers)s

  %(fedexpect)s

  <h2 style="font-size:19px;margin:26px 0 10px">Coming up</h2>
  <table style="width:100%%;border-collapse:collapse;margin-bottom:30px">%(events)s</table>

  <h2 style="font-size:19px;margin:0 0 10px">The plan, for reference</h2>
  <div style="color:#666;font-size:13px;margin-bottom:8px">
    Locked %(locked)s. Headline bet: %(bet)s. Thesis dies on a close below %(inval)s.
  </div>
  <table style="width:100%%;border-collapse:collapse;max-width:330px;margin-bottom:30px;font-size:14px">%(path)s</table>

  %(history)s

  %(position)s

  %(dealer)s

  %(zakat)s

  %(accuracy)s

  %(sources)s

  <h2 style="font-size:19px;margin:0 0 10px">Latest from the Fed</h2>
  <ul style="padding-left:20px;font-size:13.5px;margin-bottom:22px">%(fed)s</ul>

  %(wiresblock)s

  <div style="border-top:1px solid #ddd;padding-top:14px;color:#888;font-size:12px">
    Prices from Yahoo Finance; interest rates and inflation from the US Federal Reserve's database.
    The percentages are one scoring model's output, not a market consensus. Not financial advice.
  </div>
</div>
""" % {
        "stamp": now.strftime("%d %b %Y, %H:%M UTC"),
        "price": ("$%s" % format(headline, ",.2f")) if headline else "-",
        "chg": chg_txt,
        "chgcol": "#2f9e44" if chg_val >= 0 else "#d6336c",
        "asof": e(asof_txt),
        "stamp": stamp_txt,
        "herolabel": ("Gold, per ounce" if _mkt_open else
                      "Gold, per ounce &middot; 24-hour market"),
        "exp": money(fc.get("expected_today")),
        "err": err_txt,
        "acol": acol,
        "alabel": e(act.get("label", "")),
        "atext": e(act.get("text", "")),
        "live": live_block(snap),
        "movement": movement_block(snap),
        "countdown": countdown_block(snap, news),
        "fedexpect": fed_expect_block(snap),
        "plan": plan_block(
            spot_close or headline,
            "Today's price" if _mkt_open
            else ("Friday&rsquo;s close (%s)" % money(spot_close or headline)),
            next((m.get("fx_rate") or 3.75)
                 for m in ((snap.get("local") or {}).get("markets") or [{}])
                 if m.get("key") == "ksa") if any(
                     m.get("key") == "ksa"
                     for m in ((snap.get("local") or {}).get("markets") or []))
            else 3.75,
            (ind.get("retail") or {}).get("name"),
            _shop_prem24),
        "local": local_block(snap),
        "reactive": reactive_block(snap, load_cfg()),
        "stale": staleness_block(snap),
        "outlook": outlook_block(
            ((snap.get("indicators") or {}).get("spot") or {}).get("price"),
            snap.get("posterior"), snap.get("priors"),
            snap.get("scenarios_plain") or snap.get("scenarios")),
        "callcard": call_card(
            snap.get("posterior"),
            snap.get("scenarios_plain") or snap.get("scenarios"),
            ((snap.get("indicators") or {}).get("spot") or {}).get("price"), fc.get("path")),
        "missing": missing_block(snap),
        "position": position_block(snap, load_cfg()),
        "retail": retail_block(snap),
        "breakeven": breakeven_block(snap),
        "zakat": zakat_block(snap),
        "dealer": dealer_block(snap),
        "accuracy": accuracy_block(snap),
        "history": history_block(snap, load_cfg()),
        "sources": sources_block(snap),
        "headline": e(plain.get("headline", "")),
        "lines": lines,
        "scen": scen_rows,
        "drivers": drivers,
        "events": events,
        "locked": e(fc.get("locked_on", "-")),
        "bet": e(fc.get("key_bet", "-")),
        "inval": money(fc.get("invalidation")),
        "path": path_rows,
        "fed": feed(news.get("fed", [])),
        # A heading that says "Latest headlines" with nothing under it looks
        # broken, and that is exactly what happens when every story the feed
        # returned was too old to show. Drop the whole section instead.
        "wiresblock": _wires_block(feed(news.get("wires", []), 6)),
    }

    return add_nav(wrap_tables(doc))


def main():
    try:
        snap = get("/api/snapshot")
        news = get("/api/news")
    except Exception as exc:                      # noqa: BLE001
        print("could not reach the app on %s: %s" % (BASE, exc), file=sys.stderr)
        print("start it first:  cd ~/gold-watch && python3 app.py", file=sys.stderr)
        return 1
    doc = render(snap, news)
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(doc)
    print("wrote %s (%d bytes)" % (OUT, len(doc)))
    print("gold %s  %s" % (money(snap["indicators"].get("gold", {}).get("price")),
                           snap["plain"]["action"].get("label")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
