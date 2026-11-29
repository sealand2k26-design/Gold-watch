#!/usr/bin/env python3
"""Build the public website - no server, no sandbox, no preview link.

This imports the same engine the live app uses, pulls the same live data,
and writes one static HTML file to docs/index.html. GitHub Pages serves
that folder for free, and a scheduled GitHub Action re-runs this script
every 15 minutes so the page keeps itself current with nobody watching.

    python3 build_site.py

Why static instead of hosting Flask: a static page cannot crash, costs
nothing, has no cold start, and loads instantly on a phone. The only
thing it gives up is sub-minute freshness, which a three-tranche buyer
does not need.
"""

import json
import os
import sys
import traceback

import app
import make_report

OUT_DIR = os.environ.get("SITE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs"))

FED_FEED = "https://www.federalreserve.gov/feeds/press_monetary.xml"
# "when:7d" is doing real work here. Without it Google News answers by
# relevance, and on 29 Nov 2026 eight of the ten stories it returned were
# over a month old - one was 172 days old. The page then either printed
# September news under a heading that says "Latest", or refused to publish
# at all. With the operator, ten of ten come back inside a week.
WIRE_FEED = ("https://news.google.com/rss/search?"
             "q=%28gold+price+OR+%22federal+reserve%22+OR+brent+crude%29"
             "+when%3A7d"
             "&hl=en-US&gl=US&ceid=US:en")


def safe(fn, fallback, what):
    """Never let one dead feed kill the whole build."""
    try:
        return fn()
    except Exception:                                  # noqa: BLE001
        print("  ! %s failed, continuing without it" % what, file=sys.stderr)
        traceback.print_exc(limit=1, file=sys.stderr)
        return fallback


def main():
    print("building site...")
    snap = app.build_snapshot()

    cfg = app.load_config()
    news = {
        # Sorted and age-filtered: the wire feed answers by relevance, not
        # date, so without this a September story prints under "Latest".
        "fed": safe(lambda: app.newest_first(app.fetch_rss(FED_FEED, 6),
                                             max_age_days=120), [], "fed feed"),
        "wires": safe(lambda: app.newest_first(app.fetch_rss(WIRE_FEED, 10)),
                      [], "news feed"),
        "events": safe(lambda: app.event_calendar(cfg), [], "calendar"),
    }

    # Record this reading BEFORE rendering, so the chart on the page always
    # includes the price printed at the top of that same page. The live app's
    # background logger never runs on GitHub's builder, so without this the
    # history file would be frozen for ever and the chart would be a fossil.
    safe(lambda: app.refresh_spot_daily(), None, "daily spot closes")
    safe(lambda: app.log_history(snap), None, "history log")

    # The gate must be able to see everything the renderer saw. Without
    # this, any check about the event calendar silently did nothing -
    # it looked for snap["news"] and found no such key.
    snap["news"] = news

    doc = make_report.render(snap, news)

    # Nothing is written until the page has checked itself. If a hard check
    # fails we keep the previous page, which is stale but correct, rather than
    # publishing a fresh one that contradicts itself.
    import selftest
    rep = selftest.run(doc, snap)
    print(rep.summary())
    print("  self-test: %d passed, %d warnings, %d failures"
          % (len(rep.passed), len(rep.soft), len(rep.hard)))
    if rep.hard:
        print("  REFUSING TO PUBLISH - the previous page stays up.", file=sys.stderr)
        return 2

    os.makedirs(OUT_DIR, exist_ok=True)
    index = os.path.join(OUT_DIR, "index.html")
    with open(index, "w", encoding="utf-8") as fh:
        fh.write(doc)

    # Machine-readable copy, so the page can be consumed by anything else later.
    with open(os.path.join(OUT_DIR, "data.json"), "w", encoding="utf-8") as fh:
        json.dump(snap, fh, indent=1, sort_keys=True, default=str)

    # Stops GitHub Pages running the output through Jekyll.
    open(os.path.join(OUT_DIR, ".nojekyll"), "w").close()

    gold = (snap["indicators"].get("spot") or snap["indicators"].get("gold") or {}).get("price")
    print("  wrote %s (%d bytes)" % (index, len(doc)))
    print("  gold $%s -> %s" % (gold, snap["plain"]["action"]["label"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
