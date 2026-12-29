"""Resolution window (start, end) parsed from a market's rules text.

Why: two markets can ask the same question over DIFFERENT windows.
Kalshi "hurricane landfall in Hawaii" counts landfalls "during the 2026
hurricane season" (ends Nov 30); Polymarket counts "between market creation
and December 31, 2026". A YES+NO basket is only a hedge if the YES leg's
window CONTAINS the NO leg's: then any event that pays the NO side's
counterparty... more simply — whenever the NO leg loses (event happened in
its window) the YES leg wins (same event is inside the YES window too).
Buying YES on the NARROWER window loses both legs when the event lands in
the gap (Hawaii basket, 2026-09-24: YES Kalshi + NO Polymarket).

Only explicit dates are used; unknown bounds ("after issuance", "between
market creation and ...") are treated as unknown and never flag.
"""

import re
from datetime import date, timedelta

_MON = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)"


def _d(m, i=1) -> date | None:
    """The date in groups i (month), i+1 (day), i+2 (year) of match m."""
    try:
        return date(int(m.group(i + 2)), _MON[m.group(i)[:3]], int(m.group(i + 1)))
    except (ValueError, KeyError):
        return None


# FOMC-meeting deadlines (2026-12-28). Polymarket "Fed rate cut by July
# 2027 meeting?" counts cuts until "the completion of the Federal Open
# Market Committee (FOMC) meeting for July 2027, currently scheduled for
# July 27 to 28", and "If no July meeting takes place by August 7, 2027"
# resolves No. The generic reader took that fallback as the end (Aug 7),
# so against Kalshi "Next Fed rate cut? Before Aug 2027" (on or before
# Jul 31) it would allow YES Polymarket: an emergency cut on Jul 30 loses
# both legs. Such a window has an EARLIEST end (the scheduled last day,
# else the 1st of the month) and a LATEST end (the fallback date, else the
# scheduled day, else the month's last day); a YES leg is judged on its
# earliest end and a NO leg on its latest (yes_window_contains_no).
_MONTHS_RX = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_FOMC = re.compile(
    r"\b(?:completion|conclusion|end) of the (?:federal open market committee(?:'s)?\s*(?:\(fomc\)\s*)?|fomc\s+)"
    r"meeting (?:for|in|of|scheduled for)\s+" + _MONTHS_RX + r"\s+(20\d\d)")
_FOMC_SCHED = re.compile(
    r"currently scheduled for\s+" + _MONTHS_RX + r"\s+(\d{1,2})"
    r"(?:\s*(?:to|-|–|and|through)\s*(?:" + _MONTHS_RX + r"\s+)?(\d{1,2}))?")
_FOMC_FALLBACK = re.compile(
    r"\bif no\s+" + _MONTHS_RX + r"\s+meeting\s+(?:takes place|is held|occurs|happens)\s+(?:by|before)\s+" + _DATE)


def _fomc_end(t) -> tuple[date, date] | None:
    """(earliest, latest) end of a window that closes at a named FOMC
    meeting, or None when the text names none."""
    m = _FOMC.search(t)
    if not m:
        return None
    y, mon = int(m.group(2)), _MON[m.group(1)[:3]]
    month_last = (date(y + (mon == 12), mon % 12 + 1, 1) - timedelta(days=1))
    sched = None
    s = _FOMC_SCHED.search(t, m.end())
    if s:
        smon = _MON[(s.group(3) or s.group(1))[:3]]
        try:
            sched = date(y + (smon < mon), smon, int(s.group(4) or s.group(2)))
        except ValueError:
            sched = None
    fb = _FOMC_FALLBACK.search(t)
    fb = _d(fb, 2) if fb else None          # group 1 is the meeting's month
    earliest = sched or date(y, mon, 1)
    latest = max(x for x in (fb, sched, None if sched else month_last) if x)
    return earliest, max(earliest, latest)


def window(text) -> tuple[date | None, date | None]:
    """(start, end) of the resolution window, None where not explicit.
    For a window that closes at an FOMC meeting, end is the EARLIEST it can
    close; window_latest_end gives the latest."""
    return _bounds(text)[:2]


def window_latest_end(text) -> date | None:
    """The latest the window can close: the same as window()'s end except
    for an FOMC-meeting deadline, which can slip to its fallback date."""
    return _bounds(text)[2]


def _bounds(text) -> tuple[date | None, date | None, date | None]:
    """(start, earliest end, latest end)."""
    t = str(text or "").lower()
    start = end = None
    # Start: "between <date> and", "starting <date>", "from <date>"
    m = re.search(r"\b(?:between|starting|beginning|from)\s+" + _DATE, t)
    if m:
        start = _d(m)
    # End: "and|before|by|through|until|no later than <date>" — take the LAST
    ends = [_d(m) for m in re.finditer(
        r"\b(?:and|before|by|through|until|no later than|prior to)\s+(?:\d{1,2}:\d{2}\s*(?:am|pm)?\s*(?:et|pt|utc)?\s+on\s+)?" + _DATE, t)]
    ends = [e for e in ends if e]
    if ends:
        end = ends[-1]
    # A postponement deadline is also an end: Polymarket league futures
    # resolve "Other" if the final is "postponed after June 30, 2027" (a
    # later champion pays only the leg without that cutoff). 2026-10-13.
    m = re.search(r"\b(?:postponed|delayed|rescheduled)\s+(?:to\s+)?(?:after|beyond|past)\s+" + _DATE, t)
    if m and _d(m):
        end = _d(m) if end is None else min(end, _d(m))
    # Seasonal windows: "during the 2026 (Atlantic|Pacific) hurricane season"
    # — NOAA season ends Nov 30 (Atlantic and Central/Eastern Pacific).
    m = re.search(r"during the (20\d\d)\s+(?:atlantic\s+|pacific\s+|central pacific\s+)?hurricane season", t)
    if m:
        season_end = date(int(m.group(1)), 11, 30)
        end = season_end if end is None else min(end, season_end)
    # A calendar year as the only window: Kalshi "Will Trump grant clemency to
    # X in 2027? ... by Donald Trump in 2027 (ET)" states no date at all, so
    # its window read as unknown and the approved pardon family paired it
    # with Polymarket's "between November 12, 2026 and December 31, 2026"
    # as a 15% guaranteed basket (2026-12-28): a 2027 pardon loses both legs.
    # Only Kalshi's window form "in <year> (ET)", only when the text has no
    # explicit date, and only one such year: "wins the Nobel Peace Prize in
    # 2027" or "a primary or caucus in 2028" name the year of an event, not a
    # window, and reading them as one flagged approved award and primary
    # baskets against Polymarket's later "Other" deadlines.
    if start is None and end is None:
        years = set(re.findall(r"\bin (20\d\d) \(et\)", t))
        if len(years) == 1:
            y = int(years.pop())
            start, end = date(y, 1, 1), date(y, 12, 31)
    latest = end
    fomc = _fomc_end(t)
    if fomc:
        # The generic reader's end may be the fallback ("by August 7");
        # it can only make the latest end later, never the earliest.
        end, latest = fomc[0], max(x for x in (fomc[1], latest) if x)
    return start, end, latest


def yes_window_contains_no(yes_text, no_text, slack_days=1,
                           yes_end_fallback=None, no_end_fallback=None, today=None) -> tuple[bool, str]:
    """(ok, why). ok=False when the YES leg's window is provably narrower
    than the NO leg's (the basket can lose both legs).

    *_end_fallback: a hard end date (a Kalshi market's close) used only when
    that leg's rules text states none. The caller passes it for match types
    that skip the human family review (2026-09-25: Kalshi "LA-05 Republican
    nominee?" has no date and closes Nov 2027; Polymarket resolves "Other"
    if no nominee by Nov 3, 2026, and the May 16 primary was still
    unresolved in late September — YES Polymarket + NO Kalshi loses both
    legs if the nominee is named after Nov 3)."""
    ys, ye, _ = _bounds(yes_text)
    ns, _, ne = _bounds(no_text)
    ye = ye or yes_end_fallback
    ne = ne or no_end_fallback
    slack = timedelta(days=slack_days)
    if ye and ne and ye + slack < ne:
        return False, f"YES window ends {ye} before NO window ends {ne}"
    # A later YES start only matters while that gap is still ahead: once
    # it's past, an event inside it would already have settled (or priced
    # at ~0/100) the NO leg, which the settled-one-side / implausible-return
    # checks catch. (2026-09-25: Polymarket "Will Bitcoin dip to $75,000 in
    # September?" counts from its Sep 16 creation, Kalshi from Sep 1.)
    if ys and ns and ys > ns + slack and ys > (today or date.today()):
        return False, f"YES window starts {ys} after NO window starts {ns}"
    return True, ""
