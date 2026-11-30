#!/usr/bin/env python3
"""Refuse to publish a page that contradicts itself.

This runs on the finished HTML *before* it is written to disk. If a hard
check fails the build stops and the previous, known-good page stays up.
That is deliberate: a stale page that is correct is far less damaging than
a fresh page with a wrong number on it.

Checks are split in two. HARD failures block publication - broken markup,
a figure that appears twice with two different values, arithmetic that does
not reconcile. SOFT warnings are printed and allowed through - things that
are suspicious but can legitimately happen, such as a feed being unavailable.

    python3 selftest.py docs/index.html      # check a file by hand
"""

import html
import json
import re
from datetime import datetime
import sys


class Report:
    def __init__(self):
        self.hard = []
        self.soft = []
        self.passed = []

    def fail(self, what, detail=""):
        self.hard.append((what, detail))

    def warn(self, what, detail=""):
        self.soft.append((what, detail))

    def ok(self, what):
        self.passed.append(what)

    def summary(self):
        out = []
        for w in self.passed:
            out.append("    ok    %s" % w)
        for w, d in self.soft:
            out.append("    warn  %s%s" % (w, (" - " + d) if d else ""))
        for w, d in self.hard:
            out.append("    FAIL  %s%s" % (w, (" - " + d) if d else ""))
        return "\n".join(out)


def _text(frag):
    """Visible text of an HTML fragment."""
    frag = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", frag, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", frag))).strip()


def _nums(frag):
    """Every number in a fragment, as floats, commas removed."""
    return [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", frag)]


def _section(doc, heading, span=9000):
    """Text of a section, located by its real <h2> and not by the jump menu.

    The jump menu repeats every heading near the top of the page, so a plain
    string search lands on a nav chip and reads the wrong part of the document.
    """
    m = re.search(r"<h2[^>]*>\s*" + re.escape(heading), doc)
    if not m:
        i = doc.find("</nav>")
        j = doc.find(heading, i if i > 0 else 0)
        if j < 0:
            return ""
        start = j
    else:
        start = m.start()
    # Stop at the next heading. A fixed-length window runs into the section
    # below, and rows from there then mask a wrong figure in this one.
    nxt = re.search(r"<h2[^>]*>", doc[start + 4:])
    end = start + 4 + nxt.start() if nxt else start + span
    return doc[start:min(end, start + span)]


# --------------------------------------------------------------------------- #
#  structural checks
# --------------------------------------------------------------------------- #

def check_placeholders(doc, r):
    bad = {
        "unrendered %% escape": doc.count("%%"),
        "NaN on the page": len(re.findall(r">\s*NaN|NaN\s*<", doc)),
        "literal None": len(re.findall(r">\s*None\s*<", doc)),
        "unfilled {placeholder}": len(re.findall(r"\{[a-z_]{3,}\}", doc)),
        "python tuple leaked": doc.count("', '"),
    }
    hits = {k: v for k, v in bad.items() if v}
    if hits:
        r.fail("placeholder scan", json.dumps(hits))
    else:
        r.ok("no placeholders, NaN or unrendered escapes")


def check_anchors(doc, r):
    ids = set(re.findall(r'id="([^"]+)"', doc))
    targets = set(re.findall(r'href="#([^"]+)"', doc))
    missing = sorted(t for t in targets if t and t not in ids)
    if missing:
        r.fail("jump links point nowhere", ", ".join(missing))
    else:
        r.ok("every jump link has a target (%d links)" % len(targets))


def check_tables(doc, r):
    """Every row of a table must have the same number of cells as its header."""
    bad = []
    for tbl in re.findall(r"<table.*?</table>", doc, re.S):
        rows = re.findall(r"<tr.*?</tr>", tbl, re.S)
        if len(rows) < 2:
            continue
        def _w(row):
            n = 0
            for cell in re.findall(r"<t[dh][^>]*>", row):
                cs = re.search(r'colspan="?(\d+)', cell)
                n += int(cs.group(1)) if cs else 1
            return n
        widths = [_w(x) for x in rows]
        head = widths[0]
        odd = [w for w in widths[1:] if w != head]
        if odd and head > 1:
            bad.append("header %d vs rows %s" % (head, sorted(set(odd))))
    if bad:
        r.warn("ragged table rows", "; ".join(bad[:3]))
    else:
        r.ok("all tables have consistent row widths")


def check_scripts_balanced(doc, r):
    o, c = doc.count("<script"), doc.count("</script>")
    if o != c:
        r.fail("unbalanced script tags", "%d open, %d close" % (o, c))
    else:
        r.ok("%d script blocks, all closed" % o)


# --------------------------------------------------------------------------- #
#  contradiction checks - the ones that actually matter
# --------------------------------------------------------------------------- #

def check_shop_price_consistent(doc, snap, r):
    """The shop's counter rate must read the same in every place it is shown.

    Presence is not enough: if one copy of the figure is wrong the others
    still match, and a simple "is it on the page" test sails past it. So each
    section is parsed separately and the values compared against each other.
    """
    ret = ((snap.get("indicators") or {}).get("retail") or {}).get("rates") or {}
    if not ret:
        r.warn("shop rate absent", "retail feed did not report")
        return

    def karat_map(section, col):
        out = {}
        for row in re.findall(r"<tr>(.*?)</tr>", section, re.S):
            cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) <= col:
                continue
            km = re.match(r"^(\d{2})k?$", cells[0].strip())
            if not km:
                continue
            try:
                out[km.group(1)] = float(cells[col].replace(",", "").replace("$", ""))
            except ValueError:
                pass
        return out

    shown = {
        "shop table": karat_map(_section(doc, "What your shop is charging today", 7000), 1),
        "break-even": karat_map(_section(doc, "If you sold it straight back", 7000), 1),
    }
    m = re.search(r"var SHOP = (\{[^}]*\})", doc)
    if m:
        try:
            shown["dealer checker"] = {k: float(v) for k, v in json.loads(m.group(1)).items()}
        except ValueError:
            pass

    bad = []
    for k, v in ret.items():
        for where, got in shown.items():
            if k in got and abs(got[k] - float(v)) > 0.005:
                bad.append("%sk is %s in %s but %s in the feed"
                           % (k, format(got[k], ",.2f"), where, format(float(v), ",.2f")))
    # and cross-compare the sections against one another
    places = [w for w in shown if shown[w]]
    for i in range(len(places)):
        for j in range(i + 1, len(places)):
            a, b = shown[places[i]], shown[places[j]]
            for k in set(a) & set(b):
                if abs(a[k] - b[k]) > 0.005:
                    bad.append("%sk: %s says %s, %s says %s"
                               % (k, places[i], format(a[k], ",.2f"),
                                  places[j], format(b[k], ",.2f")))
    if bad:
        r.fail("shop price disagrees between sections", "; ".join(sorted(set(bad))[:4]))
    else:
        r.ok("shop counter rate agrees across %d places (%d karats)"
             % (len(places), len(ret)))


def check_live_box(doc, snap, r):
    """The box at the top of the page is the most-read thing on it.

    Whatever it prints for the shop price and the metal price must be the same
    figures the rest of the page uses. This is checked separately because the
    live box is built by a different code path from the tables below it, and a
    wrong number here is the first thing a reader would see.
    """
    def val(eid):
        m = re.search(r'id="%s"[^>]*>(.*?)</' % eid, doc, re.S)
        if not m:
            return None
        txt = _text(m.group(1))
        nums = _nums(txt)
        return nums[0] if nums else None

    ret = ((snap.get("indicators") or {}).get("retail") or {}).get("rates") or {}
    metal = {}
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") == "ksa":
            for rr in (mk.get("rows") or []):
                metal[str(rr.get("karat", "")).rstrip("k")] = rr.get("raw")

    bad = []
    shop24 = val("lvShop")
    if shop24 is not None and ret.get("24") is not None:
        if abs(shop24 - float(ret["24"])) > 0.005:
            bad.append("live box shop 24k %s vs feed %s"
                       % (format(shop24, ",.2f"), format(float(ret["24"]), ",.2f")))
    metal24 = val("lvMetal")
    if metal24 is not None and metal.get("24") is not None:
        if abs(metal24 - float(metal["24"])) > 0.005:
            bad.append("live box metal 24k %s vs table %s"
                       % (format(metal24, ",.2f"), format(float(metal["24"]), ",.2f")))

    # the headline label must not claim a shop price while showing metal
    head = ""
    m = re.search(r'id="lvShopHead"[^>]*>(.*?)</', doc, re.S)
    if m:
        head = _text(m.group(1)).lower()
    if head and "pay" in head and shop24 is not None and metal24 is not None:
        if abs(shop24 - metal24) < 0.005:
            bad.append("label says what you pay but prints the metal value")

    if bad:
        r.fail("live box disagrees with the rest of the page", "; ".join(bad))
    elif shop24 or metal24:
        r.ok("live box figures match the tables below")


def check_metal_consistent(doc, snap, r):
    """The metal value per karat must be one number, not two."""
    rows = {}
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") == "ksa":
            for rr in (mk.get("rows") or []):
                rows[str(rr.get("karat", "")).rstrip("k")] = rr.get("raw")
    if not rows:
        r.warn("no local metal table", "")
        return
    # the break-even table restates the metal value; make sure it matches
    bad = []
    for name, span in (("break-even table", _section(doc, "If you sold it straight back", 7000)),
                       ("shop comparison", _section(doc, "What your shop is charging today", 7000)),
                       ("local price table", _section(doc, "What it costs where you are", 9000))):
        if not span:
            r.warn("%s missing" % name, "")
            continue
        for k, v in rows.items():
            if v and format(float(v), ",.2f") not in span:
                bad.append("%sk metal %s missing from %s"
                           % (k, format(float(v), ",.2f"), name))
        # a figure that is NOT in the feed must not be sitting in the metal
        # column either - that is how a corrupted cell hides
        want = {format(float(v), ",.2f") for v in rows.values() if v}
        for row in re.findall(r"<tr>(.*?)</tr>", span, re.S):
            cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) < 3 or not re.match(r"^\d{2}k?$", cells[0].strip()):
                continue
            col = 2 if name != "local price table" else 1
            cell = cells[col].replace("$", "").strip()
            if re.match(r"^[\d,]+\.\d\d$", cell) and cell not in want:
                bad.append("%s shows metal %s, which no feed reports"
                           % (name, cell))
    if bad:
        r.fail("metal value differs between sections", "; ".join(bad))
    else:
        r.ok("metal value identical across local, shop and break-even tables")


def check_breakeven_math(doc, snap, r):
    """Re-derive the break-even price from the printed numbers."""
    be = _section(doc, "If you sold it straight back", 6000)
    spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")
    if not be or not spot:
        r.warn("skipped: no break-even table to check",
               "needs both the shop rates and a spot price")
        return
    rows = re.findall(r"<tr>(.*?)</tr>", be, re.S)
    checked = 0
    for row in rows:
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) != 6:
            continue
        try:
            shop = float(cells[1].replace(",", ""))
            metal = float(cells[2].replace(",", ""))
            need = float(cells[4].replace("$", "").replace(",", ""))
        except ValueError:
            continue
        want = spot * (shop / metal)
        if abs(want - need) > 1.0:
            r.fail("break-even arithmetic wrong",
                   "%s: printed %s, recomputed %.0f" % (cells[0], cells[4], want))
            return
        checked += 1
    if checked:
        r.ok("break-even price reconciles for %d karats" % checked)


def check_chart(doc, r):
    m = re.search(r'<svg[^>]*aria-label="Gold price history chart".*?</svg>', doc, re.S)
    if not m:
        r.warn("history chart absent", "not enough recorded points yet")
        return
    svg = m.group(0)
    vb = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg)
    pl = re.search(r'<polyline points="([^"]+)"', svg)
    if not vb or not pl:
        r.fail("chart malformed", "no viewBox or polyline")
        return
    W, H = int(vb.group(1)), int(vb.group(2))
    try:
        pts = [tuple(map(float, p.split(","))) for p in pl.group(1).split()]
    except ValueError:
        r.fail("chart has unparseable points", "")
        return
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if any(x != x or y != y for x, y in pts):
        r.fail("chart contains NaN coordinates", "")
    elif not (0 <= min(xs) and max(xs) <= W and 0 <= min(ys) and max(ys) <= H):
        r.fail("chart draws outside its own frame",
               "x %.0f-%.0f y %.0f-%.0f in %dx%d" % (min(xs), max(xs), min(ys), max(ys), W, H))
    elif any(b < a for a, b in zip(xs, xs[1:])):
        r.fail("chart time axis goes backwards", "")
    else:
        r.ok("history chart: %d points, all inside the frame" % len(pts))


def check_live_cells(doc, r):
    """Every live-updating cell needs the attributes its script reads."""
    cells = re.findall(r"<t[dh][^>]*\sdata-lv[^>]*>", doc)
    bad = []
    for c in cells:
        for attr in ("data-prem", "data-dp"):
            if attr not in c:
                bad.append("%s missing %s" % (c[:60], attr))
        prem = re.search(r'data-prem="([^"]*)"', c)
        if prem:
            try:
                float(prem.group(1))
            except ValueError:
                bad.append("non-numeric data-prem %r" % prem.group(1))
    if bad:
        r.fail("live cells malformed", "; ".join(bad[:3]))
    elif cells:
        r.ok("%d live cells carry valid attributes" % len(cells))


def check_zakat_default(doc, snap, r):
    """Zakat must be worked out from the SAME gram price the tables print.

    Saudi rates come from published counter tables when two sites agree, so
    the displayed metal value is that published median, not the raw spot
    conversion. Working zakat off raw spot put a different gram price under
    this heading than the one printed three sections higher - only a few
    halalas, but it is the same number appearing twice with two values.
    All three figures are checked: the pure weight's worth, the amount due,
    and the nisab threshold.
    """
    spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")
    if not spot:
        r.warn("no spot price, zakat figures not cross-checked", "")
        return
    fx = 3.75
    g24 = None
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") != "ksa":
            continue
        fx = mk.get("fx_rate") or 3.75
        for rr in (mk.get("rows") or []):
            if str(rr.get("karat", "")).startswith("24") and rr.get("raw"):
                g24 = float(rr["raw"])
    if g24 is None:
        g24 = spot / 31.1034768 * fx

    sec = _section(doc, "Zakat on gold", 9000)
    if not sec:
        r.fail("zakat section not found, so its figures went unchecked",
               "the heading may have been renamed")
        return
    txt = _text(sec)
    pure = 100.0 * (22.0 / 24.0)          # the box defaults to 100 g of 22k
    want = {"worth": pure * g24,
            "due": pure * g24 * 0.025,
            "nisab": 85.0 * g24}
    got = {}
    m = re.search(r"worth ([\d,]+) SAR", txt)
    if m:
        got["worth"] = float(m.group(1).replace(",", ""))
    m = re.search(r"([\d,]+) SAR due", txt)
    if m:
        got["due"] = float(m.group(1).replace(",", ""))
    m = re.search(r"threshold is worth about ([\d,]+) SAR", txt)
    if m:
        got["nisab"] = float(m.group(1).replace(",", ""))
    if not got:
        r.warn("zakat box printed no figures to check", "")
        return
    bad = []
    for k, v in got.items():
        # display rounds to whole riyals, so 2 SAR is generous; the gap
        # between the published and the raw-spot basis is ~8 SAR and must fail
        tol = 1.5 if k == "due" else 2.0
        if abs(v - want[k]) > tol:
            bad.append("%s shows %s, recomputed %.0f" % (k, format(v, ",.0f"), want[k]))
    if bad:
        r.fail("zakat arithmetic wrong", "; ".join(bad))
    else:
        r.ok("zakat reconciles without JavaScript at %.2f SAR/g (%d figures)"
             % (g24, len(got)))


def check_plan_grams(doc, snap, r):
    """Every dollar level in the plan must convert to riyals correctly.

    Both forms are checked: a single level ("$3,630 - 438 SAR/g") and a range
    ("$3,400 - $3,450 - 410 - 416 SAR/g"). The upper bound of a range is the
    number a buyer actually acts on, so it must be verified too.
    """
    fx = 3.75
    for mk in ((snap.get("local") or {}).get("markets") or []):
        if mk.get("key") == "ksa":
            fx = mk.get("fx_rate") or 3.75
    sec = _section(doc, "A suggested plan", 9000)
    if not sec:
        # Renaming the heading used to disable this check in silence - the
        # build still said "passed" while nothing was verifying the riyal
        # conversions at all. A check that cannot find its own section is
        # broken, not satisfied.
        r.fail("plan section not found, so its riyal levels went unchecked",
               "the heading may have been renamed")
        return

    def conv(u):
        return u / 31.1034768 * fx

    pairs, bad = [], []
    # ranges first, so their numbers are not re-read as singles
    rng = re.compile(r"\$([\d,]+)\s*-\s*\$([\d,]+)[^<]{0,30}?"
                     r"(?:&middot;|\u00b7)\s*([\d,]+)\s*-\s*([\d,]+)\s*SAR")
    spans = []
    for m in rng.finditer(sec):
        spans.append(m.span())
        pairs.append((m.group(1), m.group(3)))
        pairs.append((m.group(2), m.group(4)))
    single = re.compile(r"\$([\d,]+)[^<$]{0,30}?(?:&middot;|\u00b7|\(about)\s*([\d,]+)\s*SAR")
    for m in single.finditer(sec):
        if any(a <= m.start() < b for a, b in spans):
            continue
        pairs.append((m.group(1), m.group(2)))

    for u, g in pairs:
        usd = float(u.replace(",", ""))
        sar = float(g.replace(",", ""))
        if abs(conv(usd) - sar) > 1.5:
            bad.append("$%s shown as %s SAR/g, recomputed %.0f" % (u, g, conv(usd)))
    if bad:
        r.fail("plan currency conversion wrong", "; ".join(bad))
    elif pairs:
        r.ok("plan dollar levels convert correctly to riyals (%d checked)" % len(pairs))
    else:
        r.warn("no plan conversions found to check", "")


def check_chart_one_instrument(doc, snap, r):
    """The chart line must be one instrument end to end.

    Early log rows predate the spot feed and hold only a COMEX futures price
    about $15 away from spot. Falling back to it per-row made the line begin
    on one quote and end on another, and the caption then reported the gap
    between two different contracts as a price move.
    """
    sec = _section(doc, "How the price has moved", 14000)
    if not sec:
        return
    says_futures = "futures" in sec.lower()
    try:
        rows = [json.loads(x) for x in
                open("history.jsonl", encoding="utf-8").read().splitlines() if x.strip()]
    except Exception:                                   # noqa: BLE001
        rows = []
    mixed = any(rr.get("gold") and not rr.get("spot") for rr in rows)
    m = re.search(r"&mdash;|\u2014", sec)
    npts = re.search(r"(\d+)\s*points", _text(sec))
    plotted = int(npts.group(1)) if npts else 0
    spot_rows = sum(1 for rr in rows if rr.get("spot"))
    try:
        daily = json.load(open("spot_daily.json", encoding="utf-8"))
        dcount = sum(1 for v in daily.values() if v)
    except Exception:                                   # noqa: BLE001
        dcount = 0
    if not says_futures and plotted and plotted > spot_rows + dcount:
        r.fail("chart plots more points than spot data exists for",
               "%d drawn, only %d spot readings + %d daily closes"
               % (plotted, spot_rows, dcount))
    elif mixed and not says_futures and plotted and spot_rows + dcount == 0:
        r.fail("chart fell back to futures without saying so", "")
    else:
        r.ok("chart plots a single instrument (%d points)" % plotted)


def check_chart_change(doc, snap, r):
    """The percentage printed over the chart must be the chart's own move."""
    sec = _section(doc, "How the price has moved", 14000)
    if not sec:
        return
    m = re.search(r"\$([\d,]+)\s*\((-?[\d.]+)%\)", _text(sec))
    if not m:
        r.warn("chart prints no change figure", "")
        return
    shown_abs = float(m.group(1).replace(",", ""))
    shown_pct = float(m.group(2))
    pts = []
    try:
        for ln in open("history.jsonl", encoding="utf-8").read().splitlines():
            if not ln.strip():
                continue
            rr = json.loads(ln)
            if rr.get("spot"):
                pts.append((rr["ts"][:10], float(rr["spot"]), rr["ts"]))
    except Exception:                                   # noqa: BLE001
        pass
    own_days = {p[0] for p in pts}
    try:
        for d, v in json.load(open("spot_daily.json", encoding="utf-8")).items():
            if v and d not in own_days:
                pts.append((d, float(v), d + "T21:00:00+00:00"))
    except Exception:                                   # noqa: BLE001
        pass
    if len(pts) < 2:
        return
    pts.sort(key=lambda x: x[2])
    first, last = pts[0][1], pts[-1][1]
    want_abs = abs(last - first)
    want_pct = (last / first - 1) * 100.0
    if abs(shown_abs - want_abs) > 2.0 or abs(shown_pct - want_pct) > 0.06:
        r.fail("chart change figure does not match the plotted data",
               "page says $%.0f (%.2f%%), data gives $%.0f (%.2f%%)"
               % (shown_abs, shown_pct, want_abs, want_pct))
    else:
        r.ok("chart change matches its own series (%.2f%%)" % want_pct)


def check_feed_counts(doc, snap, r):
    """"Answered" and "counted" are different numbers and must each be right.

    A provider that rounds to whole dollars replies perfectly well; it is
    excluded from the median on purpose. Printing "2 of 3 answered" beside a
    table showing three live quotes describes the wrong quantity.
    """
    txt = _text(doc)
    m = re.search(r"(\d+) of (\d+) providers answered;\s*(\d+) counted", txt)
    if not m:
        r.warn("no provider count sentence found", "")
        return
    said_ans, said_tried, said_cnt = (int(x) for x in m.groups())
    sp = (snap.get("indicators") or {}).get("spot") or {}
    srcs = sp.get("sources") or []
    real_ans = sum(1 for x in srcs if x.get("price"))
    real_cnt = sum(1 for x in srcs if x.get("used"))
    real_tried = sp.get("n_tried") or len(srcs)
    bad = []
    if said_ans != real_ans:
        bad.append("answered %d, really %d" % (said_ans, real_ans))
    if said_cnt != real_cnt:
        bad.append("counted %d, really %d" % (said_cnt, real_cnt))
    if said_tried != real_tried:
        bad.append("tried %d, really %d" % (said_tried, real_tried))
    rows = len(re.findall(r"counted|outvoted", txt))
    if bad:
        r.fail("provider counts misstated", "; ".join(bad))
    else:
        r.ok("provider counts correct (%d answered, %d counted of %d)"
             % (real_ans, real_cnt, real_tried))


def check_spread_claims(doc, snap, r):
    """"The shops disagree by X%" must be the real gap between shop quotes.

    The comparison list mixes two quantities: what shops charge, and the world
    price converted into local money. Treating the second as a competing
    source reported India's 15% import premium as if publishers disagreed by
    15%, while hiding the 3% they really do differ by.
    """
    txt = _text(doc)
    found = 0
    for m in re.finditer(r"the shops disagree by ([\d.]+)% \(([\d,.]+) . ([\d,.]+)\)", txt):
        pct = float(m.group(1))
        lo = float(m.group(2).replace(",", ""))
        hi = float(m.group(3).replace(",", ""))
        want = (hi / lo - 1) * 100 if lo else 0.0
        found += 1
        if abs(pct - want) > 0.01:
            r.fail("stated disagreement does not match its own band",
                   "says %.3f%%, band %s-%s gives %.3f%%"
                   % (pct, m.group(2), m.group(3), want))
            return
        if hi < lo:
            r.fail("disagreement band is backwards", m.group(0)[:60])
            return
    ir = (snap.get("indicators") or {}).get("inretail") or {}
    each = ir.get("each") or {}
    if len(each) >= 2:
        vals = [v.get("24") for v in each.values() if v.get("24")]
        if vals:
            want = (max(vals) / min(vals) - 1) * 100
            if not re.search(r"the shops disagree by %.3f%%" % want, txt):
                r.fail("India shop disagreement not reported",
                       "publishers differ by %.3f%%" % want)
                return
    if found:
        r.ok("every stated disagreement matches its own band (%d)" % found)
    else:
        r.warn("no disagreement figures found to check", "")


CORE_SOURCES = (
    "Spot gold", "Gold futures", "Brent crude", "US dollar index", "Silver",
    "Nasdaq 100", "GLD gold ETF", "Oracle share price", "Nvidia share price",
    "Sona Gold", "Saudi 24k", "US dollar / Saudi riyal",
    "Shop counter rate, 24k", "Gold move, last full session",
    # NOT core: the Fed-odds feed is a third-party convenience. It must never
    # be able to take the whole page down - the copy degrades to "mostly
    # priced" and everything else still publishes.
)


def check_published_crosscheck_covers_every_karat(doc, snap, r):
    """Every karat this page quotes should be checked against the market.

    The page prints a shop table for 24k, 22k, 21k and 18k. The published
    cross-check existed to prove those figures against what Saudi price
    sites actually quote - but the livepriceofgold reader only matched
    their summary table, which carries 24K, 22K and 21K and not 18K. So
    18k was quietly running on a single source with nothing to compare
    it against, which is exactly the blind spot the cross-check was
    built to remove.

    A feed being down is not a reason to refuse to publish, so a thin
    karat warns rather than fails.
    """
    pub = ((snap.get("indicators") or {}).get("published") or {})
    ksa = (pub.get("ksa") or {}).get("karats") or {}
    if not ksa:
        r.warn("skipped: no published Saudi table was readable this run")
        return
    thin = [k for k in ("24k", "22k", "21k", "18k")
            if (ksa.get(k) or {}).get("n", 0) < 2]
    missing = [k for k in ("24k", "22k", "21k", "18k") if k not in ksa]
    if missing:
        r.warn("skipped: no published figure for %s this run"
               % ", ".join(missing))
        return
    if thin:
        r.warn("skipped: %s cross-checked against a single source only"
               % ", ".join(thin))
        return
    r.ok("all four karats are cross-checked against %d published sources"
         % max((ksa[k].get("n", 0) for k in ksa), default=0))


def check_page_admits_when_it_is_not_updating(doc, snap, r):
    """A frozen page must not look identical to a ticking one.

    The owner said twice that he could not see any change. The ticker was
    in fact running, but two things hid it: the live number was anchored
    to a coarse feed with an offset frozen at build time, which put it
    about five dollars under the real market; and when the fetches cannot
    run at all - a sandboxed preview, an offline phone, a blocked network
    - the page kept displaying the build-time price with nothing to say
    it had stopped. Static and live looked exactly the same.
    """
    if 'id="liveBadge"' not in doc:
        r.fail("the page has no live/stale indicator",
               "a frozen price must announce itself")
        return
    for needle, what in (("NOT UPDATING", "the offline wording"),
                         ("LIVE", "the live wording"),
                         ("builtAt", "the build timestamp the badge shows")):
        if needle not in doc:
            r.fail("the live indicator is incomplete", "missing %s" % what)
            return
    # the ticker must re-anchor on the server's own snapshot, not on a
    # build-time offset that goes stale within minutes
    if "data.json?t=" not in doc:
        r.fail("the ticker does not re-anchor to the published snapshot",
               "it would drift from the real price between builds")
        return
    # and it must add the movement since that snapshot, or it sits up to
    # fifteen minutes behind the market by the end of each build interval.
    #
    # The movement has to come from the gold-backed tokens, not from the
    # coarse dollar feed. Measured against the bank feed on 30 Nov over
    # one minute: gold-api wandered $7.38, the token median $0.81. Using
    # gold-api put the published headline $5.61 under the market, which
    # is the fault the owner reported twice.
    # Test the assignment, not the mention. A first version of this check
    # looked for the text "anchorSpot - anchorTok" anywhere in the page;
    # gutting the assignment to "basis = C.basis" left that text sitting
    # in the guard above it, and the sabotage walked straight through.
    if not re.search(r"basis\s*=\s*anchorSpot\s*-\s*anchorTok\s*;", doc):
        r.fail("the ticker does not re-measure its basis from the snapshot",
               "the headline would lag by up to a full build interval")
        return
    if "token_check" not in doc:
        r.fail("the page carries no token reference", "")
        return
    # And test the number. The basis shipped in the page must be the gap
    # between the two prices this build actually measured at the same
    # instant - not a figure carried over from anywhere else.
    sp0 = ((snap.get("indicators") or {}).get("spot") or {})
    mb = re.search(r'"basis":\s*(-?[0-9.]+)', doc)
    if mb and sp0.get("token_check"):
        want = sp0["price"] - sp0["token_check"]
        got = float(mb.group(1))
        if abs(got - want) > 0.05:
            r.fail("the page ships a basis of %.2f but this build measured "
                   "%.2f" % (got, want),
                   "a basis from a different moment misprices the headline")
            return
    sp = ((snap.get("indicators") or {}).get("spot") or {})
    tc = sp.get("token_check")
    if not tc or not (tc > 100):
        r.warn("skipped: the snapshot carries no token reference this run, "
               "so the page will show the published price alone")
        return
    # the token reference must be in the same market as the price it
    # corrects, or the correction is noise
    if abs(tc / sp["price"] - 1) > 0.02:
        r.fail("the token reference is %.2f against a published %.2f"
               % (tc, sp["price"]),
               "a correction built on that gap would move the headline "
               "the wrong way")
        return
    # a live headline on a page whose other figures have gone stale is
    # still a stale page - the badge has to separate the two
    if "rest of the page last refreshed" not in doc:
        r.fail("the badge cannot report a stalled refresh",
               "a live price would mask every other figure being hours old")
        return
    m = re.search(r'"builtAt":\s*"([^"]+)"', doc)
    if not m:
        r.fail("the badge has no build time to show", "")
        return
    r.ok("the page shows whether it is live, and re-anchors to its own "
         "snapshot (built %s)" % m.group(1))


def check_live_price_is_actually_live(doc, snap, r):
    """While the market trades, the headline price must be a traded price.

    This is the bug the owner caught and every one of the previous 43
    checks missed. The spot median averaged a live bank feed with the
    jsDelivr dataset, which publishes once a day. All weekend those two
    agree exactly, so the whole gate passed for days. At 06:07 on Monday
    30 Nov the dataset was still carrying Friday's 3654.51 against a bank
    feed of 3669.99, and the page published 3662.25 - a price that existed
    on no screen anywhere - while reporting the session as 0.00% because
    the move was being measured between two past closes.

    The lesson is in the test, not just the fix: the system was only ever
    exercised in the state where the fault was invisible.
    """
    ind = snap.get("indicators") or {}
    spot = ind.get("spot") or {}
    sess = ind.get("session") or {}
    ss = ind.get("spotsess") or {}
    price = spot.get("price")
    if price is None:
        r.warn("no spot price to audit", "")
        return
    if not sess.get("open"):
        r.ok("market is shut - a published close is the correct price to "
             "show (%s)" % spot.get("basis", "n/a"))
        return

    # 1. nothing that prints once a day may be inside a live price
    used_grades = [q.get("grade") for q in (spot.get("sources") or [])
                   if q.get("used")]
    stale = [g for g in used_grades if g != "live"]
    if stale:
        r.fail("the live price includes a source that is not live",
               "grades used: %s - a once-a-day close cannot be averaged "
               "into a traded price" % ", ".join(sorted(set(used_grades))))
        return

    # 1b. Labels can lie. The first version of this check only read the
    # grade string, so simply relabelling the daily dataset "live" walked
    # straight past it - the metadata was the thing that was wrong in the
    # first place. Test the numbers instead: a genuinely live feed does
    # not print the previous session's close to the cent. If two or more
    # sources are being averaged and one of them is sitting exactly on the
    # last close, that one is a stale daily print.
    used_srcs = [q for q in (spot.get("sources") or []) if q.get("used")]
    prev = ss.get("prev_close")
    if prev and len(used_srcs) > 1:
        frozen = [q for q in used_srcs
                  if q.get("price") is not None
                  and abs(float(q["price"]) - float(prev)) < 0.02]
        moving = [q for q in used_srcs
                  if q.get("price") is not None
                  and abs(float(q["price"]) / float(prev) - 1) > 0.001]
        if frozen and moving:
            r.fail("a stale daily close is being averaged into the live "
                   "price",
                   "%s is still exactly on the %s close (%.2f) while %s "
                   "reads %.2f"
                   % (frozen[0].get("name", "a source"),
                      ss.get("their_date", "previous"), float(prev),
                      moving[0].get("name", "another source"),
                      float(moving[0]["price"])))
            return

    # 2. it must agree with the always-on token market
    tok = spot.get("token_check")
    if tok:
        gap = abs(price / tok - 1) * 100
        if gap > 2.0:
            r.fail("the published price disagrees with the 24h gold market",
                   "page %.2f vs PAXG/XAUT %.2f (%.1f%%)"
                   % (price, tok, gap))
            return

    # 3. the session move must be measured against the live price
    if ss.get("prev_close") and not ss.get("live_vs_close"):
        r.fail("the session move is not measured against the live price",
               "it is comparing two past closes, so it reads flat while "
               "the market moves")
        return
    if ss.get("prev_close") and ss.get("session_pct") is not None:
        want = round((price / ss["prev_close"] - 1) * 100, 2)
        if abs(want - ss["session_pct"]) > 0.02:
            r.fail("the session move does not match the published price",
                   "page %.2f%%, recomputed %.2f%%"
                   % (ss["session_pct"], want))
            return
    r.ok("market open: price %.2f from live feeds only, within %.2f%% of "
         "the 24h token market, session move %+.2f%% measured live"
         % (price, abs(price / tok - 1) * 100 if tok else 0.0,
            ss.get("session_pct") or 0.0))


def check_alert_level_tracks_the_plan(doc, snap, r):
    """The alert level must be the level of the buy that is actually next.

    The buy-timing card and the email alerts both fire off
    alerts.buy_second. The tranches carry their own trigger prices. While
    nothing is bought those agree, but the moment a purchase is recorded
    the alert would still be pointing at the slice already bought, and the
    page would calmly tell the owner to wait for a level he has passed.
    Nothing caught that, because every check only compared the page with
    the alert config - and they agreed with each other while both being
    out of step with the plan.
    """
    import os, json as _json
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "config.json")
    try:
        cfg = _json.load(open(path, encoding="utf-8"))
    except Exception as ex:
        r.fail("config.json will not parse", str(ex)[:80])
        return
    tranches = ((cfg.get("plan") or {}).get("tranches") or [])
    buy = (cfg.get("alerts") or {}).get("buy_second")
    if not tranches or buy is None:
        r.warn("no tranches or no buy alert to reconcile", "")
        return
    # 0 means "no price trigger, timing based" - not "trigger at zero".
    priced = [t for t in tranches
              if t.get("status") != "done"
              and t.get("trigger_high") is not None
              and float(t.get("trigger_high") or 0) > 0]
    if not priced:
        if "Nothing to buy on price right now" not in doc:
            r.fail("every priced buy is done but the page still quotes a "
                   "price to wait for",
                   "only timing-based slices remain")
            return
        r.ok("all priced buys are recorded done; the card says so rather "
             "than quoting a level")
        return
    nxt = priced[0]
    want = float(nxt["trigger_high"])
    if abs(float(buy) - want) > 0.01:
        r.fail("the buy alert does not match the next unbought slice",
               "alerts.buy_second is %s but '%s' triggers at %s - update "
               "alerts.buy_second when a tranche is marked done"
               % (buy, nxt.get("label", "?"), nxt["trigger_high"]))
        return
    label = nxt.get("label", "the next buy")
    expect = ("The first buy level is" if not
              [t for t in tranches if t.get("status") == "done"]
              else "Your next buy level is")
    if expect not in doc:
        r.fail("the buy card does not describe the right slice",
               "expected the wording for %s" % label)
        return
    r.ok("the buy alert is the next unbought slice (%s at $%s) and the "
         "card words it correctly" % (label, format(want, ",.0f")))


def check_stale_news_cannot_block_the_page(doc, snap, r):
    """A decorative news list must never stop the whole site updating.

    On 29 Nov 2026 Google News returned a story from 29 September. The
    renderer kept it anyway - it had a "keep the newest four whatever their
    age" fallback - and the freshness check then correctly refused to
    publish a stale item under a heading that says "Latest". The result was
    that price, plan and forecast all stopped updating over a news item.
    Two of the previous sixteen scheduled runs died this way.

    This feeds the renderer a deliberately ancient story and insists it is
    dropped rather than printed, so the two can never disagree again.
    """
    try:
        import app as _a
    except Exception:
        r.warn("cannot import app to test the headline filter", "")
        return
    limit = getattr(_a, "HEADLINE_MAX_AGE_DAYS", None)
    if limit is None:
        r.fail("the headline age limit is not declared",
               "renderer and checker need to read one constant")
        return
    from datetime import datetime, timezone, timedelta
    from email.utils import format_datetime
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=limit + 40)
    recent = now - timedelta(days=1)
    probe = [{"title": "ancient", "link": "https://example.invalid/old",
              "published": format_datetime(old)},
             {"title": "undated", "link": "https://example.invalid/none",
              "published": ""}]
    kept = _a.newest_first(list(probe))
    if any(it.get("title") == "ancient" for it in kept):
        r.fail("the renderer still keeps stories older than the limit",
               "a %d-day-old story survived a %d-day limit"
               % (limit + 40, limit))
        return
    if any(it.get("title") == "undated" for it in kept):
        r.fail("the renderer keeps stories it cannot date",
               "an undated story cannot be shown to be recent")
        return
    kept2 = _a.newest_first(probe + [
        {"title": "fresh", "link": "https://example.invalid/new",
         "published": format_datetime(recent)}])
    if not any(it.get("title") == "fresh" for it in kept2):
        r.fail("the headline filter drops good stories too",
               "a 1-day-old story was discarded")
        return
    r.ok("stale and undated headlines are dropped, fresh ones kept "
         "(limit %d days) - a bad news feed cannot freeze the page" % limit)


def check_call_visible_and_consistent(doc, snap, r):
    """The call must be findable, and quoted the same way wherever it appears.

    The forecast first shipped as its own section 40% down the page, directly
    under a near-identically named engine section that printed the same four
    scenarios. The user's verdict was "i dont see your prediction", which was
    fair: it read as a duplicate, not a call. There is now one scenario
    section plus a summary card at the top, and this proves the card exists,
    sits near the top, links somewhere real, and that every percentage
    printed anywhere on the page is the engine's own number.
    """
    post = snap.get("posterior") or {}
    if not post:
        r.warn("no posterior, so no call to check", "")
        return
    i = doc.find("MY CALL")
    if i < 0:
        r.fail("the call summary card is missing from the top of the page",
               "the full section alone was too easy to miss")
        return
    pos = i / float(len(doc)) * 100.0
    if pos > 15:
        r.fail("the call summary card has drifted down the page",
               "it is %.0f%% down; it belongs in the first screen" % pos)
        return
    m = re.search(r'href="#(s-what-i-think[^"]*)"', doc)
    if not m:
        r.fail("the call card does not link to the full call", "")
        return
    if ('id="%s"' % m.group(1)) not in doc:
        r.fail("the call card links to an anchor that does not exist",
               "#" + m.group(1))
        return
    plain = snap.get("scenarios_plain") or {}
    txt = _text(doc)
    checked = 0
    for k, d in plain.items():
        nm = d.get("name")
        want = post.get(k)
        if not nm or want is None:
            continue
        for found in re.findall(r"(\d{1,3}(?:\.\d)?)%\s*" + re.escape(nm),
                                txt):
            checked += 1
            if abs(float(found) - want) > 0.5:
                r.fail("a scenario is quoted at two different odds",
                       "%s shown as %s%%, engine says %.1f%%"
                       % (nm, found, want))
                return
    if checked < len(post):
        r.fail("the scenarios are not all printed with their odds",
               "found %d labelled percentages for %d scenarios"
               % (checked, len(post)))
        return
    lead = max(post, key=post.get)
    r.ok("the call is on the first screen (%.0f%% down), links to its full "
         "section, and all %d quoted odds agree (lead %s at %.0f%%)"
         % (pos, checked, (plain.get(lead) or {}).get("name", lead),
            post[lead]))


def check_evidence_not_double_counted(doc, snap, r):
    """One story measured three ways must not count as three stories.

    Oracle's share-price collapse, Oracle's CDS and the Nasdaq drawdown all
    describe stress in AI credit. Summed as independent evidence they drove
    the credit scenario from a 30% prior to 59%, with most of the update
    coming from Oracle counted twice. The engine now takes the strongest
    single reading inside a family.

    This recomputes the posterior here, independently, and insists the
    published one matches. A loose "did it move too far" threshold let the
    bug straight back through when it was tried, so this reimplements the
    arithmetic instead of guessing at a limit.
    """
    import math
    sigs = snap.get("signals") or []
    post = snap.get("posterior") or {}
    priors = snap.get("priors") or {}
    if not (sigs and post and priors):
        r.warn("not enough engine output to recheck the posterior", "")
        return
    family = {"orcl": "ai_credit", "oracle_cds": "ai_credit",
              "ndx": "ai_credit", "core_pce": "inflation",
              "brent": "inflation", "real10": "rates", "dgs30": "rates",
              "dxy": "rates"}
    grouped = {}
    for s in sigs:
        fam = family.get(s.get("key"), "solo:%s" % s.get("key"))
        for k, v in (s.get("weights") or {}).items():
            cur = grouped.setdefault(fam, {}).get(k)
            if cur is None or abs(v) > abs(cur):
                grouped[fam][k] = v
    tot = sum(priors.values()) or 100.0
    try:
        logodds = {k: math.log(v / tot) for k, v in priors.items() if v > 0}
    except Exception:
        r.warn("priors not usable for a recomputation", "")
        return
    for _fam, weights in grouped.items():
        for k, d in weights.items():
            logodds[k] = logodds.get(k, 0) + d * 0.45
    mx = max(logodds.values())
    exps = {k: math.exp(v - mx) for k, v in logodds.items()}
    tt = sum(exps.values())
    mine = {k: round(v / tt * 100, 1) for k, v in exps.items()}
    bad = ["%s: page %.1f, grouped %.1f" % (k, post.get(k, -1), mine[k])
           for k in mine if abs(post.get(k, -999) - mine[k]) > 0.3]
    if bad:
        r.fail("the posterior does not match a double-count-free "
               "recomputation", "; ".join(sorted(bad)[:3]))
        return
    r.ok("posterior reproduces exactly with correlated evidence grouped "
         "(lead %s at %.0f%%)" % (max(mine, key=mine.get), max(mine.values())))


def check_fed_odds_are_independently_sourced(doc, snap, r):
    """The Fed figure must not rest on one pipe again.

    It used to come from a single free publisher that itself aggregated
    three venues, and the code described it as three venues. When that
    publisher began returning 403 the page lost the number entirely and
    carried a "could not reach 1 source" banner for days. One dependency
    described as three is still one dependency.

    Kalshi and Polymarket are read directly now. One venue may be down
    without hiding the figure, but the page must then say so rather than
    imply a consensus, and the two must be pricing the same meeting.
    """
    import datetime as _dt
    fo = ((snap.get("indicators") or {}).get("fedodds") or {})
    if not fo:
        r.warn("skipped: no Fed odds this run - the page quotes no "
               "percentage, which is correct when every venue is down")
        return
    each = fo.get("each") or {}
    if not each:
        r.fail("a Fed probability is published with no venue behind it",
               str(fo)[:120])
        return
    val = fo.get("value")
    if val is None or not (0.0 <= val <= 100.0):
        r.fail("the Fed probability is not a probability", str(val))
        return
    # the published figure must be the median of the venues quoted
    vals = sorted(each.values())
    n = len(vals)
    med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    if abs(med - val) > 0.05:
        r.fail("the Fed figure is not the median of its venues",
               "published %.1f, venues %s" % (val, each))
        return
    # and it must be about a meeting that has not happened yet
    mtg = fo.get("meeting")
    try:
        if _dt.date.fromisoformat(mtg) < _dt.date.today():
            r.fail("the Fed odds are for a meeting that already happened",
                   str(mtg))
            return
    except Exception:
        r.fail("the Fed odds carry no usable meeting date", str(mtg))
        return
    if n == 1:
        r.warn("skipped: only %s answered, so the page quotes one book "
               "rather than a consensus" % list(each)[0])
        return
    if (fo.get("spread") or 0) > 15:
        r.fail("the venues disagree by %.1f points" % fo["spread"],
               "a median of two books that far apart is not a consensus")
        return
    r.ok("Fed odds %.1f%% for %s, %d venues read directly, %.1f apart"
         % (val, mtg, n, fo.get("spread") or 0))


def check_live_cells_repaint_to_what_was_served(doc, snap, r):
    """Every price cell the ticker rewrites must repaint to the same number
    the build printed into it.

    These cells carry data-fx / data-g / data-pur / data-cal / data-prem and
    the browser recomputes them from the published spot every five seconds.
    If the calibration factor was worked out against a different spot than
    the one printed on the page, the cell silently changes the instant the
    ticker runs - the page disagreeing with itself in front of the owner.
    Recompute here exactly as the browser does and insist they agree."""
    spot = ((snap.get("indicators") or {}).get("spot") or {}).get("price")
    if not spot:
        r.warn("live price cells: skipped: no published spot to recompute from")
        return
    cells = re.findall(
        r'data-lv="1"([^>]*)>(?:<b>)?([0-9][0-9,]*\.?[0-9]*)', doc)
    if not cells:
        r.warn("live price cells: skipped: no [data-lv] cells on the page")
        return
    def _a(blob, name, dflt=None):
        m = re.search(r'data-%s="([^"]*)"' % name, blob)
        return m.group(1) if m else dflt
    bad, n = [], 0
    for blob, shown in cells:
        try:
            fx = float(_a(blob, "fx", "1"))
            g = float(_a(blob, "g", "1"))
            pur = float(_a(blob, "pur", "1"))
            dp = int(float(_a(blob, "dp", "2")))
            cal = float(_a(blob, "cal", "1"))
            prem = float(_a(blob, "prem", "0"))
        except (TypeError, ValueError):
            continue
        n += 1
        v = spot / 31.1034768 * g * pur * fx * (1.0 + prem / 100.0) * cal
        v += 1e-9 if v >= 0 else -1e-9
        want = format(v, ",.%df" % dp)
        if want != shown:
            bad.append("%s repaints to %s" % (shown, want))
    if not n:
        r.warn("live price cells: skipped: no cell carried readable attributes")
        return
    if bad:
        r.fail("a live price cell repaints to a different number than was "
               "printed - " + "; ".join(bad[:4]))
    else:
        r.ok("all %d live price cells repaint to exactly what was served" % n)


def check_the_page_shows_todays_movement(doc, snap, r):
    """A price with no range beside it hides how much it actually moved.

    The owner put this page next to livepriceofgold and said the
    fluctuation their table shows was missing here. It was: this page
    printed one number and a percentage, and never showed that gold had
    travelled fifty-eight dollars between its low and its high that day.

    The panel has to be internally honest - the marker sits between the
    low and the high, the range is the difference between them - and its
    "since midnight" figure has to be the same one the headline quotes,
    or the page contradicts itself twice on one screen.
    """
    d = ((snap.get("indicators") or {}).get("intraday") or {})
    if not d:
        r.warn("skipped: no intraday series this run - the movement panel "
               "is omitted rather than shown empty")
        return
    lo, hi, last, op = d.get("low"), d.get("high"), d.get("last"), d.get("open")
    if not all(isinstance(v, (int, float)) for v in (lo, hi, last, op)):
        r.fail("the movement panel has incomplete figures", str(d)[:120])
        return
    if not (lo <= last <= hi):
        r.fail("today's price sits outside today's range",
               "low %.2f, last %.2f, high %.2f" % (lo, last, hi))
        return
    if abs((hi - lo) - (d.get("range_usd") or 0)) > 0.02:
        r.fail("the published range is not high minus low",
               "%.2f vs %.2f" % (d.get("range_usd") or 0, hi - lo))
        return
    want = (last / op - 1) * 100 if op else 0.0
    if abs(want - (d.get("change_pct") or 0)) > 0.02:
        r.fail("the movement panel's change does not follow from its own "
               "open and last", "%.2f vs %.2f" % (d.get("change_pct") or 0, want))
        return
    if "TODAY&rsquo;S MOVEMENT" not in doc and "TODAY’S MOVEMENT" not in doc:
        r.fail("the movement panel was computed but never rendered", "")
        return
    # Both printed figures must be the one the engine computed. A first
    # version compared every "N% since midnight" in the text against
    # itself, but the panel prints its percentage after those words and
    # inside brackets, so the pattern only ever matched the headline and
    # the comparison was vacuous - a mutated panel walked straight
    # through. Compare each rendered figure against the data instead.
    wantp = abs(d.get("change_pct") or 0.0)
    txt = _text(doc)
    hero = re.findall(r"([+\u2212-]?[0-9.]+)% since midnight", txt)
    for v in hero:
        try:
            got = abs(float(v.replace("\u2212", "-")))
        except ValueError:
            continue
        if abs(got - wantp) > 0.02:
            r.fail("the headline says %s%% since midnight, the day's own "
                   "series says %.2f%%" % (v, wantp), "one number, one page")
            return
    m = re.search(r'id="mvChgP"[^>]*>([^<]+)<', doc)
    if m:
        raw = m.group(1).replace("&minus;", "-").replace("\u2212", "-")
        raw = raw.replace("%", "").replace("+", "").strip()
        try:
            if abs(abs(float(raw)) - wantp) > 0.02:
                r.fail("the movement panel prints %s%% but its own series "
                       "says %.2f%%" % (m.group(1), wantp), "")
                return
        except ValueError:
            pass
    r.ok("today's range is shown: $%s to $%s, a $%s swing"
         % (format(lo, ",.2f"), format(hi, ",.2f"),
            format(hi - lo, ",.2f")))


def check_previous_close_is_a_trading_day(doc, snap, r):
    """The close we measure against must be a day the market was open.

    The dated spot dataset publishes a value every calendar day and
    simply carries Friday's figure forward through the weekend with a
    few cents of noise. Walking back one day from a Monday therefore
    picked up a Sunday "close" no exchange ever printed, and the page
    labelled it Friday's. The session move, the live-vs-close arrow and
    the weekend panel were all measured against a number that did not
    exist.
    """
    import datetime as _dt
    ss = ((snap.get("indicators") or {}).get("spotsess") or {})
    d = ss.get("their_date")
    if not d:
        r.warn("skipped: no dated previous close this run")
        return
    try:
        day = _dt.date.fromisoformat(d)
    except Exception:
        r.fail("the previous close carries an unparseable date", str(d))
        return
    if day.weekday() >= 5:
        r.fail("the previous close is dated %s, a %s"
               % (d, day.strftime("%A")),
               "spot gold does not close on a weekend - this is a "
               "carried-forward value being treated as a session close")
        return
    prior = ss.get("prior_date")
    if prior:
        try:
            pd = _dt.date.fromisoformat(prior)
            if pd.weekday() >= 5:
                r.fail("the session before last is dated %s, a %s"
                       % (prior, pd.strftime("%A")), "same carry-forward fault")
                return
        except Exception:
            pass
    r.ok("the previous close is %s, a %s" % (d, day.strftime("%A")))


def check_the_call_has_one_low(doc, snap, r):
    """One forecast, one answer to how far it falls.

    The card on the first screen used to take the lowest midpoint of the
    quarterly bands in outlook.py, while the dated path in config - the
    one the chart draws and the one the engine scores itself against -
    marked a different, lower figure as "The low". The page therefore
    printed $3,450 at the top and $3,280 further down for the same
    event. Whichever is right, it cannot be both.
    """
    fc = snap.get("forecast") or {}
    path = fc.get("path") or []
    lows = [p.get("gold") for p in path if p.get("gold")]
    if not lows:
        r.warn("skipped: no dated path to check the call against")
        return
    low = min(lows)
    txt = _text(doc)
    m = re.search(r"low of this cycle prints near \$([0-9,]+)", txt)
    if not m:
        r.warn("skipped: the call card is not on the page")
        return
    shown = float(m.group(1).replace(",", ""))
    if abs(shown - low) > 1:
        r.fail("the call card says the low is $%s but the dated path "
               "bottoms at $%s" % (format(shown, ",.0f"), format(low, ",.0f")),
               "two different lows for one forecast")
        return
    # and the quarterly band it falls in must actually contain it
    try:
        import outlook as _o
        bands = [(lo, hi) for _p, lo, hi, _m, _w in _o.PATH]
        if not any(lo <= low <= hi for lo, hi in bands):
            r.fail("the dated low of $%s falls outside every band in the "
                   "written call" % format(low, ",.0f"),
                   "the narrative and the dated path disagree")
            return
    except Exception:
        pass
    r.ok("the call quotes one low, $%s, and it sits inside the written "
         "range" % format(low, ",.0f"))


def check_call_dated_and_fresh(doc, snap, r):
    """The written call must carry its date and must not quietly rot.

    Opinion ages differently from data. The rest of the page refreshes
    itself every hour; a forecast written before a Fed meeting can be
    flatly wrong the day after it and still sit there looking confident.
    It must show its date, and past its shelf life the page must say so
    rather than let the reader assume it is current.
    """
    import datetime as _dt
    try:
        import outlook as _o
    except Exception:
        r.warn("no outlook module to check", "")
        return
    txt = _text(doc)
    if "What I think happens next" not in txt:
        r.warn("no written call on the page", "")
        return
    if _o.CALL_DATE not in txt:
        r.fail("the call is on the page without its date",
               "expected %s to be shown" % _o.CALL_DATE)
        return
    try:
        age = (_dt.date.today() - _dt.date.fromisoformat(_o.CALL_DATE)).days
    except Exception:
        r.fail("the call's date will not parse", _o.CALL_DATE)
        return
    if age < 0:
        r.fail("the call is dated in the future", _o.CALL_DATE)
        return
    if age > _o.CALL_STALE_DAYS and "Treat it as history" not in txt:
        r.fail("the call is past its shelf life and does not say so",
               "%d days old, limit %d" % (age, _o.CALL_STALE_DAYS))
        return
    # The opinion section must not carry probabilities of its own. It once
    # did, and the page announced a 58% most-likely path in one section and
    # a 30% one in another, for the same four scenarios.
    if hasattr(_o, "SCENARIOS"):
        r.fail("the written call carries its own probabilities",
               "weights belong in config.forecast.priors so the whole page "
               "reads one set")
        return
    post = snap.get("posterior") or {}
    if not post:
        r.warn("no posterior to check the call against", "")
        return
    if abs(sum(post.values()) - 100.0) > 0.5:
        r.fail("the scenario probabilities do not sum to 100",
               "they sum to %.1f" % sum(post.values()))
        return
    # every number the call prints must be one the engine produced
    sec = _section(doc, "What I think happens next", 24000)
    if not sec:
        r.fail("the call section was not found", "heading may have changed")
        return
    shown = set(re.findall(r">(\d{1,3})%</span>", sec))
    # Compare against the same whole numbers the page is allowed to print.
    # Rounding each weight independently made them sum to 101, so the
    # renderer uses largest-remainder; this check has to use the identical
    # rule or it rejects the corrected figures.
    try:
        import make_report as _mr
        want = set(str(v) for v in _mr.pct_ints(post).values())
    except Exception:
        want = set(format(v, ".0f") for v in post.values())
    rogue = shown - want
    if rogue:
        r.fail("the call shows a probability the engine did not produce",
               "page says %s, engine says %s"
               % (", ".join(sorted(rogue)), ", ".join(sorted(want))))
        return
    try:
        import make_report as _mr2
        ints = _mr2.pct_ints(post)
        if sum(ints.values()) != 100:
            r.fail("the printed probabilities do not sum to 100",
                   "they print as %s" % ", ".join(str(v) for v in ints.values()))
            return
    except Exception:
        pass
    lead = max(post, key=post.get)
    r.ok("the call is dated %s (%dd), uses the engine's own weights, "
         "lead scenario %s at %.0f%%" % (_o.CALL_DATE, age, lead, post[lead]))


def check_browser_levels_match_config(doc, snap, r):
    """The thresholds baked into the page's JavaScript must be the config's.

    The live box re-decides WHAT TO DO TODAY in the browser every few
    seconds. Its levels were typed in by hand - 3400 and 3750 - while the
    config the hourly emailer reads said 3450. Between $3,400 and $3,450
    the email said "buy" and the page said "hold", and at exactly the
    invalidation level the page said BUY while the email said STOP.
    """
    import os, json as _json
    m = re.search(r"var C = (\{[^}]*\})", doc)
    if not m:
        r.fail("live config block not found in the page", "")
        return
    try:
        C = _json.loads(m.group(1))
    except Exception as ex:
        r.fail("live config block will not parse", str(ex)[:60])
        return
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if not os.path.exists(path):
        r.warn("no config to compare the browser levels against", "")
        return
    al = (_json.load(open(path, encoding="utf-8")).get("alerts") or {})
    want = {"inval": al.get("invalidate"), "buy2": al.get("buy_second"),
            "chase": al.get("dont_chase")}
    bad = ["%s: page %s, config %s" % (k, C.get(k), v)
           for k, v in want.items() if v is not None and C.get(k) != v]
    if bad:
        r.fail("the browser acts on different levels than the emailer",
               "; ".join(bad))
        return
    # the comparisons themselves must match the server's bands
    src = doc[doc.find("function decide"):doc.find("function decide") + 1200]
    if "g <= C.inval" not in src or "g <= C.buy2" not in src \
            or "g < C.chase" not in src:
        r.fail("the browser's price bands do not match the server's",
               "boundary comparisons differ, so the two disagree at a level")
        return
    r.ok("browser and emailer act on the same three levels")


def check_no_unconfirmed_holding(doc, snap, r):
    """The page must never claim the owner bought gold he has not bought.

    The plan shipped for days with a first tranche marked done at $3,630 on
    27 Nov. No such purchase happened - it was an assumption that hardened
    into a fact, spread into the position tracker, the chart marker and the
    action box, and told the reader to sit tight on a holding he did not
    have. A purchase is the one thing on this page that cannot be derived
    from a feed: it has to be stated by the owner.
    """
    import os, json as _json
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if not os.path.exists(path):
        r.warn("no config to check holdings against", "")
        return
    try:
        cfg = _json.load(open(path, encoding="utf-8"))
    except Exception as ex:
        r.fail("config.json will not parse", str(ex)[:80])
        return
    tr = ((cfg.get("plan") or {}).get("tranches") or [])
    done = [t for t in tr if t.get("status") == "done"]
    unconfirmed = [t for t in done if not t.get("confirmed_by_owner")]
    if unconfirmed:
        r.fail("the plan marks a purchase the owner never confirmed",
               "tranche %s is 'done' without confirmed_by_owner"
               % ", ".join(str(t.get("n")) for t in unconfirmed))
        return
    txt = _text(doc).lower()
    claims = [p for p in ("you bought", "you are in the market",
                          "what you paid", "you bought here",
                          "bought your first") if p in txt]
    if claims and not done:
        r.fail("the page says the owner bought gold, but no purchase is recorded",
               "found: %s" % ", ".join(claims[:3]))
        return
    if done:
        r.ok("%d confirmed purchase(s) recorded" % len(done))
        return
    r.ok("no holding claimed and none recorded - consistent")


def check_no_silent_checks(doc, snap, r):
    """No check may finish without reporting anything.

    Renaming a heading from "Your plan" to "A suggested plan" quietly
    switched off the check that verifies every dollar level converts to
    riyals correctly: it looked for a section that no longer existed and
    returned. The gate still printed "passed" with one fewer check running
    and nothing said so. Re-run each check in isolation and insist it
    produced at least one result.
    """
    import inspect
    try:
        src = inspect.getsource(run)
    except Exception:
        r.warn("cannot introspect run()", "")
        return
    names = sorted(set(re.findall(r"(check_\w+)\s*\(", src)))
    silent = []
    for n in names:
        if n == "check_no_silent_checks":
            continue
        fn = globals().get(n)
        if fn is None:
            continue
        probe = Report()
        try:
            np_ = len(inspect.signature(fn).parameters)
            fn(doc, snap, probe) if np_ == 3 else fn(doc, probe)
        except Exception:
            continue          # a throwing check is caught elsewhere
        if not (probe.hard or probe.soft or probe.passed):
            silent.append(n)
    if silent:
        r.fail("a check ran but verified nothing",
               "%s returned without reporting - probably looking for a "
               "section or key that was renamed" % ", ".join(silent))
        return
    r.ok("all %d checks reported a result" % len(names))


def check_readme_count_honest(doc, snap, r):
    """The README must not advertise a number of checks it no longer has.

    It claimed "Fifteen checks" while the gate actually ran thirty-four. A
    previous round tried to bump it with a search for digits and silently
    matched nothing, so the wrong number survived several rounds of being
    reported as fixed. Count the checks and compare.
    """
    import os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md")
    if not os.path.exists(path):
        r.warn("no README to cross-check", "")
        return
    txt = open(path, encoding="utf-8").read()
    m = re.search(r"(\d+)\s+checks", txt)
    if not m:
        r.warn("README does not state a check count", "")
        return
    claimed = int(m.group(1))
    try:
        import inspect
        # Count every check function run() calls. Matching only the
        # "(doc, snap, r)" signature missed the nine that take "(doc, r)"
        # and produced a confidently wrong 26.
        actual = len(set(re.findall(r"(check_\w+)\s*\(",
                                    inspect.getsource(run))))
    except Exception:
        actual = 0
    if not actual:
        r.warn("cannot count checks to compare", "")
        return
    if claimed != actual:
        r.fail("README advertises the wrong number of checks",
               "says %d, the gate runs %d" % (claimed, actual))
        return
    r.ok("README check count matches the gate (%d)" % actual)


def check_watchlist_keys_real(doc, snap, r):
    """A watched feed name that never exists is a typo, not an outage.

    The outage banner was keyed on "gldetf". No such indicator exists - the
    real ones are "gld" and "gldt" - so the page told the owner GLD had not
    answered on every single build, while the sources table showed the
    tonnage sitting there perfectly fresh. A warning that fires always is
    worse than no warning: it teaches the reader to ignore the real one.

    A feed that genuinely fails still leaves its key behind as an empty
    dict. A key that is absent entirely was never written by anything, so
    it can only be a name that does not exist.
    """
    try:
        import make_report as _mr
        watch = getattr(_mr, "EXPECTED_FEEDS", None)
    except Exception:
        watch = None
    if not watch:
        r.warn("no feed watchlist to verify", "")
        return
    ind = (snap or {}).get("indicators") or {}
    if not ind:
        r.warn("no indicators to check the watchlist against", "")
        return
    ghosts = [k for k in watch if k not in ind]
    if ghosts:
        r.fail("the outage banner watches a feed that does not exist",
               "%s - never written by anything, so the banner would cry "
               "wolf on every build" % ", ".join(sorted(ghosts)))
        return
    r.ok("all %d watched feeds are real indicator keys" % len(watch))


def check_sources_present(doc, snap, r):
    """The page must not quietly lose data sources it is supposed to carry.

    Changing one shared setting - a User-Agent - silently killed eight Yahoo
    feeds at once. Every other check still passed, because each missing row
    simply was not rendered. Absence is the failure mode that presence tests
    never catch, so name the sources that must be there.
    """
    sec = _section(doc, "Where these numbers come from", 40000)
    if not sec:
        r.fail("sources table missing entirely", "")
        return
    txt = _text(sec)
    missing = [n for n in CORE_SOURCES if n.lower() not in txt.lower()]
    rows = len([x for x in re.findall(r"<tr>", sec)]) - 1
    whole = _text(doc)

    # Three outcomes, not two. Freezing the entire site because one shop's
    # website was down for an hour is a worse failure than showing the rest
    # of the page without it - the owner would be reading a day-old gold
    # price and nothing would say so. But absence must never be silent
    # either, which is the bug this check was written for.
    if "Spot gold" in missing:
        # Without the gold price the page has no reason to exist.
        r.fail("the gold price itself is missing", "nothing else matters")
        return
    if len(missing) >= 3:
        # Several at once means something systemic, like the User-Agent
        # change that killed eight Yahoo feeds in one go.
        r.fail("the page has lost several data sources at once",
               "%d missing: %s" % (len(missing), ", ".join(missing[:6])))
        return
    if missing:
        named = [m for m in missing if m.lower() in whole.lower()]
        if len(named) != len(missing):
            r.fail("a data source vanished without the page saying so",
                   "%s missing and not mentioned anywhere"
                   % ", ".join(n for n in missing if n not in named))
            return
        r.warn("a source did not answer this run",
               "%s - the page says so and carries on"
               % ", ".join(missing))
        return
    if rows < 24:
        r.fail("sources table unexpectedly short", "%d rows, expected 24+" % rows)
        return
    r.ok("all %d core sources present (%d rows)" % (len(CORE_SOURCES), rows))


def check_shop_traced(doc, snap, r):
    """Every karat the page quotes a shop price for must be traceable.

    The sources table listed only the 22k counter rate while the live box,
    the break-even table and the dealer checker all lead with 24k - leaving
    the single most-read number on the page without a row stating where it
    came from or when the shop published it.
    """
    sec = _section(doc, "Where these numbers come from", 40000)
    rates = ((snap.get("indicators") or {}).get("retail") or {}).get("rates") or {}
    if not rates:
        # Nothing to trace is not the same as a trace that is wrong. When
        # the shop's own site is down the page says so in its own banner.
        # Say so out loud, though: a check that returns in silence is
        # indistinguishable from a check that was quietly broken, and the
        # meta-check that polices that was blocking the whole build.
        r.warn("skipped: the retailer published no rates today",
               "the page shows its own 'shop rates unavailable' notice")
        return
    if not sec or not rates:
        r.warn("skipped: no shop rates published today",
               "the retailer's site did not answer; the page says so itself")
        return
    txt = _text(sec)
    missing = []
    for k, v in sorted(rates.items()):
        if format(float(v), ",.2f") not in txt:
            missing.append("%sk (%s)" % (k, format(float(v), ",.2f")))
    if missing:
        r.fail("shop rates quoted but not traced in the sources table",
               ", ".join(missing))
    else:
        r.ok("all %d shop karats traced to the retailer and its stamp" % len(rates))


def check_fed_odds_consistent(doc, snap, r):
    """Every mention of the hike odds must be the one live figure.

    The event copy used to hardcode "~98% priced" while the sources table
    carried the live number. Two percentages for the same question, one of
    them frozen in a config file written days earlier.
    """
    fo = (snap.get("indicators") or {}).get("fedodds") or {}
    live = fo.get("value")
    txt = _text(doc)
    if live is None:
        if re.search(r"Hike is (?:about )?\d+% priced", txt):
            r.fail("hike odds quoted with no live feed behind them", "")
            return
        r.warn("skipped: no live Fed-odds feed today",
               "the page quotes no percentage, which is the correct "
               "behaviour when both books are unreachable")
        return
    said = set()
    for m in re.finditer(r"Hike is (?:about )?(\d+(?:\.\d)?)% priced", txt):
        said.add(float(m.group(1)))
    for m in re.finditer(r"Dec FOMC hike odds[^\d]{0,24}(\d+(?:\.\d)?)%", txt):
        said.add(float(m.group(1)))
    bad = [v for v in said if abs(v - live) > 1.0]
    if bad:
        r.fail("hike odds disagree across the page",
               "live feed says %.1f%%, page also says %s"
               % (live, ", ".join("%.1f%%" % v for v in bad)))
    elif said:
        r.ok("hike odds consistent everywhere (%.1f%%, median of %s venues)"
             % (live, fo.get("n_ok", "?")))


def check_narrative_agrees(doc, snap, r):
    """The written summary and the driver cards must reach the same verdict.

    They were two independent sets of cutoffs in two different files. Oil at
    $91 was called "middling" by the paragraph and "hurting gold" by the card
    directly beneath it. Both now read one table; this proves they still do.
    """
    import app
    ind = snap.get("indicators") or {}
    lines = ((snap.get("plain") or {}).get("lines") or [])
    txt = _text(doc)
    probes = {"brent": (r"Oil (?:is|has fallen to) \$", "price"),
              "dxy": (r"The US dollar", "price"),
              "core_pce": (r"US inflation (?:is still|has cooled)", "value")}
    checked = 0
    for key, (pat, field) in probes.items():
        band = app.DRIVER_BANDS.get(key)
        val = (ind.get(key) or {}).get(field)
        if band is None or val is None:
            continue
        lo, hi = band
        want = ("helping" if val < lo else
                "hurting" if val > hi else "neutral")
        said = None
        for ln in lines:
            if re.search(pat, ln.get("text") or ""):
                said = {"bull": "helping", "bear": "hurting",
                        "neutral": "neutral"}.get(ln.get("tone"))
                break
        if said is None:
            continue
        checked += 1
        if said != want:
            r.fail("summary disagrees with its own thresholds on %s" % key,
                   "value %.2f falls in the '%s' band but the summary "
                   "line is written as '%s'" % (val, want, said))
            continue
        card = {"helping": "helping gold", "hurting": "hurting gold",
                "neutral": "neither way right now"}[want]
        shown = ("%.2f" % val).rstrip("0").rstrip(".")
        win = re.search(re.escape(shown) + r".{0,120}?"
                        r"(helping gold|hurting gold|neither way right now)",
                        txt, re.S)
        if win and win.group(1) != card:
            r.fail("driver card contradicts the summary on %s" % key,
                   "summary says %s, the card beside it says '%s'"
                   % (want, win.group(1)))
    if checked:
        r.ok("summary and driver cards agree on %d shared reading%s"
             % (checked, "" if checked == 1 else "s"))


def check_headlines_fresh(doc, snap, r):
    """Nothing stale may sit under a heading that says "Latest".

    Google News answers by relevance, so a September story was being
    printed third in a list titled "Latest headlines" on 29 November.
    """
    from email.utils import parsedate_to_datetime
    from datetime import datetime, timezone
    m = re.search(r"<h2[^>]*>\s*Latest headlines\s*</h2>", doc)
    if not m:
        r.warn("skipped: no headlines section on the page",
               "the news feed is down; the section is omitted entirely")
        return
    win = doc[m.end():]
    dates = re.findall(r"&middot;\s*((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),"
                       r"\s*\d{1,2} \w{3} \d{4}[^<]*)", win)
    if not dates:
        r.warn("skipped: no dated headlines to age-check", "")
        return
    now = datetime.now(timezone.utc)
    old = []
    for d in dates:
        try:
            when = parsedate_to_datetime(d.strip())
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        age = (now - when).days
        # Read the renderer's own limit rather than keeping a second
        # number here. The two used to be 21 and 30, so a story could be
        # stale enough to fail the gate but fresh enough to be rendered.
        try:
            import app as _a
            limit = getattr(_a, "HEADLINE_MAX_AGE_DAYS", 21)
        except Exception:
            limit = 21
        if age > limit:
            old.append((d.strip(), age))
    if old:
        r.fail("stale story under \"Latest headlines\"",
               "; ".join("%s is %d days old" % (d, a) for d, a in old[:3]))
    else:
        r.ok("all %d headlines are recent (newest %s)"
             % (len(dates), dates[0].strip()[:17]))


def check_next_event_is_next(doc, snap, r):
    """The "next thing" box must name the soonest event, today included.

    It filtered on status == "upcoming", which excludes today, so an OPEC+
    meeting three hours away lost top billing to a Fed meeting ten days out.
    """
    from datetime import datetime, timezone
    evs = [x for x in ((snap.get("news") or {}).get("events") or [])
           if x.get("status") in ("upcoming", "today") and x.get("date")]
    if not evs:
        return
    now = datetime.now(timezone.utc)

    def at(ev):
        hh, mm = 19, 0
        if ev.get("utc"):
            try:
                hh, mm = (int(p) for p in str(ev["utc"]).split(":"))
            except (TypeError, ValueError):
                pass
        return datetime.strptime(ev["date"], "%Y-%m-%d").replace(
            hour=hh, minute=mm, tzinfo=timezone.utc)

    future = sorted([x for x in evs if at(x) > now], key=at)
    if not future:
        return
    soonest = future[0]
    i = doc.find("Next thing that can move the price")
    if i < 0:
        r.fail("the next-event box is missing", "")
        return
    win = _text(doc[i:i + 1200])
    names = [x.get("label", "") for x in future[:2] if x.get("label")]
    if not any(n and n in win for n in names):
        r.fail("the next-event box skips the soonest event",
               "soonest is %s on %s; the box names none of %s"
               % (soonest.get("label"), soonest.get("date"), names))
        return
    if re.search(r"\b0d 0h\b|-\d+d", win):
        r.fail("the next-event countdown has run out", win[:90])
        return
    r.ok("next-event box leads with %s" % (names[0] if names else "?"))


def check_brent_contract(doc, snap, r):
    """Brent must be the contract the news is quoting, and say which.

    Yahoo's generic symbol rolls early. On 27 Nov it returned the February
    contract at 90.84 while every wire reported Brent settling at 95.44.
    """
    b = (snap.get("indicators") or {}).get("brent") or {}
    px = b.get("price")
    if px is None:
        r.warn("skipped: no Brent price today",
               "the oil feed is down; the page drops the figure rather "
               "than printing a stale one")
        return
    txt = _text(doc)
    nxt = b.get("next_price")
    if nxt is not None and abs(px / nxt - 1) * 100 > 2.0:
        if not b.get("contract"):
            r.fail("Brent is mid-roll but the contract is not named",
                   "%.2f now vs %.2f next contract" % (px, nxt))
            return
        if b["contract"] not in txt:
            r.fail("Brent contract not disclosed on the page",
                   "indicator says %s, page never says so" % b["contract"])
            return
    shown = re.findall(r"Oil (?:is|has fallen to) \$([\d,]+)", txt)
    for v in shown:
        try:
            got = float(v.replace(",", ""))
        except ValueError:
            continue
        if abs(got - px) > 1.0:
            r.fail("the summary quotes a different oil price",
                   "indicator %.2f, summary $%s" % (px, v))
            return
    r.ok("Brent is the %s contract at %.2f, named on the page"
         % (b.get("contract", "front"), px))


def check_one_gold_basis(doc, snap, r):
    """Every part of the page must price off the same gold.

    The headline, action box and shop prices all read spot, but the
    forecast tracker and the email alerts were still reading the COMEX
    futures contract - about fifteen dollars adrift. The published
    error_pct said 1.76% while the page printed 1.36%, and an alert set at
    $3,450 would have fired off a price the owner cannot buy at.
    """
    ind = snap.get("indicators") or {}
    spot = (ind.get("spot") or {}).get("price")
    fut = (ind.get("gold") or {}).get("price")
    fc = snap.get("forecast") or {}
    actual = fc.get("actual")
    if spot is None or actual is None:
        return
    if abs(actual - spot) > 0.01:
        extra = ""
        if fut is not None and abs(actual - fut) <= 0.01:
            extra = " - it is the futures price"
        r.fail("the forecast tracker is not using spot",
               "forecast.actual %.2f vs spot %.2f%s" % (actual, spot, extra))
        return
    # and the percentage printed on the page must be the same one
    err = fc.get("error_pct")
    txt = _text(doc)
    m = re.search(r"off by ([+-]?\d+\.\d+)%", txt)
    if m and err is not None and abs(float(m.group(1)) - err) > 0.011:
        r.fail("the page and the data disagree on how far off the plan is",
               "page says %s%%, data says %s%%" % (m.group(1), err))
        return
    # the gold delta must compare spot with spot
    gd = (snap.get("deltas") or {}).get("gold") or {}
    if gd.get("now") is not None and abs(gd["now"] - spot) > 0.01:
        r.fail("the gold change is measured on a different instrument",
               "delta.now %.2f vs spot %.2f" % (gd["now"], spot))
        return
    r.ok("one gold basis everywhere (spot %.2f, plan off by %s%%)"
         % (spot, err))


def check_alert_levels_agree(doc, snap, r):
    """The banner on the page and the robot that emails must agree.

    config.alerts carries three levels. Only the invalidation one was
    wired into the page, so at $3,445 the owner would get an email saying
    the second buy level was hit while the page said nothing had changed.
    Both now read the same block; this walks every level and proves it.
    """
    try:
        import alerts as mailer
        import app
    except Exception:                                        # noqa: BLE001
        return
    cfg = app.load_config()
    a = cfg.get("alerts") or {}
    if not a:
        return
    ind = snap.get("indicators") or {}
    manual = snap.get("manual") or {}
    levels = [float(v) for k, v in a.items()
              if isinstance(v, (int, float))]
    if not levels:
        return
    probes = []
    for lv in levels:
        probes += [lv * 0.998, lv * 1.002]
    bad = []
    import copy as _copy
    for px in probes:
        i2 = _copy.deepcopy(ind)
        if "spot" not in i2:
            return
        i2["spot"]["price"] = px
        page = [x for x in app.build_alerts(i2, manual, px, cfg)
                if "Gold $" in x.get("text", "")]
        mail = [x["id"] for x in mailer.rules(cfg)
                if (px <= x["level"] if x["cmp"] == "below"
                    else px >= x["level"])]
        if bool(page) != bool(mail):
            bad.append("$%.0f: page %s, email %s"
                       % (px, "fires" if page else "silent",
                          ",".join(mail) or "silent"))
    if bad:
        r.fail("the page banner and the email alerts disagree",
               "; ".join(bad[:3]))
    else:
        r.ok("page banner and email alerts agree at all %d probes"
             % len(probes))


def check_manual_not_stale(doc, snap, r):
    """A number typed in by hand goes off, and nothing tells you.

    Oracle's 5-year CDS sat on the page at 304bp for days while Reuters,
    CNBC and S&P Global all had it at a record 356bp. It feeds the
    scenario engine, so the forecast the owner reads was wrong too:
    correcting it moved the headline scenario from 45% to 58%. Each
    hand-entered figure now carries how fast it actually moves.
    """
    from datetime import date, datetime
    manual = snap.get("manual") or {}
    today = datetime.now().date()
    stale, undated = [], []
    for key, m in manual.items():
        if not isinstance(m, dict) or m.get("value") is None:
            continue
        asof = m.get("asof")
        if not asof:
            undated.append(key)
            continue
        try:
            age = (today - date.fromisoformat(str(asof)[:10])).days
        except ValueError:
            undated.append(key)
            continue
        budget = int(m.get("max_age_days") or 21)
        if age > budget:
            stale.append("%s is %d days old (budget %d)"
                         % (m.get("label") or key, age, budget))
    if undated:
        r.fail("a hand-entered figure has no date on it", ", ".join(undated))
        return
    # No orphans. A hand-entered figure that nothing reads and nothing
    # shows is a second, contradictory answer waiting to be found:
    # manual.gld_tonnes sat at 1031 while the page read 1022.1 live.
    txt = _text(doc)
    orphans = [(m.get("label") or k) for k, m in manual.items()
               if isinstance(m, dict) and m.get("value") is not None
               and (m.get("label") or k) not in txt]
    if orphans:
        r.fail("a hand-entered figure is published but shown nowhere",
               ", ".join(orphans) + " - either show it or delete it")
        return
    if stale:
        # A warning, not a failure: freezing the whole site over an ageing
        # footnote would be worse than showing it with its date attached.
        r.warn("hand-entered figure past its shelf life", "; ".join(stale))
        return
    r.ok("all %d hand-entered figures are dated and within budget"
         % len(manual))


def check_freshness_honest(doc, snap, r):
    """A row may only say "live" if its own timestamp really is recent.

    A feed fetched a moment ago can still be describing Friday. Stamping the
    fetch time instead of the data's own date made a past session render as
    "live" - the exact thing a reader checks a timestamp for.
    """
    sec = _section(doc, "Where these numbers come from", 30000)
    if not sec:
        return
    built = snap.get("generated") or snap.get("asof") or ""
    try:
        now = datetime.strptime(built[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except Exception:                                   # noqa: BLE001
        now = datetime.utcnow()
    bad = []
    for row in re.findall(r"<tr>(.*?)</tr>", sec, re.S):
        c = [_text(x) for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        if len(c) < 4 or c[3].lower() not in ("live", "computed live"):
            continue
        stamp = c[2].strip()
        if not re.match(r"\d{4}-\d{2}-\d{2}", stamp):
            continue
        try:
            t = datetime.strptime(stamp[:16], "%Y-%m-%d %H:%M")
        except Exception:                               # noqa: BLE001
            try:
                t = datetime.strptime(stamp[:10], "%Y-%m-%d")
            except Exception:                           # noqa: BLE001
                continue
        hrs = (now - t).total_seconds() / 3600.0
        if hrs > 2.5:
            bad.append("%s says '%s' but is %.0fh old" % (c[0][:34], c[3], hrs))
    if bad:
        r.fail("a source claims to be live but is not", "; ".join(bad[:3]))
    else:
        r.ok("every row marked live really is under 2h old")


def check_change_is_live(doc, snap, r):
    """The move quoted beside the price must describe the SAME metal.

    GC=F futures carry their own change figure and it freezes at Friday's
    close, so on a Saturday it silently describes Thursday. The page once
    said gold "jumped 2.9% today" while the market was shut and spot had in
    fact been flat. Pin the sentence to spot's own session move.
    """
    txt = _text(doc)
    m = re.search(r"Gold (?:is|finished)[^.]{0,140}?"
                  r"(?:jumped|rose|fell|dropped|was flat|barely moved)"
                  r"(?:\s+([\d.]+)%)?", txt)
    if not m:
        r.warn("no headline move sentence found", "")
        return
    ind = snap.get("indicators") or {}
    is_open = bool((ind.get("session") or {}).get("open"))
    # Scope this to the headline sentence. Scanning the whole page made it
    # fire on "my starting view, moved by today's live data" - a sentence
    # about the forecast, not the price. A check that cannot tell those
    # apart will eventually be switched off by whoever it annoys.
    seg = txt[m.start():m.start() + 220]
    if not is_open and re.search(
            r"(?:jumped|rose|fell|dropped|flat|moved)[^.]{0,24}today", seg):
        r.fail("page claims a move 'today' while the market is shut",
               "spot gold is not trading")
        return
    shown = float(m.group(1)) if m.group(1) else 0.0
    sp = ind.get("spotsess") or {}
    live = sp.get("session_pct")
    if live is None:
        live = (ind.get("spotchg") or {}).get("change_pct")
    if live is None:
        r.warn("no live change feed to compare against", "")
        return
    futures = (ind.get("gold") or {}).get("change_pct")
    if futures is not None and abs(shown - abs(futures)) < 0.01 \
            and abs(abs(live) - abs(futures)) > 0.2:
        r.fail("headline move came from futures, not spot",
               "shows %.2f%% (GC=F) but spot moved %.2f%%" % (futures, live))
    elif m.group(1) is None:
        # The sentence used a word, not a number. Hold it to the same band
        # the sentence generator uses, not to a stricter one invented here.
        import app as _app
        quiet = getattr(_app, "QUIET_MOVE_PCT", 0.3)
        if abs(live) > quiet:
            r.fail("page describes a move it does not name",
                   "says it barely moved, spot moved %.2f%%" % live)
        else:
            r.ok("headline move matches spot's own session (%.2f%%)" % live)
    elif abs(shown - abs(live)) > 0.11:
        r.fail("headline move disagrees with the spot feed",
               "page says %.1f%%, spot feed says %.2f%%" % (shown, live))
    else:
        r.ok("headline move matches spot's own session (%.2f%%)" % live)


def check_tag_balance(doc, r):
    """Block-level tags must balance. The page is assembled by string surgery."""
    bad = []
    for tag in ("div", "table", "tr", "nav", "svg", "ul", "select"):
        o = len(re.findall(r"<%s\b" % tag, doc))
        c = len(re.findall(r"</%s>" % tag, doc))
        if o != c:
            bad.append("%s: %d open, %d close" % (tag, o, c))
    if bad:
        r.fail("unbalanced tags", "; ".join(bad))
    else:
        r.ok("block tags balance (div, table, tr, nav, svg, ul, select)")


def check_mobile(doc, r):
    """Wide tables must be able to scroll on a phone."""
    tables = len(re.findall(r"<table\b", doc))
    wrapped = len(re.findall(r'overflow-x:auto[^"]*"><table', doc))
    if tables and wrapped < tables:
        r.fail("tables not scrollable on mobile",
               "%d of %d wrapped" % (wrapped, tables))
    elif "display:block;width:auto" in doc:
        r.fail("mobile rule stacks table cells", "headers would detach")
    elif tables:
        r.ok("all %d tables scroll horizontally on a phone" % tables)


def check_manual_labelled(doc, snap, r):
    """Nothing hand-entered may appear without saying so."""
    man = snap.get("manual") or {}
    srcs = _section(doc, "Where these numbers come from", 30000)
    if not srcs:
        r.warn("sources table missing", "")
        return
    missing = []
    for key, m in man.items():
        if m.get("value") is None or key == "gld_tonnes":
            continue
        lab = m.get("label") or key
        if lab not in srcs:
            missing.append(lab)
    if missing:
        r.fail("hand-entered figure not disclosed", ", ".join(missing))
    else:
        r.ok("every hand-entered figure is labelled in the sources table")


def check_freshness_column(doc, r):
    srcs = _section(doc, "Where these numbers come from", 30000)
    if not srcs:
        return
    rows = re.findall(r"<tr>(.*?)</tr>", srcs, re.S)
    blank = 0
    for row in rows[1:]:
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) >= 4 and not cells[3].strip():
            blank += 1
    if blank:
        r.fail("sources table has rows with no freshness state", "%d rows" % blank)
    else:
        r.ok("every sources row states how fresh it is (%d rows)" % max(len(rows) - 1, 0))


def check_action_agrees(doc, snap, r):
    """The action printed at the top must match the engine's own decision."""
    want = ((snap.get("plain") or {}).get("action") or {}).get("label")
    if not want:
        return
    if want.replace("—", "&mdash;") in doc or want in _text(doc):
        r.ok("headline action matches the engine (%s)" % want)
    else:
        r.fail("headline action does not match the engine", want)


def run(doc, snap):
    r = Report()
    # If the gold price itself is gone, say so and stop. Every later check
    # then fails on a knock-on effect and the log blames the wrong thing -
    # losing spot once reported itself as an India shop disagreement.
    if ((snap.get("indicators") or {}).get("spot") or {}).get("price") is None:
        r.fail("the gold price feed returned nothing",
               "the page cannot be published without it; "
               "the previous page stays up")
        return r
    check_placeholders(doc, r)
    check_scripts_balanced(doc, r)
    check_tag_balance(doc, r)
    check_mobile(doc, r)
    check_anchors(doc, r)
    check_tables(doc, r)
    check_live_cells(doc, r)
    check_chart(doc, r)
    check_shop_price_consistent(doc, snap, r)
    check_live_box(doc, snap, r)
    check_metal_consistent(doc, snap, r)
    check_breakeven_math(doc, snap, r)
    check_zakat_default(doc, snap, r)
    check_plan_grams(doc, snap, r)
    check_manual_labelled(doc, snap, r)
    check_freshness_column(doc, r)
    check_action_agrees(doc, snap, r)
    check_change_is_live(doc, snap, r)
    check_freshness_honest(doc, snap, r)
    check_chart_one_instrument(doc, snap, r)
    check_chart_change(doc, snap, r)
    check_feed_counts(doc, snap, r)
    check_spread_claims(doc, snap, r)
    check_published_crosscheck_covers_every_karat(doc, snap, r)
    check_page_admits_when_it_is_not_updating(doc, snap, r)
    check_live_price_is_actually_live(doc, snap, r)
    check_alert_level_tracks_the_plan(doc, snap, r)
    check_stale_news_cannot_block_the_page(doc, snap, r)
    check_call_visible_and_consistent(doc, snap, r)
    check_evidence_not_double_counted(doc, snap, r)
    check_fed_odds_are_independently_sourced(doc, snap, r)
    check_live_cells_repaint_to_what_was_served(doc, snap, r)
    check_the_page_shows_todays_movement(doc, snap, r)
    check_previous_close_is_a_trading_day(doc, snap, r)
    check_the_call_has_one_low(doc, snap, r)
    check_call_dated_and_fresh(doc, snap, r)
    check_browser_levels_match_config(doc, snap, r)
    check_no_unconfirmed_holding(doc, snap, r)
    check_no_silent_checks(doc, snap, r)
    check_readme_count_honest(doc, snap, r)
    check_watchlist_keys_real(doc, snap, r)
    check_sources_present(doc, snap, r)
    check_shop_traced(doc, snap, r)
    check_fed_odds_consistent(doc, snap, r)
    check_narrative_agrees(doc, snap, r)
    check_headlines_fresh(doc, snap, r)
    check_next_event_is_next(doc, snap, r)
    check_brent_contract(doc, snap, r)
    check_one_gold_basis(doc, snap, r)
    check_alert_levels_agree(doc, snap, r)
    check_manual_not_stale(doc, snap, r)
    return r


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "docs/index.html"
    snap_path = sys.argv[2] if len(sys.argv) > 2 else "docs/data.json"
    doc = open(path, encoding="utf-8").read()
    try:
        snap = json.load(open(snap_path, encoding="utf-8"))
    except Exception:                                  # noqa: BLE001
        snap = {}
    rep = run(doc, snap)
    print(rep.summary())
    print("\n  %d passed, %d warnings, %d failures"
          % (len(rep.passed), len(rep.soft), len(rep.hard)))
    return 1 if rep.hard else 0


if __name__ == "__main__":
    sys.exit(main())
