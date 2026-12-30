"""
Arbitrage scanner across all matched market pairs.

Reads data/processed/matched_pairs.csv and computes:
  - raw gap (abs diff in implied prob)
  - net gap after fees
  - arb type: guaranteed (lock profit both sides) vs one-sided (price discrepancy)
  - stake ratio for guaranteed arb
  - guaranteed return %

Sorted by: guaranteed first, then by settle_date ascending (fastest to resolve).

Fees: basket math (guaranteed / pre-fee, stakes, returns) charges each leg
its platform's real taker fee at the price it trades (utils/fees.py), plus
FEE_SAFETY_MARGIN per basket. The net gap uses the same fees at the display
prices. The flat FEES below apply only when no per-leg fees are passed in.

Output: docs/arb_data.js
"""

import pandas as pd
import numpy as np
import json
import os as _os
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).parent.parent
PROCESSED = ROOT / "data" / "processed"

import sys as _sys_fee
_sys_fee.path.insert(0, str(ROOT))
from utils.fees import (leg_fee, kalshi_spec, polymarket_spec, predictit_spec,
                        FEE_SAFETY_MARGIN)

FEES = {
    # Flat per-platform approximation, NOT the fee used to call a basket
    # guaranteed or for the net gap (that is utils/fees.py, per leg).
    # Only compute_arb's fallback when no leg_fees are passed, and
    # elections.py's first pass, which the depth pass recomputes. A leg with unknown fee parameters falls back
    # to utils.fees.FLAT_FALLBACK instead.
    "kalshi":    0.02,
    "predictit": 0.12,
    "polymarket": 0.02,
}


# Sanity cap on a "guaranteed" return (return on capital, after fees).
# Every guaranteed row above ~15% found in the 2026-09-23/24 audits was a
# mismatched pair (margin bucket vs winner, 2nd place vs win, crossed
# strikes); the verified real ones were 0-5%. Above the cap a row is shown
# as 'unverified' — math kept, but never labelled locked profit.
# Raised 15 -> 25 (2026-10-19, owner's call): of the 33 pairs the 15% cap
# ever held back, 19 are now rejected by the gate, 9 carried other flags and
# the other 5 were match-day soccer games, now caught by `in_play`.
MAX_PLAUSIBLE_RETURN_PCT = 25.0


def in_game_window(game_start, now, cap_hours=8):
    """True during the 8 hours after a game's kickoff. Only those hours:
    some season-long futures carry a gameStartTime months back (Venezuela
    leader 2026-04-17, league winners in February).

    cap_hours=None (2026-11-12) is for single-game markets (match_type
    'game'): once the game has started the basket stays held back until the
    market is gone. The start time is the SCHEDULED one, so a rain-delayed or
    suspended tennis match, a late UFC main event (the card's start time is
    6-7 hours before it) or a game postponed and played later was in play
    after the 8 hours had run out."""
    try:
        t = datetime.fromisoformat(str(game_start).replace("Z", "+00:00"))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    if cap_hours is None:
        return now >= t
    return timedelta(0) <= now - t <= timedelta(hours=cap_hours)


# Polymarket's minimum order (gamma `orderMinSize`; 5 shares on every market
# read 2026-11-12). Fewer contracts than this at the quoted prices cannot be
# bought there, and below it Kalshi's round-up of the fee to the next cent
# (up to 1c an order) is no longer covered by FEE_SAFETY_MARGIN.
MIN_BASKET_CONTRACTS = 5


def _bucket_yes(row):
    """compute_arb's yes_only for a pair row: the side whose bucket contains
    the other's when the two titles' buckets nest (utils.proposition).
    None for a "[flipped]" political row, whose B title is the complement."""
    from utils.proposition import bucket_yes_side
    qa, qb = row.get("question_a", ""), row.get("question_b", "")
    qa = qa if isinstance(qa, str) else ""
    qb = qb if isinstance(qb, str) else ""
    if qb.startswith("[flipped]"):
        return None
    return bucket_yes_side(qa, qb)


def _one_way_note(arb):
    """Explain a nested-bucket basket in its action text: why only one
    direction is offered, and that it can pay $2 (YES on the wider range +
    NO on the narrower pays both legs when the result falls between them)."""
    if arb.get("bucket_yes_leg") and arb.get("arb_type") in ("guaranteed", "pre-fee"):
        arb["action"] += (" (one way only: the YES leg's range contains the NO leg's; pays $2 instead of $1"
                          " if the result is inside the YES range but outside the NO range)")
    return arb


def below_min_size(basket_size, minimum=MIN_BASKET_CONTRACTS):
    """True when the size fillable at the quoted prices on both legs is known
    and smaller than the smallest order worth placing."""
    try:
        s = float(basket_size)
    except (TypeError, ValueError):
        return False
    return s == s and s < minimum


def annualized_return_pct(return_pct, days):
    """Simple yearly rate of a locked return, None when it can't be stated
    (no settle date, or settles within a day). A basket ties up its whole
    cost until the later leg settles: 0.3% locked for 8 months is 0.45% a
    year (2026-11-12)."""
    try:
        r, d = float(return_pct), float(days)
    except (TypeError, ValueError):
        return None
    if r != r or d != d or d < 1:
        return None
    return round(r * 365.0 / d, 2)
# Nov 3 2026 general election -> Jan 2027 swearing-in (see election_window).
ELECTION_SETTLING = ("2026-11-03", "2027-01-31")

# Minimum return on capital (after real fees + margin) to call a basket
# guaranteed. Smaller baskets are real but not worth the capital lock-up.
MIN_GUARANTEED_RETURN = 0.0025

# Match types whose pairing is established by structured keys (asset +
# strike + window, tournament + contestant, race + party/person), not by
# title similarity. Only these can be labelled 'guaranteed'.
VERIFIED_MATCH_TYPES = {
    "threshold",
    "tournament-tennis",
    "tournament-worldcup",
    "tournament-league",   # NBA/NHL/MLB/NFL/WNBA/CFP champion futures
    "tournament-season",   # NFL / college football win totals, NHL points
    "game",                # NFL/NBA/MLB/NHL games, ATP/WTA matches, UFC fights
    "primary-nominee",
    "general",   # elections.py party-win legs (allowlisted titles)
}


def compute_arb(prob_a, prob_b, fee_a, fee_b,
                bid_a=None, ask_a=None, bid_b=None, ask_b=None,
                no_bid_a=None, no_ask_a=None, no_bid_b=None, no_ask_b=None,
                leg_fees=None, yes_only=None):
    """
    Returns arb type, net gap, guaranteed return, and stake ratios.

    THERE ARE TWO PRICE LAYERS HERE. Don't mix them up.

    Layer 1: DISPLAY (`prob_a`, `prob_b`)
      Whatever the platform's UI shows as "the price". Per-platform:
        - Kalshi:     last_price            (kalshi.com displays this)
        - Polymarket: bid/ask midpoint      (polymarket.com tracks the book)
        - PredictIt:  midpoint of bestBuy/bestSell
      These are passed in via implied_prob_a/b. We use them ONLY for
      `raw_gap_pp` / `net_gap_pp` — the "how far apart are these
      markets" headline number that mirrors the dashboard.

    Layer 2: FILLABLE (`bid_a/ask_a/bid_b/ask_b` + the no_* variants)
      What you'd ACTUALLY pay or receive to trade right now. The arb
      math runs on these:
        - YES leg buy → pay platform X's YES ASK (`ask_a` / `ask_b`)
        - NO leg buy  → pay platform X's NO ASK  (`no_ask_a` / `no_ask_b`)
      Display prices are NOT used in the cost calculation. A pair can
      have a wide display gap (e.g. raw_gap 20pp because Kalshi shows
      last_price and Polymarket shows live midpoint) but no real arb
      after fees once you use real asks.

    When NO ask isn't supplied (Kalshi has no separate NO token; some
    Polymarket markets 404 on the NO fetch), we infer no_ask = 1 - bid.
    Exact for tight symmetric books, approximate otherwise. Prefer real
    `no_ask_*` when available — pred-arb-2026-06-21 incident:
    asymmetric Polymarket books were producing 5pp arb-return
    inflation under inference.

    When YES bid/ask aren't supplied (PredictIt — no live orderbook),
    we fall back to using `prob_a` / `prob_b` for ALL four sides. Less
    accurate but at least gives SOMETHING. The `arb_uses_live_book`
    flag in the output dict tells the dashboard whether the numbers
    are real or estimated.

    Fees: with `leg_fees=(plat_a, spec_a, plat_b, spec_b)` each leg pays
    its platform's real per-contract taker fee AT THE PRICE IT TRADES
    (utils/fees.py: Kalshi 0.07·M·p(1−p), Polymarket rate·p(1−p),
    PredictIt 10% of profit + 5% withdrawal) plus FEE_SAFETY_MARGIN per
    basket. Without it, the legacy flat fee_a + fee_b is used.

    Guaranteed arb structures we try:
      Direction 1: Buy YES on A + Buy NO on B → cost = ask_a + no_ask_b
      Direction 2: Buy YES on B + Buy NO on A → cost = ask_b + no_ask_a
    If either cost < 1 (after fees), it's a guaranteed arb. Picks the
    direction with the higher net return.

    `yes_only` ('a' / 'b', from utils.proposition.bucket_yes_side) limits
    the basket to YES on that side: the two titles' buckets nest, and only
    YES on the containing bucket is a hedge (Kalshi "10 to 19" vs
    Polymarket "10-14": YES 10-14 + NO 10-19 loses both at 15-19). The other
    direction is not tried at all, so its "return" never shows (2026-12-28).

    See HANDOFF.md "Price semantics" for the full anti-pattern list +
    the Somaliland and Espaillat incidents that drove this design.
    """
    prob_a, prob_b = float(prob_a), float(prob_b)
    # A display price outside the live book is no longer current: Kalshi's
    # last trade can be days old on a thin market (Liverpool spread: last
    # 2c, book 41-43c, a fake 40pp gap). The dashboard shows asks, not
    # display prices, so this only affects the gap columns (2026-10-15).
    def _current(p, bid, ask):
        if bid is not None and ask is not None and 0 < bid <= ask < 1 and not (bid <= p <= ask):
            return (bid + ask) / 2
        return p
    gap_a, gap_b = _current(prob_a, bid_a, ask_a), _current(prob_b, bid_b, ask_b)
    raw_gap = abs(gap_a - gap_b)
    if leg_fees is not None:
        # Same fees as the basket math, at the display prices: YES on the
        # cheaper side, NO on the dearer one (2026-12-30; was flat 2% a leg).
        pl_a, sp_a, pl_b, sp_b = leg_fees
        pay_a, pay_b = (gap_a, 1 - gap_b) if gap_a <= gap_b else (1 - gap_a, gap_b)
        net_gap = raw_gap - leg_fee(pl_a, sp_a, pay_a) - leg_fee(pl_b, sp_b, pay_b) - FEE_SAFETY_MARGIN
    else:
        net_gap = raw_gap - fee_a - fee_b

    # Track which sides have REAL fetched bid/ask vs inferred fallback.
    # A leg counts as "real" if the live YES bid+ask AND a live NO ask
    # were provided (Polymarket usually; Kalshi never has a separate NO
    # token so no_ask is always inferred from 1 - YES_bid; PredictIt has
    # no live orderbook at all).
    yes_a_real = bid_a is not None and bid_a > 0 and ask_a is not None and ask_a > 0
    yes_b_real = bid_b is not None and bid_b > 0 and ask_b is not None and ask_b > 0
    no_a_real  = no_ask_a is not None and no_ask_a > 0
    no_b_real  = no_ask_b is not None and no_ask_b > 0

    # YES bid/ask fallback: midpoint when no live data.
    bid_a = bid_a if (bid_a is not None and bid_a > 0) else prob_a
    ask_a = ask_a if (ask_a is not None and ask_a > 0) else prob_a
    bid_b = bid_b if (bid_b is not None and bid_b > 0) else prob_b
    ask_b = ask_b if (ask_b is not None and ask_b > 0) else prob_b

    # NO ask fallback: (1 - YES bid). Exact for tight books, approximate
    # otherwise. Will be overridden by real no_ask_* when available.
    if no_ask_a is None or no_ask_a <= 0:
        no_ask_a = max(0.001, 1 - bid_a)
    if no_ask_b is None or no_ask_b <= 0:
        no_ask_b = max(0.001, 1 - bid_b)
    # NO bid not used in current arb math but exposed for the dashboard.
    if no_bid_a is None or no_bid_a <= 0:
        no_bid_a = max(0.001, 1 - ask_a)
    if no_bid_b is None or no_bid_b <= 0:
        no_bid_b = max(0.001, 1 - ask_b)

    using_real_bookprices = any(p not in (prob_a, prob_b) for p in (bid_a, ask_a, bid_b, ask_b))

    # arb_type taxonomy (set below based on basket math + data quality):
    #   guaranteed  — Yes+No basket < $1 AFTER fees → locked profit
    #   pre-fee     — basket < $1 pre-fee but ≥ $1 after fees (fees eat it)
    #   price-gap   — basket ≥ $1 even pre-fee (no arb possible at any fee)
    #   one-sided   — we couldn't fetch real bid/ask on at least one leg,
    #                 so we can't reliably classify (numbers are inferred)
    # We default to "price-gap" and upgrade/downgrade as we learn more.
    result = {
        "raw_gap_pp": round(raw_gap * 100, 2),
        "net_gap_pp": round(net_gap * 100, 2),
        "profitable_onesided": bool(net_gap > 0),
        "arb_type": "price-gap",
        "guaranteed_return_pct": None,
        "stake_a_pct": None,
        "stake_b_pct": None,
        "stake_a_dollars": None,
        "stake_b_dollars": None,
        "profit_dollars": None,
        "action": "",
        # Which leg the basket buys YES on ('a'/'b'); None when no basket.
        "yes_leg": None,
        # Audit fields so the dashboard can show "fillable price" not just midpoint
        "fillable_ask_a": round(ask_a, 4),
        "fillable_ask_b": round(ask_b, 4),
        "fillable_bid_a": round(bid_a, 4),
        "fillable_bid_b": round(bid_b, 4),
        "fillable_no_ask_a": round(no_ask_a, 4),
        "fillable_no_ask_b": round(no_ask_b, 4),
        "fillable_no_bid_a": round(no_bid_a, 4),
        "fillable_no_bid_b": round(no_bid_b, 4),
        "arb_uses_live_book": bool(using_real_bookprices),
        # Set when nested buckets allow only YES on this leg ('a'/'b').
        "bucket_yes_leg": yes_only,
        # Data-quality flags so the dashboard can hover-tip why we
        # labeled something `one-sided`.
        "yes_a_real": bool(yes_a_real),
        "yes_b_real": bool(yes_b_real),
        "no_a_real":  bool(no_a_real),
        "no_b_real":  bool(no_b_real),
    }

    # Two directions to try. Direction 1: YES on A + NO on B. Direction 2: YES on B + NO on A.
    # For each, find:
    #   pre-fee net = 1 - (pay_yes + pay_no)
    #   after-fee net = pre-fee net - fee_a - fee_b
    directions = [
        # (pay_yes, pay_no, label_yes_platform, label_no_platform,
        #  is_real)  ← is_real means BOTH legs used real fetched data
        (ask_a, no_ask_b, "{pa}", "{pb}", yes_a_real and no_b_real),
        (ask_b, no_ask_a, "{pb}", "{pa}", yes_b_real and no_a_real),
    ]
    best_post_fee = None       # for guaranteed
    best_pre_fee = None        # for pre-fee (positive gross even if net negative)
    any_direction_real = False
    for pay_yes, pay_no, lab_yes, lab_no, is_real in directions:
        if yes_only and lab_yes != ("{pa}" if yes_only == "a" else "{pb}"):
            continue
        # Skip degenerate book states (e.g. bid >= 1 makes pay_no <= 0)
        if not (0 < pay_yes < 1 and 0 < pay_no < 1):
            continue
        if is_real:
            any_direction_real = True
        cost = pay_yes + pay_no
        gross = 1.0 - cost
        if leg_fees is not None:
            pl_a, sp_a, pl_b, sp_b = leg_fees
            (y_pl, y_sp), (n_pl, n_sp) = (((pl_a, sp_a), (pl_b, sp_b)) if lab_yes == "{pa}"
                                          else ((pl_b, sp_b), (pl_a, sp_a)))
            fees = leg_fee(y_pl, y_sp, pay_yes) + leg_fee(n_pl, n_sp, pay_no) + FEE_SAFETY_MARGIN
        else:
            fees = fee_a + fee_b
        net = gross - fees
        if gross > 0:
            if best_pre_fee is None or gross > best_pre_fee["gross"]:
                best_pre_fee = {"gross": gross, "net": net, "pay_yes": pay_yes,
                                "pay_no": pay_no, "lab_yes": lab_yes, "lab_no": lab_no,
                                "is_real": is_real}
        # Floor (2026-09-25): with real fees many baskets clear by a hair
        # (0.06% on capital locked until 2027). Below MIN_GUARANTEED_RETURN
        # they're reported as pre-fee, not 'guaranteed' — same floor as
        # polling-agg's MIN_NET_RETURN.
        if net > 0 and net / cost >= MIN_GUARANTEED_RETURN:
            if best_post_fee is None or net > best_post_fee["net"]:
                best_post_fee = {"net": net, "pay_yes": pay_yes, "pay_no": pay_no,
                                 "lab_yes": lab_yes, "lab_no": lab_no, "is_real": is_real}

    # Classification precedence:
    #   1. If best_post_fee is real AND fees were paid → guaranteed
    #      (we trust this even when only ONE direction had real data,
    #      as long as the winning direction did)
    #   2. Elif best_pre_fee is real but not post-fee → pre-fee
    #   3. Elif we had real data on at least one direction → price-gap
    #   4. Else → one-sided (data missing/inferred on both directions)
    if best_post_fee is not None and best_post_fee["is_real"]:
        best = best_post_fee
        # A hedge holds the SAME NUMBER of contracts on both legs, so the
        # dollars on each leg are proportional to that leg's PRICE. The
        # old inverse-odds split (1/price) was exactly backwards: for
        # "YES 3.5c + NO 90c" it said $96 on the 3.5c leg and $4 on the
        # 90c leg — 2,750 vs 4 contracts, a ~$92 loss in the likely
        # outcome (fixed 2026-09-23).
        cost = best["pay_yes"] + best["pay_no"]
        s_yes = best["pay_yes"] / cost
        s_no = best["pay_no"] / cost
        if best["lab_yes"] == "{pa}":
            sA, sB = s_yes, s_no
        else:
            sA, sB = s_no, s_yes
        # Return on capital: $100 buys 100/cost baskets, each netting
        # best["net"] after fees → profit = 100 * net / cost.
        ret = best["net"] / cost
        result.update({
            "yes_leg": "a" if best["lab_yes"] == "{pa}" else "b",
            "arb_type": "guaranteed",
            "guaranteed_return_pct": round(ret * 100, 2),
            "stake_a_pct": round(sA * 100, 1),
            "stake_b_pct": round(sB * 100, 1),
            "stake_a_dollars": round(sA * 100, 2),
            "stake_b_dollars": round(sB * 100, 2),
            "profit_dollars": round(ret * 100, 2),
            "action": (f"Buy Yes on {best['lab_yes']} at {best['pay_yes']*100:.1f}c "
                       f"+ Buy No on {best['lab_no']} at {best['pay_no']*100:.1f}c"),
        })
    elif best_pre_fee is not None and best_pre_fee["is_real"]:
        # Basket cost < $1 pre-fee but fees eat the gap, with real prices.
        best = best_pre_fee
        result.update({
            "yes_leg": "a" if best["lab_yes"] == "{pa}" else "b",
            "arb_type": "pre-fee",
            # negative; same return-on-capital basis as guaranteed
            "guaranteed_return_pct": round(best["net"] / (best["pay_yes"] + best["pay_no"]) * 100, 2),
            "action": (f"Buy Yes on {best['lab_yes']} at {best['pay_yes']*100:.1f}c "
                       f"+ Buy No on {best['lab_no']} at {best['pay_no']*100:.1f}c "
                       f"(pre-fee gross {best['gross']*100:.2f}%, fees eat it)"),
        })
    elif any_direction_real:
        # Had real data but no profitable basket — markets disagree but
        # no risk-free combination exists.
        result["arb_type"] = "price-gap"
    else:
        # No real bid/ask on either direction — can't classify reliably.
        result["arb_type"] = "one-sided"

    # Per-bucket action message when not already set above.
    if result["arb_type"] == "price-gap":
        if prob_a > prob_b:
            result["action"] = "Buy Yes on {pb} (cheaper), sell/fade on {pa}"
        else:
            result["action"] = "Buy Yes on {pa} (cheaper), sell/fade on {pb}"
    elif result["arb_type"] == "one-sided":
        result["action"] = "Inferred prices — fetch real bid/ask to classify"

    return result


def _write_job_summary(result):
    """In GitHub Actions, list every guaranteed / unverified row in the run's
    job summary so each refresh shows what it published without opening
    the dashboard (the unattended Jul-Sep drift went unnoticed for weeks)."""
    import os
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    rows = result[result["arb_type"].isin(["guaranteed", "unverified"])]
    lines = [f"### pred-arb: {int((result['arb_type'] == 'guaranteed').sum())} guaranteed, "
             f"{int((result['arb_type'] == 'unverified').sum())} unverified of {len(result)} pairs", "",
             "| type | return % | match | leg A | leg B | reasons |", "|---|---|---|---|---|---|"]
    for _, r in rows.sort_values("guaranteed_return_pct", ascending=False).iterrows():
        esc = lambda v: str(v or "").replace("|", "/")[:80]
        lines.append(f"| {r['arb_type']} | {r.get('guaranteed_return_pct')} | {r.get('match_type')} | "
                     f"{esc(r.get('question_a'))} | {esc(r.get('question_b'))} | "
                     f"{esc(','.join(r.get('suspicion_reasons') or []))} |")
    lapsing = _lapsing_approvals()
    if lapsing:
        lines += ["", f"#### Series-map approvals lapsing within {LAPSE_WARN_DAYS} days "
                      "(re-read both rules texts, then extend review_by or change status)", ""]
        lines += [f"- `{f['kalshi_series']}` / `{f['polymarket_event_slug_regex']}`: "
                  f"lapses {f['review_by']}. {f.get('caveat', '')}" for f in lapsing]
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


LAPSE_WARN_DAYS = 14


def _lapsing_approvals(today=None):
    """Approved series-map families whose review_by falls within
    LAPSE_WARN_DAYS (2026-09-26). After review_by they silently revert to
    unreviewed (their pairs show as unverified); this surfaces them in the
    log and CI job summary beforehand."""
    import json as _json
    from datetime import date as _date, timedelta as _td
    today = today or _date.today()
    try:
        fams = _json.load(open(ROOT / "data" / "series_map.json", encoding="utf8"))["families"]
    except Exception:
        return []
    out = []
    for f in fams:
        rb = f.get("review_by")
        if f.get("status") != "approved" or not rb or f.get("on_lapse") == "reject":
            continue        # on_lapse=reject families retire themselves; nothing to do
        try:
            d = _date.fromisoformat(rb)
        except ValueError:
            continue
        if today <= d <= today + _td(days=LAPSE_WARN_DAYS):
            out.append(f)
    return out


def _markets_scraped_at():
    """fetched_at of the Kalshi CSV = when the last full scrape ran."""
    try:
        return str(pd.read_csv(ROOT / "data" / "raw" / "kalshi_markets.csv", nrows=1)["fetched_at"].iloc[0])
    except Exception:
        return None


def _assert_scrape_freshness():
    """Fail loudly if any platform's raw CSV is more than MAX_AGE_HOURS old.

    Catches the silent-staleness failure mode where a scraper succeeds
    structurally (no exit code) but the CSV it produced is from a
    previous run because it didn't actually write new data. We had a
    real incident on 2026-06-21 where Polymarket's CSV was 44 days old
    while every daily refresh reported success. This guard fires before
    arb_scanner does its work so the arb_data.js gets rewritten only
    when the inputs are actually fresh.
    """
    MAX_AGE_HOURS = 12
    # Re-price mode (run_all.py --reprice, every 2h): the Kalshi/Polymarket
    # CSVs are the last FULL scrape — they supply the pair list and display
    # prices, while the basket math uses live books fetched this run. Allow
    # them 26h (two missed full runs = stop publishing); PredictIt is
    # re-scraped every re-price so it keeps the 12h limit.
    import os as _os
    reprice = _os.environ.get("PRED_ARB_REPRICE") == "1"
    limits = {"kalshi_markets.csv": 26 if reprice else MAX_AGE_HOURS,
              "polymarket_markets.csv": 26 if reprice else MAX_AGE_HOURS,
              "predictit_markets.csv": MAX_AGE_HOURS}
    raw = ROOT / "data" / "raw"
    issues = []
    for name in ("kalshi_markets.csv", "polymarket_markets.csv", "predictit_markets.csv"):
        path = raw / name
        if not path.exists():
            # PredictIt down (2026-10-21): no PredictIt legs this run, not a reason to stop
            # publishing Kalshi / Polymarket. A STALE PredictIt file still blocks (old quotes).
            if name == "predictit_markets.csv":
                print(f"  {name}: missing - PredictIt legs skipped this run")
                continue
            issues.append(f"{name}: missing")
            continue
        try:
            df = pd.read_csv(path, nrows=1, dtype={"yes_token_id": str, "no_token_id": str})
        except Exception as e:
            issues.append(f"{name}: unreadable ({e})")
            continue
        if "fetched_at" not in df.columns:
            issues.append(f"{name}: no fetched_at column")
            continue
        ts = pd.to_datetime(df["fetched_at"].iloc[0], errors="coerce", utc=True)
        if pd.isna(ts):
            issues.append(f"{name}: unparseable fetched_at")
            continue
        age_h = (datetime.now(timezone.utc) - ts.to_pydatetime()).total_seconds() / 3600
        if age_h > limits[name]:
            issues.append(f"{name}: stale by {age_h:.1f}h (max {limits[name]}h)")
    if issues:
        print("FRESHNESS CHECK FAILED - refusing to write arb_data.js:")
        for issue in issues:
            print(f"  - {issue}")
        raise SystemExit(
            "One or more scraper CSVs are stale or missing. The cron will retry; "
            "live dashboard keeps the last good snapshot."
        )


def run():
    _assert_scrape_freshness()

    pairs_path = PROCESSED / "matched_pairs.csv"
    if not pairs_path.exists():
        # Fail loudly: silently returning let a CI re-price "succeed" while
        # publishing nothing (2026-09-25 — it had checked out a commit
        # without matched_pairs.csv). Exit non-zero so the run shows red.
        raise SystemExit("No matched_pairs.csv found — run scripts/matcher.py (full refresh) first")

    # Polymarket market_ids are 78-digit token ids — must read as str or
    # pandas corrupts them to float (scientific notation), breaking depth lookup.
    df = pd.read_csv(pairs_path, dtype={"market_id_a": str, "market_id_b": str})
    df = df[df["implied_prob_a"].notna() & df["implied_prob_b"].notna()].copy()

    # Kalshi NO bid/ask lookup. The matcher only forwards implied_prob
    # so we re-read the source CSV to grab no_bid/no_ask per ticker.
    # Kalshi's matching engine enforces YES + NO = 1, so these are
    # mathematically equivalent to (1 - yes_ask, 1 - yes_bid), but
    # downstream code (compute_arb's no_a_real / no_b_real flags +
    # the dashboard K-No column) needs an "I actually fetched this"
    # signal rather than "I inferred it". Reading from the CSV
    # provides that signal cleanly.
    # PredictIt real-quote lookup (2026-07-05). bestBuyYes/bestSellYes/
    # bestBuyNo are real fillable top-of-book quotes; keyed by contract_id
    # (which the matcher stores as market_id for predictit rows). Replaces
    # the synthetic ±5pp spread hack — synthetic quotes were passing
    # compute_arb's "real leg" check and could label a PI-leg basket
    # guaranteed off invented prices.
    predictit_lookup = {}
    pi_csv = ROOT / "data" / "raw" / "predictit_markets.csv"
    if pi_csv.exists():
        try:
            pidf = pd.read_csv(pi_csv)
            if "best_buy_yes" in pidf.columns:
                for _, r in pidf.dropna(subset=["contract_id"]).iterrows():
                    def _q(v):
                        v = pd.to_numeric(v, errors="coerce")
                        return float(v) if pd.notna(v) and 0 < v < 1 else None
                    predictit_lookup[str(int(r["contract_id"]))] = (
                        _q(r.get("best_sell_yes")),   # bid (sell YES)
                        _q(r.get("best_buy_yes")),    # ask (buy YES)
                        _q(r.get("best_sell_no")),    # NO bid
                        _q(r.get("best_buy_no")),     # NO ask
                    )
        except Exception as e:
            print(f"  WARN: predictit quote lookup failed: {e}")

    # Real fee parameters per market (2026-09-24, utils/fees.py). Missing
    # columns (CSV scraped before this change) -> flat fallback fee.
    fee_spec_lookup = {}
    try:
        _k = pd.read_csv(ROOT / "data" / "raw" / "kalshi_markets.csv",
                         usecols=lambda c: c in ("ticker", "fee_multiplier"))
        if "fee_multiplier" in _k.columns:
            for t_, m_ in zip(_k["ticker"], _k["fee_multiplier"]):
                fee_spec_lookup[("kalshi", str(t_))] = kalshi_spec(m_)
        _p = pd.read_csv(ROOT / "data" / "raw" / "polymarket_markets.csv", dtype={"yes_token_id": str},
                         usecols=lambda c: c in ("yes_token_id", "fee_rate"))
        if "fee_rate" in _p.columns:
            for t_, r_ in zip(_p["yes_token_id"], _p["fee_rate"]):
                fee_spec_lookup[("polymarket", str(t_))] = polymarket_spec(r_)
    except Exception as e:
        print(f"  WARN: fee lookup failed ({e}); using flat fallback fees")

    def _fee_spec(platform, market_id):
        if platform == "predictit":
            return predictit_spec()
        return fee_spec_lookup.get((platform, str(market_id)))

    kalshi_no_lookup = {}
    kalshi_csv = ROOT / "data" / "raw" / "kalshi_markets.csv"
    if kalshi_csv.exists():
        try:
            kdf = pd.read_csv(kalshi_csv)
            if "no_bid" in kdf.columns and "no_ask" in kdf.columns:
                for _, r in kdf[["ticker", "no_bid", "no_ask"]].dropna(subset=["ticker"]).iterrows():
                    kalshi_no_lookup[str(r["ticker"])] = (
                        float(r["no_bid"]) if pd.notna(r["no_bid"]) else None,
                        float(r["no_ask"]) if pd.notna(r["no_ask"]) else None,
                    )
        except Exception as e:
            print(f"  WARN: could not build kalshi NO lookup ({e})")
    print(f"Processing {len(df)} matched pairs...")

    # Volume is exposed in the JSON so the dashboard can filter live.
    df["volume_a"] = pd.to_numeric(df.get("volume_a"), errors="coerce")
    df["volume_b"] = pd.to_numeric(df.get("volume_b"), errors="coerce")

    rows = []
    for _, r in df.iterrows():
        pa, pb = r["platform_a"], r["platform_b"]
        fee_a = FEES.get(pa, 0.05)
        fee_b = FEES.get(pb, 0.05)

        arb = compute_arb(r["implied_prob_a"], r["implied_prob_b"], fee_a, fee_b,
                          leg_fees=(pa, _fee_spec(pa, r.get("market_id_a")),
                                    pb, _fee_spec(pb, r.get("market_id_b"))),
                          yes_only=_bucket_yes(r))

        # Fill in platform names in action strings
        arb["action"] = arb["action"].replace("{pa}", pa.title()).replace("{pb}", pb.title())
        _one_way_note(arb)

        raw_gap_pp = arb["raw_gap_pp"]
        # Flag gaps > 20pp as suspicious — large gaps usually indicate a
        # scrape staleness, mismatched outcome, or broken book somewhere.
        # Real arbs typically have gaps under 10pp.
        suspicious = bool(raw_gap_pp is not None and raw_gap_pp > 20)

        rows.append({
            "match_type": r.get("match_type", "fuzzy"),
            "race_id": r.get("race_id", ""),
            "category": r.get("category", ""),
            "platform_a": pa,
            "platform_b": pb,
            "question_a": r.get("question_a", ""),
            "question_b": r.get("question_b", ""),
            "market_id_a": r.get("market_id_a", ""),
            "market_id_b": r.get("market_id_b", ""),
            "implied_prob_a": round(float(r["implied_prob_a"]), 4),
            "implied_prob_b": round(float(r["implied_prob_b"]), 4),
            "settle_date": str(r.get("settle_date", ""))[:10],
            "url_a": r.get("url_a", ""),
            "url_b": r.get("url_b", ""),
            "volume_a": None if pd.isna(r.get("volume_a")) else round(float(r.get("volume_a")), 2),
            "volume_b": None if pd.isna(r.get("volume_b")) else round(float(r.get("volume_b")), 2),
            "fuzzy_score": r.get("fuzzy_score", 100),
            "suspicious": suspicious,
            **arb,
        })

    result = pd.DataFrame(rows)

    # Re-apply the outcome gate (2026-10-10). The 2-hourly re-price reuses
    # the last full run's matched_pairs.csv, so a gate fix (or a pair the
    # older gate let through) only took effect at the next full refresh,
    # up to ~12h later (Kalshi "Lens vs Sporting CP: BTTS" vs Polymarket
    # "Defensor Sporting vs. CA Cerro" stayed on the board after its fix).
    if not result.empty and "match_type" in result.columns:
        from utils.proposition import incompatibility as _incompat
        _fz = result["match_type"] == "fuzzy"
        _why_bad = result[_fz].apply(lambda r: _incompat(str(r.get("question_a", "")), str(r.get("question_b", ""))), axis=1)
        _bad = _why_bad[_why_bad.notna()]
        if len(_bad):
            print(f"Dropped {len(_bad)} fuzzy pairs that fail the current outcome gate:")
            for i, why in _bad.items():
                print(f"  - {why}: {str(result.at[i, 'question_a'])[:55]!a} <-> {str(result.at[i, 'question_b'])[:55]!a}")
            result = result.drop(index=_bad.index).reset_index(drop=True)

    # ── Append 2026 US-election rows produced by scripts/elections.py ──
    # The election module runs before the scanner (see run_all.py) and
    # writes data/processed/election_pairs.csv with pred-arb-shaped rows
    # (same column names as `rows` above, plus a match_type tag of
    # 'general' / 'general_candidate' / 'primary_candidate' and
    # category='Elections'). We just concat — no dedup, since duplicates
    # with the fuzzy matcher are acceptable today (user decision
    # 2026-06-21). Missing file = elections step didn't run, treated as
    # zero rows so the rest of the scanner survives.
    election_path = PROCESSED / "election_pairs.csv"
    if election_path.exists():
        try:
            elec = pd.read_csv(election_path,
                               dtype={"market_id_a": str, "market_id_b": str})
            if not elec.empty:
                # Align column set with `result` so concat doesn't widen
                # unexpectedly. Missing columns become NaN; extras get dropped.
                for col in result.columns:
                    if col not in elec.columns:
                        elec[col] = None
                elec = elec[list(result.columns)]
                result = pd.concat([result, elec], ignore_index=True)
                print(f"Appended {len(elec)} election pairs from election_pairs.csv")
                # match_political and elections.py both emit the same
                # PredictIt<->Polymarket party contracts (23 duplicate rows
                # 2026-09-23). Keep the elections.py ('general') row — it's
                # the verified path — and drop the political duplicate.
                def _pair_key(r):
                    return frozenset([(r["platform_a"], str(r["market_id_a"])),
                                      (r["platform_b"], str(r["market_id_b"]))])
                keys = result.apply(_pair_key, axis=1)
                general_keys = set(keys[result["match_type"] == "general"])
                dup = (result["match_type"] == "political") & keys.isin(general_keys)
                if dup.any():
                    result = result[~dup].reset_index(drop=True)
                    print(f"Dropped {int(dup.sum())} political rows duplicated by elections.py")
        except pd.errors.EmptyDataError:
            print("election_pairs.csv is empty — skipping append")
    else:
        print("No election_pairs.csv — skipping (run scripts/elections.py first)")

    # ── Tag every row with a top-level category for the dashboard tabs ──
    # 'Elections' rows come from scripts/elections.py with the tag
    # already set. Fuzzy-matcher rows have whatever the matcher put in
    # the category column (e.g. 'Sports', 'Politics', 'Crypto'). For
    # the new tab layout we collapse these into three buckets:
    #   Elections — explicit category=='Elections' (only from elections.py)
    #   Sports    — anything the matcher tagged 'Sports'
    #   Other     — everything else
    # The 'All' tab shows every row regardless.
    def _bucket(cat):
        if not isinstance(cat, str):
            return "Other"
        c = cat.strip().lower()
        if c == "elections":
            return "Elections"
        if c == "sports":
            return "Sports"
        return "Other"
    result["category_bucket"] = result["category"].apply(_bucket)

    # Emit depth_targets.csv for fetch_depth.py. Only kalshi/polymarket
    # markets have queryable orderbooks. For Polymarket we ALSO emit the
    # NO token id (no_market_id) so fetch_depth can pull the NO
    # orderbook directly — previously we just inferred no_ask = (1 -
    # yes_bid), which is wrong on any market where the YES and NO
    # books aren't perfectly aligned. Polymarket's NO is a separately
    # tradeable contract with its own bid/ask; for arb math we need
    # the real number.
    no_token_lookup = {}
    try:
        pm_df = pd.read_csv(ROOT / "data" / "raw" / "polymarket_markets.csv",
                            dtype={"yes_token_id": str, "no_token_id": str})
        if "yes_token_id" in pm_df.columns and "no_token_id" in pm_df.columns:
            for _, row in pm_df[["yes_token_id", "no_token_id"]].dropna().iterrows():
                no_token_lookup[str(row["yes_token_id"])] = str(row["no_token_id"])
    except Exception as e:
        print(f"  WARN: could not load polymarket NO-token lookup ({e}); NO depth will fall back to 1-YES_bid")

    targets = []
    for _, r in result.iterrows():
        for side in ("a", "b"):
            plat = r.get(f"platform_{side}")
            mid = r.get(f"market_id_{side}")
            if plat in ("kalshi", "polymarket") and mid and not (isinstance(mid, float) and pd.isna(mid)):
                mid_str = str(mid)
                no_mid = no_token_lookup.get(mid_str, "") if plat == "polymarket" else ""
                targets.append({"platform": plat, "market_id": mid_str, "no_market_id": no_mid})
    if targets:
        tdf = pd.DataFrame(targets).drop_duplicates(subset=["platform", "market_id"])
        tdf["market_id"] = tdf["market_id"].astype(str)
        tdf["no_market_id"] = tdf["no_market_id"].fillna("").astype(str)
        tpath = PROCESSED / "depth_targets.csv"
        tdf.to_csv(tpath, index=False)
        n_with_no = (tdf["no_market_id"] != "").sum()
        print(f"Emitted {len(tdf)} unique depth targets to {tpath} ({n_with_no} with NO-token)")

    # Join orderbook depth if fetch_depth.py has already run.
    depth_path = ROOT / "data" / "raw" / "orderbook_depth.csv"
    if depth_path.exists():
        depth = pd.read_csv(depth_path, dtype={"market_id": str, "yes_market_id": str})
        # Backwards compat for older depth CSVs without the side column —
        # assume every row is a YES book.
        if "side" not in depth.columns:
            depth["side"] = "yes"
        depth_cols = ["best_bid", "best_ask", "best_bid_size", "best_ask_size",
                      "depth_bid_at_1pp", "depth_ask_at_1pp", "max_buy_size_at_3pp_edge",
                      "max_no_buy_size_at_3pp_edge"]
        for c in depth_cols:  # older depth CSVs lack the newer columns
            if c not in depth.columns:
                depth[c] = np.nan
        result["market_id_a"] = result["market_id_a"].astype(str)
        result["market_id_b"] = result["market_id_b"].astype(str)

        yes_depth = depth[depth["side"] == "yes"].copy()
        no_depth = depth[depth["side"] == "no"].copy() if (depth["side"] == "no").any() else None
        for side in ("a", "b"):
            # YES book: join on market_id (which IS the YES token for
            # Polymarket, and the market_ticker for Kalshi).
            d = yes_depth[["platform", "market_id"] + depth_cols].rename(
                columns={"platform": f"platform_{side}",
                         "market_id": f"market_id_{side}",
                         **{c: f"depth_{side}_{c}" for c in depth_cols}}
            )
            result = result.merge(d, on=[f"platform_{side}", f"market_id_{side}"], how="left")
            # NO book: only for Polymarket. fetch_depth tagged each NO row
            # with yes_market_id so we can join back on the same key.
            if no_depth is not None and not no_depth.empty:
                nd = no_depth[["platform", "yes_market_id"] + depth_cols].rename(
                    columns={"platform": f"platform_{side}",
                             "yes_market_id": f"market_id_{side}",
                             **{c: f"depth_no_{side}_{c}" for c in depth_cols}}
                )
                result = result.merge(nd, on=[f"platform_{side}", f"market_id_{side}"], how="left")
        # Short alias used by the dashboard
        result["depth_a_max_at_3pp"] = result.get("depth_a_max_buy_size_at_3pp_edge")
        result["depth_b_max_at_3pp"] = result.get("depth_b_max_buy_size_at_3pp_edge")
        joined = result["depth_a_max_at_3pp"].notna().sum()
        joined_no = (result.get("depth_no_a_best_ask", pd.Series(dtype=float)).notna().sum()
                     + result.get("depth_no_b_best_ask", pd.Series(dtype=float)).notna().sum())
        print(f"Joined depth onto {joined}/{len(result)} pairs (A side); NO-book rows: {joined_no}")

        # Recompute arb math on every depth-joined row using REAL bid/ask
        # for the YES + NO legs (not midpoints). compute_arb falls back
        # to midpoint when bid/ask is missing.
        #
        # `implied_prob_a/b` are DISPLAY prices (whatever the platforms
        # show on their own UIs). We do NOT recompute them here — the
        # scraper / freshen step set them correctly, and overwriting
        # them with a depth-time midpoint would clobber Kalshi's
        # last_price. The arb math doesn't need implied_prob_a/b; it
        # reads from depth_a_best_bid / depth_a_best_ask / etc.
        # See HANDOFF.md "Arb math" + "Display price" sections.
        def _live(row, prefix, col):
            v = row.get(f"{prefix}_{col}")
            if pd.isna(v) or v is None:
                return None
            try:
                v = float(v)
            except (TypeError, ValueError):
                return None
            return v if 0 < v < 1 else None
        for idx, row in result.iterrows():
            pa = row.get("implied_prob_a")
            pb = row.get("implied_prob_b")
            if pd.isna(pa) or pd.isna(pb):
                continue
            fa = FEES.get(row.get("platform_a"), 0.05)
            fb = FEES.get(row.get("platform_b"), 0.05)
            # Real YES book from fetch_depth.
            la_bid = _live(row, "depth_a", "best_bid")
            la_ask = _live(row, "depth_a", "best_ask")
            lb_bid = _live(row, "depth_b", "best_bid")
            lb_ask = _live(row, "depth_b", "best_ask")
            # Real NO book — two sources depending on platform:
            #   Polymarket: from fetch_depth (separate NO token; the
            #     YES and NO books on Polymarket can drift).
            #   Kalshi: from kalshi_no_lookup built off the source CSV
            #     (Kalshi's API exposes no_bid_dollars/no_ask_dollars on
            #     every market; the matching engine enforces YES+NO=1
            #     so these mirror 1-yes_ask / 1-yes_bid, but having the
            #     real values makes no_a_real / no_b_real flags accurate
            #     and populates the dashboard K-No column).
            no_a_bid = _live(row, "depth_no_a", "best_bid")
            no_a_ask = _live(row, "depth_no_a", "best_ask")
            no_b_bid = _live(row, "depth_no_b", "best_bid")
            no_b_ask = _live(row, "depth_no_b", "best_ask")
            # CSV fallback for Kalshi NO only when (a) no live book was
            # fetched at all for that leg and (b) the CSV is from THIS run.
            # If the live book loaded but has no YES bids, there is no NO
            # ask to buy (Kalshi NO fills against YES bids) — don't invent
            # one from the CSV. In re-price mode the CSV can be 26h old.
            _csv_ok = _os.environ.get("PRED_ARB_REPRICE") != "1"
            if (_csv_ok and la_bid is None and la_ask is None
                    and no_a_bid is None and no_a_ask is None and row.get("platform_a") == "kalshi"):
                k_no = kalshi_no_lookup.get(str(row.get("market_id_a", "")))
                if k_no:
                    no_a_bid = k_no[0] if k_no[0] and 0 < k_no[0] < 1 else None
                    no_a_ask = k_no[1] if k_no[1] and 0 < k_no[1] < 1 else None
            if (_csv_ok and lb_bid is None and lb_ask is None
                    and no_b_bid is None and no_b_ask is None and row.get("platform_b") == "kalshi"):
                k_no = kalshi_no_lookup.get(str(row.get("market_id_b", "")))
                if k_no:
                    no_b_bid = k_no[0] if k_no[0] and 0 < k_no[0] < 1 else None
                    no_b_ask = k_no[1] if k_no[1] and 0 < k_no[1] < 1 else None
            # Live override for Kalshi NO quotes (2026-07-04): the CSV
            # lookup above is hours old; on fast-moving markets (Netflix
            # weekly charts) a live YES ask paired with a stale NO ask
            # produced crossed baskets (fake 17% arb: YES 74c + NO 7c).
            # Kalshi's book is unified, so live NO derives exactly from
            # the live YES book fetched by fetch_depth moments ago.
            if row.get("platform_a") == "kalshi" and la_bid is not None:
                no_a_ask = round(1 - la_bid, 4)
                if la_ask is not None:
                    no_a_bid = round(1 - la_ask, 4)
            if row.get("platform_b") == "kalshi" and lb_bid is not None:
                no_b_ask = round(1 - lb_bid, 4)
                if lb_ask is not None:
                    no_b_bid = round(1 - lb_ask, 4)
            # PredictIt REAL quotes (2026-07-05). Injected here, BEFORE the
            # flipped swap below, because these are underlying-market
            # quotes like Kalshi's/Polymarket's.
            if row.get("platform_a") == "predictit" and la_bid is None and la_ask is None:
                q = predictit_lookup.get(str(row.get("market_id_a", "")))
                if q:
                    la_bid, la_ask, no_a_bid, no_a_ask = q
            if row.get("platform_b") == "predictit" and lb_bid is None and lb_ask is None:
                q = predictit_lookup.get(str(row.get("market_id_b", "")))
                if q:
                    lb_bid, lb_ask, no_b_bid, no_b_ask = q
            # CRITICAL (2026-07-04): the political matcher flips side B's
            # DISPLAY probability for opposite-party pairs (question_b gets
            # a "[flipped]" prefix), but B's REAL quotes still belong to the
            # UNDERLYING market (e.g. the Dem contract). The tradeable
            # equivalent of "YES flipped-B" is "NO underlying-B" — so the
            # YES and NO quotes must be swapped or the basket buys the SAME
            # outcome on both platforms and labels a double-bet "guaranteed"
            # (the fake 85% Wyoming Senate arb: YES-GOP on Kalshi at 96c +
            # YES-Dem on Polymarket at 5.9c treated as a hedge).
            #
            # ORDER MATTERS: this must run BEFORE the PredictIt synthetic
            # spread below. Real book quotes are in UNDERLYING space (swap
            # them); PredictIt's synthetic quotes are built from the
            # already-flipped display prob pb — they're in FLIPPED space
            # and must NOT be swapped (first version of this fix swapped
            # them and turned every safe-red-state PredictIt pair into a
            # fake 45-72% "guaranteed" arb: "NO Dem" priced at 8c that
            # really costs ~95c).
            if str(row.get("question_b", "")).startswith("[flipped]"):
                lb_bid, lb_ask, no_b_bid, no_b_ask = no_b_bid, no_b_ask, lb_bid, lb_ask
            # Synthetic ±5pp PredictIt spread REMOVED 2026-07-05: real
            # bestBuyYes/SellYes/BuyNo quotes now flow in above. When a
            # contract is missing from the lookup, its legs stay None and
            # compute_arb classifies the pair one-sided (can't be
            # guaranteed) — honest, unlike synthetic quotes which passed
            # the "real leg" check.
            arb = compute_arb(
                pa, pb, fa, fb,
                bid_a=la_bid, ask_a=la_ask,
                bid_b=lb_bid, ask_b=lb_ask,
                no_bid_a=no_a_bid, no_ask_a=no_a_ask,
                no_bid_b=no_b_bid, no_ask_b=no_b_ask,
                leg_fees=(row.get("platform_a"), _fee_spec(row.get("platform_a"), row.get("market_id_a")),
                          row.get("platform_b"), _fee_spec(row.get("platform_b"), row.get("market_id_b"))),
                yes_only=_bucket_yes(row),
            )
            # 'real' = both legs priced with their platform's published fee
            # formula; 'partial-flat' = at least one leg fell back to FLAT_FALLBACK.
            arb["fee_model"] = "real" if all(
                _fee_spec(row.get(f"platform_{s_}"), row.get(f"market_id_{s_}")) is not None
                for s_ in "ab") else "partial-flat"
            arb["action"] = arb["action"].replace("{pa}", row.get("platform_a", "").title()) \
                                          .replace("{pb}", row.get("platform_b", "").title())
            _one_way_note(arb)
            for k, v in arb.items():
                # .at cannot add a column ("fee_model" exists only after a
                # re-price): deprecated in pandas 3, a KeyError in 4, and
                # requirements.txt does not pin pandas.
                if k not in result.columns:
                    result[k] = None
                result.at[idx, k] = v
            rg = arb.get("raw_gap_pp")
            result.at[idx, "suspicious"] = bool(rg is not None and rg > 20)

        # Defense in depth: even if a scraper missed a wide-spread market
        # at scrape time, the fetch_depth pull is fresh. Drop any pair
        # where the depth-derived spread on EITHER side exceeds 25pp —
        # those quotes can't be filled at the implied midpoint price.
        def wide(row, side):
            bb = row.get(f"depth_{side}_best_bid")
            ba = row.get(f"depth_{side}_best_ask")
            if pd.isna(bb) or pd.isna(ba) or bb is None or ba is None:
                return False
            return (ba - bb) > 0.25
        before = len(result)
        result = result[~result.apply(lambda r: wide(r, "a") or wide(r, "b"), axis=1)]
        if before != len(result):
            print(f"Dropped {before - len(result)} pairs with wide depth-derived spread (>25pp)")

        # Drop pairs where the live orderbook on either side has no bid.
        # The scraper already filters these out at scrape time, but a
        # market can go one-sided in the minutes between scrape and the
        # fetch_depth pull — catch that here. User explicitly asked for
        # "only live props" (2026-06-21): if you can't exit, it's not
        # really a tradeable position.
        # Note: the depth columns are NaN for any pair we didn't fetch
        # depth on (PredictIt legs, markets that 404'd, etc.). Those
        # stay in — we don't drop on missing data, only on confirmed
        # missing bid.
        def one_sided(row, side):
            bb = row.get(f"depth_{side}_best_bid")
            ba = row.get(f"depth_{side}_best_ask")
            return pd.notna(ba) and (pd.isna(bb) or bb is None or bb <= 0)
        before = len(result)
        result = result[~result.apply(lambda r: one_sided(r, "a") or one_sided(r, "b"), axis=1)]
        if before != len(result):
            print(f"Dropped {before - len(result)} pairs with one-sided orderbook (no bid - can't exit)")

        # Leg-appropriate liquidity (2026-09-23). "Tradeable" used to show
        # YES-buy depth on both legs, but most baskets buy NO on one leg,
        # where YES depth is irrelevant. For each leg, pick the book the
        # basket actually trades:
        #   YES leg            -> YES asks
        #   NO leg, Kalshi     -> resting YES bids (buying NO fills them)
        #   NO leg, Polymarket -> the separate NO token's asks
        # basket_size = contracts fillable at the quoted top-of-book price
        # on BOTH legs — the size the quoted return actually holds for.
        def _num(v):
            return float(v) if v is not None and pd.notna(v) else None

        def _leg(row, side):
            leg = row.get("yes_leg")
            buys_no = leg in ("a", "b") and leg != side
            plat = row.get(f"platform_{side}")
            if not buys_no:
                return (_num(row.get(f"depth_{side}_max_buy_size_at_3pp_edge")),
                        _num(row.get(f"depth_{side}_best_ask_size")))
            if plat == "kalshi":
                return (_num(row.get(f"depth_{side}_max_no_buy_size_at_3pp_edge")),
                        _num(row.get(f"depth_{side}_best_bid_size")))
            return (_num(row.get(f"depth_no_{side}_max_buy_size_at_3pp_edge")),
                    _num(row.get(f"depth_no_{side}_best_ask_size")))

        legs_a = result.apply(lambda r: _leg(r, "a"), axis=1)
        legs_b = result.apply(lambda r: _leg(r, "b"), axis=1)
        result["depth_a_max_at_3pp"] = [x[0] for x in legs_a]
        result["depth_b_max_at_3pp"] = [x[0] for x in legs_b]
        result["basket_size"] = [
            min(ta[1], tb[1]) if ta[1] is not None and tb[1] is not None and r in ("a", "b") else None
            for ta, tb, r in zip(legs_a, legs_b, result["yes_leg"])]

        # Compute suspicion_reasons. >20pp gap, wide depth spread, thin
        # depth all warrant manual verification. (one_sided is no longer
        # a suspicion code — pairs that fail it are dropped above.)
        def book_gap_pp(row):
            """Distance between the two live YES books (0 when the bid-ask
            ranges overlap), else None. raw_gap_pp uses each platform's
            DISPLAY price, and Kalshi's is the last trade, which on thin
            markets sits far from the book (2026-09-25: SOL <$50 last 80c,
            book 3/22c vs Polymarket 5/7c; Tallahassee Ausley last 92c,
            book 46/54c vs 50/51c) and hid same-question pairs as possible
            mismatches."""
            q = [row.get(f"depth_{s}_best_{k}") for s in "ab" for k in ("bid", "ask")]
            if any(v is None or pd.isna(v) for v in q):
                return None
            bid_a, ask_a, bid_b, ask_b = q
            return 100 * max(0.0, bid_a - ask_b, bid_b - ask_a)

        def reasons(row):
            rs = []
            bg = book_gap_pp(row)
            if (bg if bg is not None else (row.get("raw_gap_pp") or 0)) > 20:
                rs.append("wide_gap")
            for side in ("a", "b"):
                bb = row.get(f"depth_{side}_best_bid")
                ba = row.get(f"depth_{side}_best_ask")
                if pd.notna(bb) and pd.notna(ba) and (ba - bb) > 0.15:
                    rs.append(f"wide_spread_{side}")
                m3 = row.get(f"depth_{side}_max_at_3pp")
                if pd.notna(m3) and m3 < 20:
                    rs.append(f"thin_depth_{side}")
            return rs
        result["suspicion_reasons"] = result.apply(reasons, axis=1)
        result["suspicious"] = result["suspicion_reasons"].apply(lambda rs: len(rs) > 0)

        # Scrutinize >30pp pairs by fetching each market's resolution rules
        # and comparing. Pairs where the rules diverge (low similarity)
        # describe different outcomes — they're not real arbs, just markets
        # with similar-sounding questions.
        try:
            from scripts.scrutiny import scrutinize as _scrutinize
        except ImportError:
            try:
                import sys as _sys
                _sys.path.insert(0, str(ROOT))
                from scripts.scrutiny import scrutinize as _scrutinize
            except Exception:
                _scrutinize = None
        if _scrutinize is not None:
            scrut = _scrutinize(result.to_dict(orient="records"), threshold_pp=30)
            def apply_scrut(row):
                k = (str(row.get("market_id_a")), str(row.get("market_id_b")))
                return scrut.get(k)
            result["_scrut"] = result.apply(apply_scrut, axis=1)
            # Drop pairs marked 'drop'
            drop_mask = result["_scrut"].apply(lambda s: bool(s) and s.get("action") == "drop")
            n_drop = int(drop_mask.sum())
            if n_drop:
                print(f"Dropped {n_drop} pairs after rules-text scrutiny (criteria_score < {50}):")
                # Log each drop so a wrongly dropped real arb is auditable
                # in the CI log instead of silently vanishing.
                for _, d in result[drop_mask].iterrows():
                    s = d["_scrut"]
                    print(f"  - [{s.get('reason')} score={s.get('criteria_score')}] "
                          f"{str(d.get('question_a'))[:70]!r} <-> {str(d.get('question_b'))[:70]!r}")
            result = result[~drop_mask].copy()
            # Append warn reason + score for the survivors
            def merge_scrut(row):
                s = row.get("_scrut")
                rs = list(row.get("suspicion_reasons") or [])
                if s and s.get("action") == "warn":
                    rs.append(f"criteria_warn:{s.get('reason')}")
                return rs
            result["suspicion_reasons"] = result.apply(merge_scrut, axis=1)
            result["criteria_score"] = result["_scrut"].apply(lambda s: s.get("criteria_score") if s else None)
            result["suspicious"] = result["suspicion_reasons"].apply(lambda rs: len(rs) > 0)
            result = result.drop(columns=["_scrut"])

    # Only structured matchers may label a pair guaranteed. A basket is
    # only risk-free if both legs resolve on the SAME event, and title
    # similarity can't establish that: on 2026-09-23 ~85% of guaranteed
    # rows were different questions ("2nd place" vs "win", "BTTS" vs
    # "BTTS in 2nd half", "wins" vs "wins by 0-3%"), and the bigger the
    # mismatch the bigger the fake return, so they topped the board.
    # Fuzzy / political pairs keep their math but show as 'unverified'
    # until a structured matcher or curated series map vouches for them
    # (history/MATCHING_REVIEW_2026-09.md §6).
    # Settled-on-one-side check, applied to EVERY match type: if one leg's
    # live book says the outcome is effectively decided (mid ≥93¢ or ≤7¢)
    # while the other is still uncertain, the platforms' rules almost
    # certainly differ (different window start, definition, or source).
    # Kalshi "Taylor Swift new album in 2026" counts EPs/singles from Jan 1
    # and sat at 98¢; Polymarket counts albums "between market creation
    # and Dec 31" and sat at 55¢ — a fake 34% locked return.
    def _mid(row, side):
        if row.get(f"yes_{side}_real"):
            b, a = row.get(f"fillable_bid_{side}"), row.get(f"fillable_ask_{side}")
            if pd.notna(b) and pd.notna(a):
                return (float(b) + float(a)) / 2
        v = row.get(f"implied_prob_{side}")
        return float(v) if pd.notna(v) else None

    def _settled_one_side(row):
        ma, mb = _mid(row, "a"), _mid(row, "b")
        if ma is None or mb is None:
            return False
        settled = lambda m: m >= 0.93 or m <= 0.07
        # Also: both settled but in OPPOSITE directions (Kalshi "Polo
        # Category 2 or above" 99.5¢ vs Polymarket "peak at Category 2"
        # 0.5¢) — the strongest possible sign the rules differ.
        return ((settled(ma) != settled(mb)) and abs(ma - mb) >= 0.20)             or abs(ma - mb) >= 0.86

    one_sided_settle = result.apply(_settled_one_side, axis=1).astype(bool) \
        if len(result) else pd.Series(dtype=bool)
    if "suspicion_reasons" not in result.columns:  # no depth file this run
        result["suspicion_reasons"] = [[] for _ in range(len(result))]
    if one_sided_settle.any():
        result.loc[one_sided_settle, "suspicion_reasons"] = result.loc[one_sided_settle, "suspicion_reasons"].apply(
            lambda rs: list(rs) + ["settled_one_side"] if isinstance(rs, list) else ["settled_one_side"])
        result.loc[one_sided_settle, "suspicious"] = True

    # Threshold basis risk. Kalshi crypto thresholds settle on a CF
    # Benchmarks trimmed mean (spikes filtered); Polymarket's on ANY Binance
    # 1-minute candle high/low. Polymarket YES is therefore strictly easier
    # to trigger, so YES-Polymarket + NO-Kalshi is a true hedge (a wick can
    # even pay both legs) but YES-Kalshi + NO-Polymarket loses BOTH legs
    # when a wick crosses the strike and the trimmed mean doesn't.
    def _yes_platform(row):
        leg = row.get("yes_leg")
        return row.get(f"platform_{leg}") if leg in ("a", "b") else None
    risky_direction = ((result["match_type"] == "threshold")
                       & (result.apply(_yes_platform, axis=1) == "kalshi"))
    if risky_direction.any():
        result.loc[risky_direction, "suspicion_reasons"] = result.loc[risky_direction, "suspicion_reasons"].apply(
            lambda rs: list(rs) + ["basis_risk_direction"])

    # Curated series map (2026-09-24, data/series_map.json): a fuzzy
    # Kalshi<->Polymarket pair whose FAMILY (Kalshi series + Polymarket event
    # slug pattern) was reviewed by reading both rules texts is 'approved'
    # (may be guaranteed) or 'rejected' (dropped). Unreviewed families stay
    # unverified and go to data/processed/series_review.csv.
    from utils.series_map import load as _load_map, status as _map_status, slug_family as _slug_family, market_kind as _market_kind
    _fams = _load_map()
    try:
        _ks = pd.read_csv(ROOT / "data" / "raw" / "kalshi_markets.csv", dtype=str,
                          usecols=["ticker", "series_ticker"])
        _k_series = dict(zip(_ks["ticker"], _ks["series_ticker"]))
        _ps = pd.read_csv(ROOT / "data" / "raw" / "polymarket_markets.csv", dtype=str,
                          usecols=["yes_token_id", "event_slug"])
        _pm_slug = dict(zip(_ps["yes_token_id"], _ps["event_slug"]))
    except Exception as e:
        print(f"  WARN: series-map lookups failed ({e}); fuzzy pairs stay unverified")
        _k_series, _pm_slug = {}, {}
    result["series_status"] = None
    _review = []
    from utils.rules_template import soccer_period as _soccer_period, SOCCER_SERIES as _SOCCER_SERIES
    from utils.rules_template import load_template_refs as _load_trefs, template_match as _template_match
    _tref_files = [ROOT / "tests" / "data" / "reviewed_families.json", ROOT / "data" / "template_refs.json"]
    _trefs = _load_trefs(_tref_files, withdrawn={
        f"{f.get('kalshi_series')} | {f.get('polymarket_event_slug_regex')}"
        for f in _fams if f.get("status") == "rejected"})
    _tref_names = {r["family"] for r in _trefs}
    _new_refs = []
    result["template_of"] = None
    result["safe_yes"] = None
    from scripts import scrutiny as _tscr
    _tcache = _tscr._load_cache()
    # Batch-prefetch rules texts for the Kalshi-Polymarket title pairs the
    # family / template checks below may read (2026-10-12).
    _kpm = (result["match_type"] == "fuzzy") & (result["platform_a"] == "kalshi") & (result["platform_b"] == "polymarket")
    _nk, _np = _tscr.prefetch_rules(result.loc[_kpm, "market_id_a"].astype(str), result.loc[_kpm, "market_id_b"].astype(str), _tcache)
    if _nk or _np:
        print(f"Rules prefetch: {_nk} Kalshi + {_np} Polymarket markets not cached")
    _kp = ((result["match_type"] == "fuzzy") & (result["platform_a"] == "kalshi")
           & (result["platform_b"] == "polymarket"))
    for idx in result.index[_kp]:
        ser = _k_series.get(str(result.at[idx, "market_id_a"]))
        slug = _pm_slug.get(str(result.at[idx, "market_id_b"]))
        if not slug:
            # Fall back to the event slug inside the pair's own deep link
            # (polymarket.com/event/{event_slug}/{market_slug}).
            _m = re.search(r"polymarket\.com/event/([^/?#]+)", str(result.at[idx, "url_b"] or ""))
            slug = _m.group(1) if _m else None
        _mm = re.search(r"polymarket\.com/event/[^/?#]+/([^/?#]+)", str(result.at[idx, "url_b"] or ""))
        _mslug = _mm.group(1) if _mm else None
        st, _e = _map_status(_fams, ser, slug, pm_market_slug=_mslug)
        _tf = None
        _read = None     # both rules texts read? (health tells a failed fetch from a failed check)
        # Mention markets ("What will X say?") are rejected by rule until both
        # rule sets can be read side by side: Kalshi counts plural / possessive
        # forms, Polymarket's counting rules live in a separate PDF, and the
        # thresholds differ ("ICE" vs "ICE 3+ times"; GM "Tariff" showed a
        # 132% 'return'). New companies / events appear every week.
        if st == "unreviewed" and ser and "MENTION" in str(ser):
            st = "rejected"
        # Rules-text template (2026-10-10): an unreviewed soccer BTTS /
        # correct-score pair whose two rules texts state the same standard
        # period clause counts as checked ('template'); see
        # utils/rules_template.py. Rejected families stay rejected.
        if st == "unreviewed" and ser and _SOCCER_SERIES.match(str(ser)):
            _per = _soccer_period(_tscr.get_rules("kalshi", result.at[idx, "market_id_a"], _tcache),
                                  _tscr.get_rules("polymarket", result.at[idx, "market_id_b"], _tcache))
            if _per:
                st = "template"
        # Template match against human-reviewed families (2026-10-12; see
        # utils/rules_template.template_match): both rules texts, names /
        # dates / numbers masked, must match both texts of an approved
        # family, and nothing may block it (extra time on one side only,
        # rejected-only phrases).
        if st == "unreviewed" and ser:
            _kt = _tscr.get_rules("kalshi", result.at[idx, "market_id_a"], _tcache)
            _pt = _tscr.get_rules("polymarket", result.at[idx, "market_id_b"], _tcache)
            _read = bool(_kt and _pt)
            if _kt and _pt:
                _tf, _ts = _template_match(_kt, _pt, result.at[idx, "question_a"], result.at[idx, "question_b"], _trefs)
                if _tf:
                    st = "template"
                    result.at[idx, "template_of"] = f"{_tf.split(' | ')[0]} ({_ts:.0%})"
        # Grow the reference set from human approvals (no lapse date, not
        # model-reviewed): each hand review makes later families automatic.
        if st == "approved" and _e is not None and not _e.get("review_by") and _e.get("reviewed_by") != "model":
            _fam_key = f"{_e['kalshi_series']} | {_e['polymarket_event_slug_regex']}"
            if _fam_key not in _tref_names:
                _kt = _tscr.get_rules("kalshi", result.at[idx, "market_id_a"], _tcache)
                _pt = _tscr.get_rules("polymarket", result.at[idx, "market_id_b"], _tcache)
                if _kt and _pt:
                    _new_refs.append({"family": _fam_key, "status": "approved",
                                      "kalshi_q": result.at[idx, "question_a"], "poly_q": result.at[idx, "question_b"],
                                      "kalshi_rules": _kt, "poly_rules": _pt})
                    _tref_names.add(_fam_key)
        result.at[idx, "series_status"] = st
        # Reviewed safe direction (2026-10-13): a family whose deadlines
        # differ (Polymarket "Other" after a date, Kalshi open longer) records
        # which platform's YES leg is the hedge; the window check enforces it.
        if st == "approved" and _e is not None and _e.get("safe_yes"):
            result.at[idx, "safe_yes"] = _e["safe_yes"]
        # A template match inherits its reference family's safe direction
        # (2026-10-19): NBA DPOY was approved off Sixth Man of the Year, whose
        # Polymarket co-winner / Jun 30 clauses make only YES Kalshi a hedge -
        # the masked texts match, so the same clauses are there.
        if st == "template" and _tf:
            _ref = next((f for f in _fams if f"{f.get('kalshi_series')} | {f.get('polymarket_event_slug_regex')}" == _tf), None)
            if _ref is not None and _ref.get("safe_yes"):
                result.at[idx, "safe_yes"] = _ref["safe_yes"]
        if st == "unreviewed":
            # A new market kind inside an approved family is queued with its
            # kind so the reviewer knows what to read (2026-09-26).
            _fam = _slug_family(slug)
            if _e is not None and _e.get("status") == "approved" and _market_kind(_mslug):
                _fam = f"{_fam} [{_market_kind(_mslug)}]"
            _review.append({"kalshi_series": ser, "polymarket_family": _fam,
                            "arb_type": result.at[idx, "arb_type"],
                            "return_pct": result.at[idx, "guaranteed_return_pct"],
                            "question_a": result.at[idx, "question_a"],
                            "question_b": result.at[idx, "question_b"],
                            "url_a": result.at[idx, "url_a"], "url_b": result.at[idx, "url_b"],
                            "rules_read": bool(_read)})
    _tscr._save_cache(_tcache)
    if _new_refs:
        import json as _json
        _p = ROOT / "data" / "template_refs.json"
        try:
            _cur = _json.loads(_p.read_text(encoding="utf8"))
        except (OSError, ValueError):
            _cur = []
        _p.write_text(_json.dumps(_cur + _new_refs, ensure_ascii=False, indent=0), encoding="utf8")
        print(f"Template references: +{len(_new_refs)} human-approved families -> data/template_refs.json")
    _rej = result["series_status"] == "rejected"
    if _rej.any():
        print(f"Dropped {int(_rej.sum())} pairs from REJECTED series families (data/series_map.json):")
        for _, d in result[_rej].iterrows():
            print(f"  - {str(d.get('question_a'))[:60]!a} <-> {str(d.get('question_b'))[:60]!a}")
        result = result[~_rej].copy()
    if _review:
        rv = pd.DataFrame(_review)
        grp = (rv.groupby(["kalshi_series", "polymarket_family"], dropna=False)
                 .agg(pairs=("question_a", "size"),
                      baskets=("arb_type", lambda s: int(s.isin(["guaranteed", "unverified"]).sum())),
                      best_return_pct=("return_pct", "max"),
                      example_a=("question_a", "first"), example_b=("question_b", "first"),
                      url_a=("url_a", "first"), url_b=("url_b", "first"),
                      # pairs whose two rules texts were both read (2026-12-28)
                      rules_read=("rules_read", "sum"))
                 .reset_index().sort_values(["baskets", "pairs"], ascending=False))
    else:
        grp = pd.DataFrame(columns=["kalshi_series", "polymarket_family", "pairs", "baskets",
                                    "best_return_pct", "example_a", "example_b", "url_a", "url_b",
                                    "rules_read"])
    # Always rewrite: an empty queue must replace a stale file, not keep it.
    grp.to_csv(PROCESSED / "series_review.csv", index=False)
    print(f"Review queue: {len(grp)} unreviewed series families -> data/processed/series_review.csv")

    # Window containment (2026-09-24): a basket is a hedge only if the YES
    # leg's resolution window contains the NO leg's. Kalshi "Hawaii
    # hurricane landfall" counts the 2026 season (ends Nov 30), Polymarket
    # through Dec 31 — the basket bought YES on Kalshi, which loses BOTH
    # legs on a December landfall. Rules text is fetched (7-day cache) only
    # for rows that would show a basket.
    basket_rows = result["arb_type"].isin(["guaranteed", "unverified"]) & result["yes_leg"].isin(["a", "b"])
    window_bad = pd.Series(False, index=result.index)
    # A title whose bucket its own rules text contradicts (2026-12-29): the
    # pair was matched and directed on the title, so it is held back as
    # "rules text differs" (criteria_warn:bucket).
    bucket_bad = pd.Series(False, index=result.index)
    if basket_rows.any():
        try:
            from scripts import scrutiny as _scr
            from utils.rules_window import yes_window_contains_no
        except ImportError:
            import sys as _s2
            _s2.path.insert(0, str(ROOT))
            from scripts import scrutiny as _scr
            from utils.rules_window import yes_window_contains_no
        _cache = _scr._load_cache()
        # Kalshi close dates, used as a leg's window end when its rules text
        # has none — only for structured match types that skip the family
        # review (reviewed families record deadline caveats by hand).
        from datetime import date as _date
        try:
            _kc = pd.read_csv(ROOT / "data" / "raw" / "kalshi_markets.csv", dtype=str,
                              usecols=["ticker", "close_date"]).dropna()
            _k_close = dict(zip(_kc["ticker"], _kc["close_date"]))
        except Exception:
            _k_close = {}

        def _close_fallback(row, side):
            # Template-matched families had no human read either (2026-10-13:
            # Polymarket 'Will Spain win the 2026-27 UEFA Nations League?' is
            # 'Other' if the final is postponed past Jun 13; Kalshi closes Jun 28).
            if row.get("match_type") not in ("primary-nominee",) and \
                    not str(row.get("match_type", "")).startswith("tournament") and \
                    row.get("series_status") != "template":
                return None
            if row.get(f"platform_{side}") != "kalshi":
                return None
            cd = _k_close.get(str(row.get(f"market_id_{side}")))
            try:
                return _date.fromisoformat(str(cd)[:10])
            except ValueError:
                return None

        for idx in result.index[basket_rows]:
            row = result.loc[idx]
            ys = row["yes_leg"]; ns = "b" if ys == "a" else "a"
            y_txt = _scr.get_rules(row[f"platform_{ys}"], row[f"market_id_{ys}"], _cache)
            n_txt = _scr.get_rules(row[f"platform_{ns}"], row[f"market_id_{ns}"], _cache)
            ok, why = yes_window_contains_no(y_txt, n_txt,
                                             yes_end_fallback=_close_fallback(row, ys),
                                             no_end_fallback=_close_fallback(row, ns))
            from utils.proposition import rules_bucket_differs as _rbd
            for _s, _txt in ((ys, y_txt), (ns, n_txt)):
                if _rbd(row.get(f"question_{_s}"), _txt):
                    bucket_bad.at[idx] = True
                    print(f"  title bucket differs from its rules text: {str(row.get(f'question_{_s}'))[:60]!a}")
            if ok and row.get("safe_yes") and row[f"platform_{ys}"] != row.get("safe_yes"):
                ok, why = False, f"family review: only YES on {row.get('safe_yes')} is hedged"
            if not ok:
                window_bad.at[idx] = True
                print(f"  window mismatch: {str(row.get('question_a'))[:60]!a} - {why}")
        _scr._save_cache(_cache)
        result.loc[window_bad, "suspicion_reasons"] = result.loc[window_bad, "suspicion_reasons"].apply(
            lambda rs: list(rs) + ["window_mismatch"])
        result.loc[window_bad, "suspicious"] = True
        result.loc[bucket_bad, "suspicion_reasons"] = result.loc[bucket_bad, "suspicion_reasons"].apply(
            lambda rs: list(rs) + ["criteria_warn:bucket"])
        result.loc[bucket_bad, "suspicious"] = True

    # Election resolution window (2026-09-26). Between election day and
    # swearing-in the two platforms' rules genuinely diverge: Kalshi party
    # markets pay on who takes office, Polymarket on the certified result /
    # official vote count. Recounts, contested calls and certification
    # disputes all live in that window, so election baskets are shown but
    # not called guaranteed until Jan 31.
    _today = datetime.now(timezone.utc).date().isoformat()
    election_window = pd.Series(False, index=result.index)
    if ELECTION_SETTLING[0] <= _today <= ELECTION_SETTLING[1]:
        # 2026-10-13: also title pairs in Kalshi's Elections category (county
        # judges, House seats, mayors paired by candidate name).
        election_window = (result["arb_type"] == "guaranteed") & (
            result["match_type"].isin(["general", "political"])
            | ((result["match_type"] == "fuzzy") & (result["category"].astype(str) == "Elections")
               & (result["settle_date"].astype(str).str[:10] <= ELECTION_SETTLING[1])))
        if election_window.any():
            result.loc[election_window, "suspicion_reasons"] = result.loc[election_window, "suspicion_reasons"].apply(
                lambda rs: list(rs) + ["election_settling"])

    # In play (2026-10-19). Once a game has kicked off its books move every
    # few seconds, and the two legs are fetched minutes apart: Athletic vs
    # Valencia showed BOTH "Athletic wins" (20.8%) and "Valencia wins"
    # (16.3%) as locked baskets mid-game. Every basket the old 15% cap held
    # back with no other warning was a match-day soccer game.
    in_play = pd.Series(False, index=result.index)
    try:
        _pg = pd.read_csv(ROOT / "data" / "raw" / "polymarket_markets.csv", dtype=str)
        _pm_start = dict(zip(_pg["yes_token_id"], _pg["game_start"])) if "game_start" in _pg.columns else {}
    except Exception as e:
        print(f"  WARN: game start times unavailable ({e})")
        _pm_start = {}
    if _pm_start:
        _now = datetime.now(timezone.utc)
        def _started(row):
            for s in "ab":
                if row.get(f"platform_{s}") != "polymarket":
                    continue
                gs = _pm_start.get(str(row.get(f"market_id_{s}")))
                if isinstance(gs, str) and gs:
                    if in_game_window(gs, _now, cap_hours=None if row.get("match_type") == "game" else 8):
                        return True
            return False
        in_play = (result["arb_type"] == "guaranteed") & result.apply(_started, axis=1).astype(bool)
        if in_play.any():
            result.loc[in_play, "suspicion_reasons"] = result.loc[in_play, "suspicion_reasons"].apply(
                lambda rs: list(rs) + ["in_play"])
            print(f"In play: {int(in_play.sum())} game baskets held back (kicked off)")

    # Too small to place (2026-11-12): 7 of 48 guaranteed rows offered 0.5 to
    # 2.7 contracts at the quoted prices.
    too_small = pd.Series(False, index=result.index)
    if "basket_size" in result.columns:
        too_small = (result["arb_type"] == "guaranteed") & result["basket_size"].apply(below_min_size).astype(bool)
        if too_small.any():
            result.loc[too_small, "suspicion_reasons"] = result.loc[too_small, "suspicion_reasons"].apply(
                lambda rs: list(rs) + ["below_min_size"])
            print(f"Too small: {int(too_small.sum())} baskets under {MIN_BASKET_CONTRACTS} contracts held back")

    implausible = (result["arb_type"] == "guaranteed") & (
        pd.to_numeric(result["guaranteed_return_pct"], errors="coerce") > MAX_PLAUSIBLE_RETURN_PCT)
    if implausible.any():
        result.loc[implausible, "suspicion_reasons"] = result.loc[implausible, "suspicion_reasons"].apply(
            lambda rs: list(rs) + ["implausible_return"])
        result.loc[implausible, "suspicious"] = True
    unverified = (((result["arb_type"] == "guaranteed")
                   & ~result["match_type"].isin(VERIFIED_MATCH_TYPES)
                   & ~result["series_status"].isin(["approved", "template"]))
                  | implausible
                  | in_play
                  | too_small
                  | election_window
                  | ((result["arb_type"] == "guaranteed") & window_bad)
                  | ((result["arb_type"] == "guaranteed") & one_sided_settle)
                  | ((result["arb_type"] == "guaranteed") & risky_direction)
                  # rules text looked different (scrutiny now warns, not drops)
                  | ((result["arb_type"] == "guaranteed") & result["suspicion_reasons"].apply(
                      lambda rs: isinstance(rs, list) and any(str(x).startswith("criteria_warn") for x in rs))))
    if unverified.any():
        result.loc[unverified, "arb_type"] = "unverified"
        # Say WHY — "unverified match" was misleading for a correctly matched
        # pair downgraded for basis risk or an implausible return.
        def _why(rs):
            rs = rs if isinstance(rs, list) else []
            if "basis_risk_direction" in rs:
                return "BASIS RISK — YES on Kalshi (trimmed-mean index) + NO on Polymarket (any Binance wick) loses both legs if a wick crosses the strike but the index doesn't. "
            if "window_mismatch" in rs:
                return "WINDOW MISMATCH — YES is on the narrower resolution window; an event in the gap loses both legs. "
            if "settled_one_side" in rs:
                return "ONE SIDE SETTLED — one market is effectively decided and the other isn't; the rules probably differ. "
            if any(str(x).startswith("criteria_warn") for x in rs):
                return "RULES TEXT DIFFERS — read both markets' rules before trading. "
            if "in_play" in rs:
                return "IN PLAY — the game has started; quotes move faster than both legs can be bought. "
            if "election_settling" in rs:
                return "ELECTION SETTLING — between election day and swearing-in Kalshi pays on who takes office, Polymarket on the certified result; recounts or disputes can split them. "
            if "below_min_size" in rs:
                return f"TOO SMALL - fewer than {MIN_BASKET_CONTRACTS} contracts at these prices (Polymarket's minimum order; Kalshi rounds its fee up to the cent). "
            if "implausible_return" in rs:
                return f"CHECK BY HAND — return above {MAX_PLAUSIBLE_RETURN_PCT:.0f}%; past cases this large were different questions or live games. "
            return "UNVERIFIED MATCH — confirm both legs resolve on the same event. "
        result.loc[unverified, "action"] = (
            result.loc[unverified, "suspicion_reasons"].apply(_why)
            + result.loc[unverified, "action"].fillna(""))
        print(f"Downgraded {int(unverified.sum())} guaranteed -> unverified")

    # Drop pairs whose settle_date is in the past. Upstream APIs sometimes
    # keep already-resolved markets in their "active" feed for a few days
    # (Kalshi event-of-the-week markets, Polymarket weekly Netflix charts);
    # those pairs can't be traded and just clutter the dashboard. Rows
    # with no settle_date or with sentinel '9999-99-99' are KEPT so we
    # don't silently lose rows that are tradeable but date-less.
    today_iso = datetime.now(timezone.utc).date().isoformat()
    def _is_past(s):
        if not isinstance(s, str) or s in ("", "9999-99-99"):
            return False
        return s < today_iso
    before = len(result)
    result = result[~result["settle_date"].apply(_is_past)].copy()
    dropped_past = before - len(result)
    if dropped_past:
        print(f"Dropped {dropped_past} pairs with settle_date in the past (today is {today_iso})")

    # Yearly rate of each basket's locked return (annualized_return_pct).
    _t0 = datetime.now(timezone.utc).date()
    def _days(s):
        try:
            return (datetime.fromisoformat(str(s)[:10]).date() - _t0).days
        except ValueError:
            return None
    _is_basket = result["arb_type"].isin(["guaranteed", "unverified"])
    result["annualized_return_pct"] = [
        annualized_return_pct(r, _days(s)) if b else None
        for r, s, b in zip(result["guaranteed_return_pct"], result["settle_date"], _is_basket)]

    # 'suspicious' (hidden by default on the dashboard) = the two legs may
    # not be the same question. Liquidity notes (thin depth, wide spread)
    # stay in suspicion_reasons for the ⚠ tooltip but don't hide a row: the
    # real BNB <$500 basket (5.9%) was hidden by default for thin_depth
    # alone (2026-09-25), and capacity is already shown on the row.
    MISMATCH_REASONS = {"wide_gap", "settled_one_side", "window_mismatch",
                        "implausible_return", "basis_risk_direction"}
    if "suspicion_reasons" in result.columns:
        result["suspicious"] = result["suspicion_reasons"].apply(
            lambda rs: isinstance(rs, list) and any(
                (x in MISMATCH_REASONS) or str(x).startswith("criteria_warn") for x in rs))

    # Sort: guaranteed first, then by settle_date asc (soonest), then raw_gap desc
    result["_is_guaranteed"] = (result["arb_type"] == "guaranteed").astype(int)
    result["_settle_sort"] = result["settle_date"].replace("", "9999-99-99")
    result = result.sort_values(
        ["_is_guaranteed", "_settle_sort", "raw_gap_pp"],
        ascending=[False, True, False]
    ).drop(columns=["_is_guaranteed", "_settle_sort"])

    guaranteed = result[result["arb_type"] == "guaranteed"]
    profitable = result[result["profitable_onesided"] & (result["arb_type"] == "one-sided")]
    print(f"Guaranteed arb opportunities: {len(guaranteed)}")
    print(f"Profitable one-sided: {len(profitable)}")
    print(f"Total pairs: {len(result)}")

    if not guaranteed.empty:
        print("\nTop guaranteed arb (by settle date):")
        cols = ["platform_a", "platform_b", "question_a", "settle_date", "raw_gap_pp", "guaranteed_return_pct"]
        print(guaranteed[cols].head(20).to_string(index=False))

    # Write JS
    def clean(v):
        if isinstance(v, float) and np.isnan(v):
            return None
        if isinstance(v, list):
            return v  # lists (e.g. suspicion_reasons) are valid JSON, pass through
        if pd.isna(v):
            return None
        return v

    # Drop empty fields and round floats (2026-10-12): the soccer fixture
    # matcher took the board to ~3,300 rows / 8.6 MB with 84 mostly-empty
    # fields per row. The page reads a missing field like null.
    def _slim(v):
        v = clean(v)
        return round(v, 4) if isinstance(v, float) else v
    # Order-book detail the page never reads (2026-10-13: game spreads /
    # totals took the board to ~4,900 rows / 9.7 MB, a third of it these).
    # The page uses only depth_*_max_at_3pp ("Tradeable"); the full depth
    # stays in data/raw/orderbook_depth.csv. The "Buy Yes on X at ..." action
    # text (nothing reads it) is kept on basket rows only (2026-10-14:
    # 7,400 rows, 0.5 MB).
    def _board_field(k):
        if k.startswith("depth_"):
            return k.endswith("_max_at_3pp")
        return k not in ("fillable_bid_a", "fillable_bid_b", "fillable_no_bid_a", "fillable_no_bid_b",
                         "fee_model", "arb_uses_live_book")
    records = [{k: sv for k, v in row.items() if _board_field(k) and (sv := _slim(v)) is not None
                and (k != "action" or row.get("arb_type") in ("guaranteed", "unverified"))}
               for row in result.to_dict(orient="records")]
    _write_job_summary(result)
    for f in _lapsing_approvals():
        print(f"  NOTE: series-map approval {f['kalshi_series']} lapses {f['review_by']} — re-read rules before then")

    out = ROOT / "docs" / "arb_data.js"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("const ARB = ")
        json.dump({
            # updated_at = when these PRICES were checked (every run, incl.
            # the 2-hourly re-price). markets_scraped_at = when the market
            # universe / pairs were last rebuilt by a full refresh.
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "markets_scraped_at": _markets_scraped_at(),
            "mode": "reprice" if __import__("os").environ.get("PRED_ARB_REPRICE") == "1" else "full",
            "fees": FEES,
            "total": len(records),
            "guaranteed_count": len(guaranteed),
            "races": records,
        }, f, separators=(",", ":"), default=str)
        f.write(";")
    print(f"\nWrote {len(records)} pairs to docs/arb_data.js")


if __name__ == "__main__":
    run()
