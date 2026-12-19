"""The 15-minute gold, silver and WTI oil rule (comm-v1). Kalshi settles these markets on Pyth's own price, so the price speed is measured on the very feed that decides them.
The maths is the crypto rule's (quickrule.decide: price, strike, time left and recent speed); only the settings differ: a dearer minimum price, a smaller edge cap and a tighter gap,
because the first week of crypto bets showed the biggest claimed edges lose. Paper money only."""
import fx

ASSETS = ("Gold", "Silver", "WTI Oil")
STAKE, MAX_OPEN, PER_DAY = 25.0, 4, 40
MAX_AGE = 45          # the Pyth price must be at least this fresh (seconds)
SPAN = 3600           # seconds of prices kept


def hours(now):
    """(open, text) for the CME metals and oil futures that Pyth quotes: shut Friday 5 pm to Sunday 6 pm Eastern, and 5 to 6 pm Monday to Thursday."""
    from datetime import datetime, timezone
    t = fx.eastern(datetime.fromtimestamp(now, timezone.utc))
    wd, hr = t.weekday(), t.hour
    if wd == 5 or (wd == 4 and hr >= 17) or (wd == 6 and hr < 18): return False, "Markets closed until Sun 6 PM ET"
    if wd < 4 and hr == 17: return False, "Daily break: markets reopen at 6 PM ET"
    return True, ""
