"""The considered call, written down with a date so it can be marked wrong.

This module deliberately holds NO probabilities. It used to, and the result
was a page that announced a 58% most-likely path in one section and a 30%
one in another, for the same four scenarios. The weights now live in
config.json as `forecast.priors` - my starting view - which the engine
nudges with live data to produce the single posterior the whole page reads.

What lives here is the part a model cannot produce: what each scenario
would feel like, the price path I expect, and the specific observable
events that would prove the call wrong.
"""

CALL_DATE = "2026-11-29"
CALL_STALE_DAYS = 30          # rewrite it after the December FOMC

# Keyed to the engine's scenario letters so the two can never drift apart.
NARRATIVE = {
    "C": "The base case. Two or three more hikes into Q1 2027, real yields "
         "near 3%, a firm dollar and falling oil. Gold bottoms somewhere "
         "near $3,250-3,450 in the first quarter, then recovers through the "
         "second half as the Fed finishes and starts cutting.",
    "B": "Oracle's 5-year CDS is already at a record and CoreWeave's debt "
         "trades at distress levels, and the Fed is tightening into that. "
         "If a large AI borrower cannot refinance, expect a violent "
         "sell-off in everything first - gold included, because margin "
         "calls are paid by selling what is liquid - and then a very fast "
         "move higher as the Fed is forced to cut regardless of inflation. "
         "The dip in this scenario is brief and worth buying.",
    "A": "Core PCE stays above 3%, the Fed goes to 5% or beyond, and no "
         "credit accident arrives to stop it. Gold spends 2027 between "
         "$2,900 and $3,300 and does not recover until 2028. Bank of "
         "America's own stress case, with oil at $150, has gold averaging "
         "$3,500 next year.",
    "D": "Gold goes up without ever giving you the dip: a failed Treasury "
         "auction, the Strait of Hormuz closing properly, or a December dot "
         "plot that says the hiking is over. The patient buyer misses the "
         "entry. This is the risk of waiting, and it is not small.",
}

# (low, high) for the period, and the single number I would be scored on.
PATH = [
    ("December 2026", 3400, 3750, 3650,
     "The hike is priced. The dot plot is the event, not the decision."),
    ("Q1 2027", 3200, 3800, 3450,
     "The low of the whole cycle prints inside this quarter - I expect "
     "about $3,280 in February, basing near $3,450 by the end of March."),
    ("Mid 2027", 3600, 4200, 3900,
     "Base building once the hiking stops."),
    ("End 2027", 4000, 4900, 4400,
     "Recovery, but below the banks' median. Slower than consensus."),
]

# Bank and institution forecasts for end-2027, gathered 27-29 Nov 2026.
CONSENSUS = [
    ("Morgan Stanley", 5250, "top commodity pick for 2027"),
    ("Wells Fargo", 5300, "range $5,200 - $5,400"),
    ("CIBC", 5200, "2027 average"),
    ("UBS", 5000, "December 2027 target, unchanged"),
    ("HSBC", 4825, "2027 average, range $4,300 - $5,300"),
    ("Bank of America", 4813, "2027 average, weak H1 then recovery"),
    ("Reuters poll", 4650, "median of ~30 analysts, October"),
    ("Goldman Sachs", 4650, "cut from $5,400 in October"),
    ("J.P. Morgan", 4600, "Q4 2027, ~30% above spot"),
    ("World Bank", 4250, "2027 annual average"),
    ("RBC", 4225, "central scenario"),
]

TRIGGERS = [
    ("Oracle 5-year CDS holds above 400bp",
     "The credit scenario becomes the base case - and the engine moves it "
     "there on its own, because 400bp is a hard trigger in the signal "
     "table. Stop waiting for $3,450 and buy the first slice, because the "
     "dip that follows will be fast and will not wait for anyone.",
     "#3fb950"),
    ("The Fed raises by 50bp on 9 December, or the dot plot shows a 2027 "
     "terminal rate above 4.75%",
     "The low is lower than I think. Move the first buy down to $3,300 and "
     "be patient.", "#f85149"),
    ("The dot plot shows December was the last hike, or core PCE prints "
     "below 3.0%",
     "The bottom is in and the wait is over. Buy without waiting for "
     "$3,450 - this call is wrong and gold goes through $4,000.", "#58a6ff"),
    ("Central bank buying in Q4 comes in below 200 tonnes",
     "The floor under this market is weaker than everyone assumes. The "
     "engine already demotes the bullish scenarios below 200t. Lower every "
     "target by roughly $300.", "#f85149"),
    ("Hormuz closes, or the Iran war widens",
     "Ignore the plan. Gold gaps up and the entry never comes.", "#e8a33d"),
]
