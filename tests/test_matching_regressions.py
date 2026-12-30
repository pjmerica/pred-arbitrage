"""Regression cases for fake-arb incidents. Each case is a real title pair
that once produced a fake 'guaranteed' arb (or a real one we must keep).

Run: py -m pytest tests/
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from utils.election_shapes import party_win_side
from utils.links import polymarket_url
from scripts.matcher import match_political, match_threshold_pairs, political_contract_type
from scripts.elections import race_id_agrees_with_title


# ── election party-win allowlist (2026-09-23) ──────────────────────────────

@pytest.mark.parametrize("title,side", [
    ("Will the Democratic Party win the AZ-02 House seat?", "dem"),
    ("Will the Republican Party candidate win the NY-17 House election?", "rep"),
    ("Will the Democrats win the Maine Senate race in 2026?", "dem"),
    ("Will Democratic win the House race for WI-1?", "dem"),              # Kalshi raw
    ("Will a Republican win the House race for PA-7?", "rep"),            # Kalshi raw
    ("Will the Republican party win the governorship in Nevada", "rep"),  # Kalshi raw
    ("Will Democratics win the Senate race in Alaska?", "dem"),           # Kalshi raw
])
def test_party_win_accepts_plain_winner(title, side):
    assert party_win_side(title) == side


@pytest.mark.parametrize("title", [
    # margin-of-victory buckets (fake AZ-02 / NV-GOV / TN-SEN arbs)
    "Will the Democratic Party candidate win the AZ-02 House election by 0%-3%?",
    "Will the Republican Party candidate win the 2026 Tennessee Senate election by 45% or more?",
    "Will the Democratic Party candidate win the first round of the 2026 Georgia Senate election by 0%-3%?",
    # combos (fake 43% Alaska arb)
    "Will Democrats win the Alaska Governor election and Republicans win the Alaska Senate election?",
    "Will Democrats sweep the Alaska Senate and Governor elections?",
    "Will the Alaska Democrat perform best among these tossup Senate races?",
])
def test_party_win_rejects_derivatives(title):
    assert party_win_side(title) is None


@pytest.mark.parametrize("title", [
    "Will the Kansas 2026 Senate race be within 5%?",
    "Will Ohio have the closest Governor's race in 2026?",
    "Kansas Senate winner? — Adam Hamilton",
])
def test_political_never_matches_other_or_derivative(title):
    assert political_contract_type(title) not in ("party_winner", "candidate")


def _mk(rows, platform):
    df = pd.DataFrame(rows)
    df["platform"] = platform
    df["settle_date"] = ""
    return df


def test_margin_bucket_does_not_become_party_leg():
    """The highest-liquidity market per race must not win if it's a
    margin bucket (fake TN Senate 80% arb)."""
    pm = _mk([
        {"market_id": "margin", "question": "Will the Republican Party candidate win the 2026 Tennessee Senate election by 45% or more?",
         "race_id": "2026-SEN-TN", "implied_prob": 0.1, "liquidity": 1e6},
    ], "polymarket")
    pi = _mk([
        {"market_id": "pi-r", "question": "Which party will win the 2026 US Senate election in Tennessee? — Republican",
         "race_id": "2026-SEN-TN", "implied_prob": 0.95, "open_interest": 0},
    ], "predictit")
    assert match_political({"polymarket": pm, "predictit": pi}).empty


# ── threshold strike tolerance (2026-07-31) ────────────────────────────────

def test_threshold_requires_near_equal_strike():
    k = _mk([{"market_id": "k3", "question": "How high will XRP get in 2026? — Above $3.00",
              "implied_prob": 0.3, "category": "Crypto"}], "kalshi")
    p = _mk([{"market_id": "p32", "question": "Will XRP reach $3.20 by December 31, 2026?",
              "implied_prob": 0.2, "category": "Crypto"},
             {"market_id": "p30", "question": "Will XRP reach $3.00 by December 31, 2026?",
              "implied_prob": 0.3, "category": "Crypto"}], "polymarket")
    out = match_threshold_pairs({"kalshi": k, "polymarket": p})
    assert list(out["market_id_b"]) == ["p30"]


def test_threshold_rejects_adjacent_rung():
    """ETH $3,250 paired with both $3,300 and $3,200 under a 2% window."""
    k = _mk([{"market_id": "k", "question": "How high will ETH get in September? — Above $3,250.00",
              "implied_prob": 0.3, "category": "Crypto"}], "kalshi")
    p = _mk([{"market_id": "p1", "question": "Will Ethereum reach $3,300 in September?",
              "implied_prob": 0.2, "category": "Crypto"},
             {"market_id": "p2", "question": "Will Ethereum reach $3,200 in September?",
              "implied_prob": 0.4, "category": "Crypto"}], "polymarket")
    assert match_threshold_pairs({"kalshi": k, "polymarket": p}).empty


def test_county_market_is_not_candidate_win():
    assert political_contract_type(
        "California Governor: which counties will Steve Hilton win? — Orange") == "derivative"


@pytest.mark.parametrize("race_id,title,ok", [
    # Kalshi SENATELA-26 is actually the Kentucky race (their ticker bug)
    ("2026-SEN-LA", "Will Republicans win the Senate race in Kentucky?", False),
    ("2026-SEN-LA", "Will Republicans win the Senate race in Louisiana?", True),
    ("2026-H-AZ-02", "Will Democratic win the House race for AZ-2?", True),
    ("2026-H-AZ-02", "Some title with no state", True),
])
def test_ticker_race_id_must_agree_with_title(race_id, title, ok):
    assert race_id_agrees_with_title(race_id, title) is ok


def test_threshold_keeps_rounding_drift():
    k = _mk([{"market_id": "k", "question": "How high will Bitcoin get in 2026? — Above $199,999.99",
              "implied_prob": 0.1, "category": "Crypto"}], "kalshi")
    p = _mk([{"market_id": "p", "question": "Will Bitcoin reach $200,000 by December 31, 2026?",
              "implied_prob": 0.1, "category": "Crypto"}], "polymarket")
    assert len(match_threshold_pairs({"kalshi": k, "polymarket": p})) == 1


# ── deep links ─────────────────────────────────────────────────────────────

def test_polymarket_url_deep_links_market():
    assert polymarket_url("what-price-will-xrp-hit-before-2027", "will-xrp-reach-3-by-dec") == \
        "https://polymarket.com/event/what-price-will-xrp-hit-before-2027/will-xrp-reach-3-by-dec"
    assert polymarket_url("single", "single") == "https://polymarket.com/event/single"
    assert polymarket_url("ev", float("nan")) == "https://polymarket.com/event/ev"
    assert polymarket_url(None, None) is None


# ── outcome-signature gate for fuzzy pairs (2026-09-23) ────────────────────

from utils.proposition import incompatibility, kalshi_game_date, slug_game_date


@pytest.mark.parametrize("a,b", [
    ("Big Brother Season 28 — 2nd place — Taylor Brown", "Will Taylor Brown win Big Brother season 28?"),
    ("Big Brother Season 28 — 2nd place — Dee Valladares", "Will Dee Valladares come in third-place on Big Brother season 28?"),
    ("Dancing with the Stars Season 35 — Top 3 Finishers — Julia Stiles", "Will Julia Stiles win Dancing With the Stars: Season 35?"),
    ("Barcelona vs Paris FC: BTTS — Both Teams To Score", "FC Barcelona vs. Paris FC: Both Teams to Score in Second Half"),
    ("Austria vs Israel: BTTS — Both Teams To Score", "Australia vs. Brazil: Both Teams to Score"),
    ("Republic of Korea vs Ecuador: BTTS — Both Teams To Score", "Israel vs. Republic of Ireland: Both Teams to Score"),
    ("Northern Ireland vs Hungary: BTTS — Both Teams To Score", "Georgia vs. Northern Ireland: Both Teams to Score"),
    ("46th FIDE Chess Olympiad Women's Tournament Winner — China", "Will China win the 46th FIDE Chess Olympiad Open Tournament?"),
    ("League Phase Top Finisher — Real Madrid", "Will Real Madrid finish last in UCL league phase?"),
    ("2028 UEFA Euros Qualifiers — Northern Ireland", "Will Northern Ireland win the UEFA EURO 2028?"),
    ("Dancing with the Stars Season 35 — Finalists — Maura Higgins", "Will Maura Higgins win Dancing With the Stars: Season 35?"),
    ("Worlds 2026 Quarterfinalists — Hanwha Life Esports", "Will Hanwha Life Esports win Worlds 2026?"),
    ("Tokyo V vs Tokyo: Spread — Tokyo V wins by more than 2.5 goals", "Spread: FC Tōkyō (-2.5)"),
    ("What will Trump say during his rally in Arizona? — ICE", "Will Trump say \"ICE\" 3+ times during his Midterm Rally in Arizona?"),
    ("Will the Arizona Cardinals make the 2027 NFL Playoffs?", "Will the Arizona Cardinals win the 2027 NFL league championship?"),
    ("2026 FIFA World Cup Winner — Argentina", "Will Argentina reach the 2026 FIFA World Cup final?"),
    ("How high will XRP get in September? — Above $1.70", "Will the price of XRP be above $1.70 on September 25?"),
    ("Time's Person of the Year for 2026 — Mojtaba Khamenei", "Will Ali Khamenei be TIME Person of the Year 2026?"),
    ("Will a hurricane make landfall in Hawaii in 2026? — Before 2027", "Will any Category 5 hurricane make landfall in the US in before 2027?"),
])
def test_signature_rejects_different_outcomes(a, b):
    assert incompatibility(a, b) is not None


@pytest.mark.parametrize("a,b", [
    ("Big Brother Season 28 — Winner — Taylor Brown", "Will Taylor Brown win Big Brother season 28?"),
    ("Big Brother Season 28 — 3rd place  — Dee Valladares", "Will Dee Valladares come in third-place on Big Brother season 28?"),
    ("Ballon d'Or 2026: Top 3 Finishers — Lamine Yamal", "Will Lamine Yamal finish in the top 3 of the 2026 Ballon d'Or?"),
    ("Republic of Korea vs Ecuador: First Half BTTS — 1st Half: Both Teams To Score", "Korea Republic vs. Ecuador: Both Teams to Score in First Half"),
    ("New York RB vs Saint Louis: BTTS — Both Teams To Score", "New York Red Bulls vs. St. Louis City SC: Both Teams to Score"),
    ("Gibraltar vs Sao Tome and Principe: BTTS — Both Teams To Score", "Gibraltar vs. São Tomé e Príncipe: Both Teams to Score"),
    ("Toronto vs Baltimore: Extra Innings — Game goes to extra innings", "Will the game go to extra innings?: Toronto Blue Jays vs. Baltimore Orioles"),
    ("Hurricane Polo category? — Category 5 or above", "Will Hurricane Polo peak at Category 5?"),
    ("Bulgarian presidential election winner? — Vasil Terziev", "Will Vassil Terziev win the next Bulgarian presidential election?"),
    ("2028 Democratic presidential nominee — Alexandria Ocasio-Cortez", "Will Alexandria Ocasio-Cortez win the 2028 Democratic presidential nomination?"),
    ("How high will XRP get in 2026? — Above $3.00", "Will XRP reach $3.00 by December 31, 2026?"),
    ("Lightweight Title Holder on Dec 31, 2026? — Arman Tsarukyan", "Will Arman Tsarukyan be the UFC Lightweight Champion on December 31, 2026?"),
    ("Who will recognize Palestine before 2027? — USA", "Will the US recognize Palestine before 2027?"),
])
def test_signature_keeps_same_outcome(a, b):
    assert incompatibility(a, b) is None


def test_same_matchup_different_day_rejected():
    """MLB series repeat the matchup on consecutive days."""
    a = "Toronto vs Baltimore: Extra Innings — Game goes to extra innings"
    b = "Will the game go to extra innings?: Toronto Blue Jays vs. Baltimore Orioles"
    ga = kalshi_game_date("KXMLBEXTRAS-26SEP232210TORBAL-EXTRAS")
    gb = slug_game_date("mlb-tor-bal-2026-09-22")
    assert (ga, gb) == ("2026-09-23", "2026-09-22")
    assert incompatibility(a, b, ga, gb) == "game date 2026-09-23 vs 2026-09-22"
    assert incompatibility(a, b, ga, "2026-09-23") is None
    assert incompatibility(a, b, float("nan"), None) is None


# ── basket direction (threshold basis risk, 2026-09-23) ────────────────────

from scripts.arb_scanner import compute_arb


def test_compute_arb_reports_yes_leg():
    # A cheap YES on B + cheap NO on A → basket buys YES on leg b.
    r = compute_arb(0.8, 0.1, 0.02, 0.02,
                    bid_a=0.80, ask_a=0.81, bid_b=0.10, ask_b=0.12,
                    no_bid_a=0.18, no_ask_a=0.19, no_bid_b=0.88, no_ask_b=0.90)
    assert r["arb_type"] == "guaranteed" and r["yes_leg"] == "b"
    r = compute_arb(0.5, 0.5, 0.02, 0.02,
                    bid_a=0.49, ask_a=0.51, bid_b=0.49, ask_b=0.51,
                    no_bid_a=0.49, no_ask_a=0.51, no_bid_b=0.49, no_ask_b=0.51)
    assert r["arb_type"] == "price-gap" and r["yes_leg"] is None


@pytest.mark.parametrize("a,b,same", [
    ("Poland vs Bosnia and Herzegovina: Correct Score — Poland wins 2-0",
     "Exact Score: Poland 0 - 2 Bosnia and Herzegovina?", False),   # opposite winner
    ("Poland vs Bosnia and Herzegovina: Correct Score — Poland wins 2-0",
     "Exact Score: Poland 2 - 0 Bosnia and Herzegovina?", True),
    ("Poland vs Bosnia and Herzegovina: Correct Score — Bosnia and Herzegovina wins 1-0",
     "Exact Score: Poland 0 - 1 Bosnia and Herzegovina?", True),
    ("Poland vs Bosnia and Herzegovina: Correct Score — Draw 1-1",
     "Exact Score: Poland 1 - 1 Bosnia and Herzegovina?", True),
    ("Poland vs Bosnia and Herzegovina: Correct Score — Poland wins 1-0",
     "Poland vs. Bosnia and Herzegovina: Both Teams to Score", False),
])
def test_exact_score_orientation(a, b, same):
    assert (incompatibility(a, b) is None) is same


# ── stake sizing must hedge (2026-09-23) ───────────────────────────────────

def test_stakes_buy_equal_contracts_on_both_legs():
    """YES 3.5c on B + NO 90c on A. The old inverse-odds split put $96 on
    the 3.5c leg — 2,750 vs 4 contracts, not a hedge."""
    r = compute_arb(0.9, 0.035, 0.02, 0.0,
                    bid_a=0.09, ask_a=0.10, bid_b=0.03, ask_b=0.035,
                    no_bid_a=0.89, no_ask_a=0.90, no_bid_b=0.96, no_ask_b=0.97)
    assert r["arb_type"] == "guaranteed" and r["yes_leg"] == "b"
    contracts_a = r["stake_a_dollars"] / 0.90    # NO on A
    contracts_b = r["stake_b_dollars"] / 0.035   # YES on B
    assert abs(contracts_a - contracts_b) / contracts_a < 0.01
    assert abs(r["stake_a_dollars"] + r["stake_b_dollars"] - 100) < 0.02
    # profit on $100: 100/0.935 baskets * (1 - 0.935 - 0.02) net each
    assert abs(r["profit_dollars"] - 100 * 0.045 / 0.935) < 0.01


def test_election_fallback_stakes_hedge():
    from scripts.elections import _compute_arb_math
    # Dem 40c on A, Rep 55c on B (each platform partitions to ~1).
    r = _compute_arb_math(0.40, 0.46, 0.59, 0.55, 0.02, 0.0)
    assert r["arb_type"] == "guaranteed"
    assert abs(r["stake_a_dollars"] / 0.40 - r["stake_b_dollars"] / 0.55) < 0.1


@pytest.mark.parametrize("a,b,same", [
    # Kalshi ≥ Cat 2 vs Polymarket exactly Cat 2 (99.5¢ vs 0.5¢)
    ("Hurricane Polo category? — Category 2 or above", "Will Hurricane Polo peak at Category 2?", False),
    # Cat 5 is the top of the scale: ≥5 == exactly 5
    ("Hurricane Polo category? — Category 5 or above", "Will Hurricane Polo peak at Category 5?", True),
])
def test_bound_or_above_vs_exact(a, b, same):
    assert (incompatibility(a, b) is None) is same


# ── resolution-window containment (2026-09-24) ─────────────────────────────

from utils.rules_window import window, yes_window_contains_no

KALSHI_HAWAII = "If a 74 mph or higher hurricane makes landfall in Hawaii during the 2026 hurricane season, then the market resolves to Yes."
POLY_HAWAII = ("This market will resolve to \"Yes\" if any storm makes landfall in the State of Hawaii at Category 1 "
               "strength or higher ... between market creation and December 31, 2026, 11:59:59 PM ET.")
KALSHI_BTC = "If the Bitcoin spot price according to the CF Bitcoin Real-Time Index is below $55000.00 starting Feb 5, 2026 and before Jan 1, 2027 at 12:00am ET, then the market resolves to Yes."
POLY_BTC = ("This market will immediately resolve to \"Yes\" if any Binance 1 minute candle for Bitcoin (BTC/USDT) "
            "between November 24, 2025, 14:00 and December 31, 2026, 23:59 in the ET timezone has a final \"Low\" price ...")


def test_window_parse():
    import datetime as dt
    assert window(KALSHI_HAWAII) == (None, dt.date(2026, 11, 30))
    assert window(POLY_BTC) == (dt.date(2025, 11, 24), dt.date(2026, 12, 31))
    assert window(KALSHI_BTC) == (dt.date(2026, 2, 5), dt.date(2027, 1, 1))


def test_yes_on_narrower_window_is_not_a_hedge():
    assert yes_window_contains_no(KALSHI_HAWAII, POLY_HAWAII)[0] is False   # YES Kalshi (season) + NO Poly
    assert yes_window_contains_no(POLY_HAWAII, KALSHI_HAWAII)[0] is True


def test_yes_on_wider_window_is_fine():
    assert yes_window_contains_no(POLY_BTC, KALSHI_BTC)[0] is True           # the board's direction
    # Kalshi starts later (Feb 5, 2026): unsafe while that gap is ahead; once
    # it's past, a dip inside it would already have resolved Polymarket YES.
    import datetime as dt
    assert yes_window_contains_no(KALSHI_BTC, POLY_BTC, today=dt.date(2026, 1, 15))[0] is False
    assert yes_window_contains_no(KALSHI_BTC, POLY_BTC, today=dt.date(2026, 9, 25))[0] is True


# ── real fee formulas (2026-09-24) ─────────────────────────────────────────

from utils.fees import leg_fee, kalshi_spec, polymarket_spec, predictit_spec, FEE_SAFETY_MARGIN


def test_fee_formulas_match_published_examples():
    # Polymarket docs: 100 crypto shares at $0.50 -> $1.75
    assert abs(100 * leg_fee("polymarket", polymarket_spec(0.07), 0.50) - 1.75) < 1e-9
    # Kalshi: 0.07 x C x P x (1-P); at 50c = 1.75c per contract
    assert abs(leg_fee("kalshi", kalshi_spec(1), 0.50) - 0.0175) < 1e-9
    assert leg_fee("kalshi", kalshi_spec(0), 0.50) == 0            # fee-free series
    assert abs(leg_fee("kalshi", kalshi_spec(0.5), 0.50) - 0.00875) < 1e-9
    assert leg_fee("polymarket", polymarket_spec(0.0), 0.3) == 0   # feesEnabled False
    assert abs(leg_fee("predictit", predictit_spec(), 0.40) - (0.10 * 0.60 + 0.05)) < 1e-9
    # unknown -> conservative flat fallback
    assert leg_fee("kalshi", None, 0.5) == 0.02


def test_compute_arb_uses_leg_fees():
    # BTC <55k board case: YES Polymarket 0.11 + NO Kalshi 0.86 (gross 3c).
    kw = dict(bid_a=0.13, ask_a=0.15, bid_b=0.10, ask_b=0.11,
              no_bid_a=0.85, no_ask_a=0.86, no_bid_b=0.89, no_ask_b=0.90)
    flat = compute_arb(0.14, 0.105, 0.02, 0.02, **kw)
    real = compute_arb(0.14, 0.105, 0.02, 0.02, **kw,
                       leg_fees=("kalshi", kalshi_spec(1), "polymarket", polymarket_spec(0.07)))
    assert flat["arb_type"] == "pre-fee"          # 3c gross < 4c flat fees
    assert real["arb_type"] == "guaranteed" and real["yes_leg"] == "b"
    fees = 0.07 * 0.86 * 0.14 + 0.07 * 0.11 * 0.89 + FEE_SAFETY_MARGIN
    assert abs(real["guaranteed_return_pct"] - 100 * (0.03 - fees) / 0.97) < 0.01


def test_net_gap_uses_leg_fees():
    # The net gap was raw gap minus a flat 2% a leg until 2026-12-30.
    kp = ("kalshi", kalshi_spec(1), "polymarket", polymarket_spec(0.04))
    r = compute_arb(0.50, 0.60, 0.02, 0.02, leg_fees=kp)
    want = 0.10 - 0.07 * 0.25 - 0.04 * 0.24 - FEE_SAFETY_MARGIN
    assert abs(r["net_gap_pp"] - 100 * want) < 0.01
    # PredictIt's fee is not symmetric: the dearer side is bought as NO (10c).
    pi = ("predictit", predictit_spec(), "polymarket", polymarket_spec(0.0))
    r = compute_arb(0.90, 0.60, 0.12, 0.02, leg_fees=pi)
    assert abs(r["net_gap_pp"] - 100 * (0.30 - (0.10 * 0.90 + 0.05) - FEE_SAFETY_MARGIN)) < 0.01
    # A 3c gap at the extremes survives real fees; flat fees hid it.
    r = compute_arb(0.02, 0.05, 0.02, 0.02, leg_fees=kp)
    assert r["profitable_onesided"] and compute_arb(0.02, 0.05, 0.02, 0.02)["net_gap_pp"] < 0


# ── curated series map (2026-09-24) ────────────────────────────────────────

from utils.series_map import load as load_series_map, status as series_status, slug_family


def test_series_map_statuses():
    fams = load_series_map()
    assert series_status(fams, "KXFRPRESBALLOT", "2027-french-presidential-election-who-will-be-on-the-ballot")[0] == "approved"
    assert series_status(fams, "KXMLSBTTS", "mls-atl-nyc-2026-09-26-more-markets")[0] == "approved"
    assert series_status(fams, "KXHURPATHHAWAII", "will-a-hurricane-make-landfall-in-hawaii-before-2027-20260721182828397")[0] == "rejected"
    assert series_status(fams, "KXNOBELPEACE", "nobel-peace-prize-winner-2026-139")[0] == "rejected"
    assert series_status(fams, "KXSOMETHINGNEW", "some-new-event")[0] == "unreviewed"
    # wrong pairing inside an approved series is NOT approved
    assert series_status(fams, "KXMLSBTTS", "which-artists-will-release-new-albums-in-2026")[0] == "unreviewed"


def test_series_approval_lapses():
    fams = load_series_map()
    slug = "unl-tur-fra-2026-09-25-more-markets"
    assert series_status(fams, "KXUEFANLBTTS", slug, today="2026-10-01")[0] == "approved"
    assert series_status(fams, "KXUEFANLBTTS", slug, today="2026-12-15")[0] == "unreviewed"


def test_slug_family():
    assert slug_family("mls-atl-nyc-2026-09-26-more-markets") == "mls-*-<date>"
    assert slug_family("big-brother-season-28-winner-20260708173711844") == "big-brother-season-28-winner"


def test_tiny_baskets_are_not_guaranteed():
    """Real fees let 0.06%-on-capital baskets through; below the 0.25%
    floor they're pre-fee, not guaranteed (TN Senate 0.8c gross, 2026-09-25)."""
    r = compute_arb(0.02, 0.03, 0.02, 0.02,
                    bid_a=0.018, ask_a=0.019, bid_b=0.026, ask_b=0.027,
                    no_bid_a=0.98, no_ask_a=0.982, no_bid_b=0.972, no_ask_b=0.973,
                    leg_fees=("kalshi", kalshi_spec(1), "polymarket", polymarket_spec(0.04)))
    assert r["arb_type"] == "pre-fee"


def test_series_map_ignores_trailing_slug_ids():
    """Anchored patterns must match Polymarket's id-suffixed slugs (approved
    families were landing in the review queue, 2026-09-25)."""
    fams = load_series_map()
    for ser, slug in (("KXCHESSOLYMPIAD", "46th-fide-chess-olympiad-open-tournament-winner-20260716211453703"),
                      ("KXBIGBROTHER", "big-brother-season-28-winner-20260708173711844"),
                      ("KXNCAAFUNDEFEATED", "ncaa-football-team-to-have-an-undefeated-season-202608042024"),
                      ("KXNETFLIXRANKSHOW", "what-will-be-the-top-us-netflix-show-this-week-20260929"),
                      ("KXESTPRES", "next-president-of-estonia-20260727225811942")):
        assert series_status(fams, ser, slug)[0] == "approved", slug


# 2026-09-25: year-end windows get their own bucket, separate from a single
# month. "in December" (December only) must NOT key-match "in 2026" (full
# year): a strike touched in October wins the full-year YES and can lose the
# December-only leg, so both legs lose. Month names match on word boundaries.
from scripts.matcher import _extract_threshold_key


@pytest.mark.parametrize("title", [
    "Will Gold (GC) hit (HIGH) $5,000 by end of December?",
    "Will Bitcoin reach $200,000 by December 31, 2026?",
    "Will Bitcoin reach $200,000 before 2027?",
    "Will Bitcoin reach $200,000 this year?",
])
def test_threshold_year_end_bucket(title):
    key = _extract_threshold_key(title, "polymarket")
    assert key is not None and key[3].startswith("year") and key[4] is None


def test_threshold_kalshi_year_bucket():
    key = _extract_threshold_key("How high will Bitcoin get in 2026? - Above $200,000", "kalshi")
    assert key is not None and key[3] == "year2026"


def test_threshold_december_only_is_not_year():
    k_month = _extract_threshold_key("Will Bitcoin reach $200,000 in December?", "polymarket")
    k_year = _extract_threshold_key("How high will Bitcoin get in 2026? - Above $200,000", "kalshi")
    assert k_month[3] == "dec" and k_year[3] == "year2026"
    assert k_month[:4] != k_year[:4]


def test_threshold_month_word_boundary():
    # "market" is not March; no month and no year phrase -> no key.
    assert _extract_threshold_key("Will the Bitcoin market reach $200,000?", "polymarket") is None


# 2026-09-25: race ids from titles. FL/OH hold only SPECIAL Senate races in
# 2026 (Kalshi: SENATEFLS/SENATEOHS -> -S), other cycles and Mexico's Baja
# California must get no 2026 id, and KXHOUSE{ST}{D} series need a branch.
from scripts.matcher import infer_race_id
from scripts.elections import _race_id_from_title
from scrapers.kalshi import infer_race_id_from_ticker


@pytest.mark.parametrize("title, rid", [
    ("Will the Democrats win the Florida Senate race in 2026?", "2026-SEN-FL-S"),
    ("Which party will win the 2026 US Senate special election in Ohio?", "2026-SEN-OH-S"),
    ("Will the Democrats win the Maine Senate race in 2026?", "2026-SEN-ME"),
    ("Florida Senate winner? (2028) — Democratic party", None),
    ("Kentucky governor winner? (2027) — Republican", None),
    ("Will Juan Carlos Hank win the 2027 Baja California Governor Election?", None),
])
def test_title_race_ids(title, rid):
    assert infer_race_id(title) == rid
    assert _race_id_from_title(title) == rid


def test_kalshi_kxhouse_series_race_id():
    assert infer_race_id_from_ticker("KXHOUSETX32", "KXHOUSETX32-26") == "2026-H-TX-32"
    assert infer_race_id_from_ticker("KXHOUSEWA8", "KXHOUSEWA8-26") == "2026-H-WA-08"
    assert infer_race_id_from_ticker("KXHOUSETX32", "KXHOUSETX32-28") is None


# 2026-09-25: other offices and multi-state combos are not party-win legs.
@pytest.mark.parametrize("title", [
    "Will the Democratic Party candidate win the 2026 Vermont Lieutenant Governor election?",
    "Will the Democratic party win the Lt. Gov race in Alabama?",
    "Will the Democratic party win the Attorney General race in Arizona?",
    "Will the Democrats win the Arizona Secretary of State race in 2026?",
    "Will Democrats win the Texas, Michigan, and Maine Senate seats?",
    "Will Democrats win the governorships of Pennsylvania, Michigan, Wisconsin, Georgia, Arizona, AND Nevada?",
])
def test_party_win_rejects_other_offices_and_combos(title):
    assert party_win_side(title) is None


def test_party_win_west_virginia_is_one_state():
    assert party_win_side("Will the Democrats win the West Virginia Senate race in 2026?") == "dem"


# 2026-09-25: first team to score. Opposite teams passed the matcher's
# subject guard on the shared token "FC"; "Neither team to score first"
# (0-0) paired with a named team at 50-74% "returns".
@pytest.mark.parametrize("a, b, bad", [
    ("Charlotte FC vs Chicago Fire: First Team to Score — Charlotte FC", "Chicago Fire FC to score first vs. Charlotte FC?", True),
    ("Charlotte FC vs Chicago Fire: First Team to Score — Chicago Fire", "Chicago Fire FC to score first vs. Charlotte FC?", False),
    ("Los Angeles Galaxy vs Colorado Rapids: First Team to Score — Los Angeles Galaxy",
     "Los Angeles Galaxy vs. Colorado Rapids SC: Neither team to score first?", True),
    ("Los Angeles Galaxy vs Colorado Rapids: First Team to Score — No Goal",
     "Los Angeles Galaxy vs. Colorado Rapids SC: Neither team to score first?", False),
    ("New York City FC vs New York Red Bulls: First Team to Score — New York City FC",
     "New York Red Bulls to score first vs. New York City FC?", True),
    ("Manchester City vs Manchester United: First Team to Score — Manchester United",
     "Manchester United to score first vs. Manchester City?", False),
    ("Tigres UANL vs Club Puebla: First Team to Score — Tigres UANL", "Tigres de la UANL to score first vs. Club Puebla?", False),
])
def test_first_team_to_score(a, b, bad):
    assert (incompatibility(a, b) is not None) == bad


# 2026-09-25: a leg whose rules state no end date (Kalshi "LA-05 Republican
# nominee?") uses its hard close date when the caller passes one.
def test_window_uses_close_date_fallback():
    from datetime import date
    from utils.rules_window import yes_window_contains_no
    pm = ('This market will resolve according to the candidate who wins the nomination... '
          'If no nominee is announced by November 3, 2026, 11:59PM ET, this market will resolve to "Other".')
    k = "If Misti Cordell wins the nomination for the Republican Party to contest the 2026 LA-05 House seat, then the market resolves to Yes."
    # Without a fallback the Kalshi end is unknown and nothing flags.
    assert yes_window_contains_no(pm, k)[0]
    # YES on the Nov 3, 2026 leg vs NO on a Kalshi leg open until Nov 2027: unsafe.
    assert not yes_window_contains_no(pm, k, no_end_fallback=date(2027, 11, 3))[0]
    # The other direction is safe.
    assert yes_window_contains_no(k, pm, yes_end_fallback=date(2027, 11, 3))[0]


def test_window_start_gap_only_matters_while_ahead():
    from datetime import date
    from utils.rules_window import yes_window_contains_no
    yes = "resolves Yes if any 1 minute candle between September 16, 2026 and September 30, 2026 ..."
    no = "resolves Yes if the price between September 1, 2026 and September 30, 2026 is ever below ..."
    assert yes_window_contains_no(yes, no, today=date(2026, 9, 25))[0]       # gap is past
    assert not yes_window_contains_no(yes, no, today=date(2026, 9, 10))[0]   # gap still ahead


# 2026-09-25: one-word subjects (countries) must match too.
@pytest.mark.parametrize("a, b, bad", [
    ("Who will host the 2028 Copa America? — USA", "Will Peru host the 2028 Copa America?", True),
    ("Who will host the 2028 Copa America? — USA", "Will the United States host the 2028 Copa America?", False),
    ("Who will host the 2028 Copa America? — Peru", "Will Peru host the 2028 Copa America?", False),
    ("Which party will win the 2026 election for governor of Georgia? — Democratic",
     "Will the Democrats win the Georgia governor race in 2026?", False),
])
def test_single_word_subject(a, b, bad):
    assert (incompatibility(a, b) is not None) == bad


# 2026-12-28: "Michigan" paired with "Michigan State" showed 1.99% guaranteed
# (the subject check found "Michigan" inside "Michigan State").
@pytest.mark.parametrize("a, b, bad", [
    ("Men's 2027 College Basketball Champion — Michigan",
     "Will Michigan State win the 2027 NCAA Men's Basketball National Championship?", True),
    ("Men's 2027 College Basketball Champion — Michigan St.",
     "Will Michigan win the 2027 NCAA Men's Basketball National Championship?", True),
    ("Men's 2027 College Basketball Champion — Michigan St.",
     "Will Michigan State win the 2027 NCAA Men's Basketball National Championship?", False),
    ("Men's 2027 College Basketball Champion — Michigan",
     "Will Michigan win the 2027 NCAA Men's Basketball National Championship?", False),
    ("College Football Champion — Ohio State",
     "Will Ohio State win the 2026-27 College Football Playoff National Championship?", False),
    ("College Football Champion — Penn State",
     "Will Penn win the 2026-27 College Football Playoff National Championship?", True),
    ("Men's 2027 College Basketball Champion — St. John's",
     "Will St. John's win the 2027 NCAA Men's Basketball National Championship?", False),
])
def test_state_school(a, b, bad):
    assert (incompatibility(a, b) is not None) == bad


# 2026-09-26: an approval covers only the market kinds it was reviewed for,
# and approvals about to lapse are surfaced.
def test_series_map_market_kinds():
    import re
    from utils.series_map import market_kind, status
    assert market_kind("mls-lag-col-2026-09-26-first-to-score-home") == "first-to-score-home"
    assert market_kind("unl-pol-bih-2026-09-25-exact-score-3-2") == "exact-score-N-N"
    assert market_kind("will-bad-bunny-rank-in-googles-top-5") is None
    fam = [{"kalshi_series": "KXMLSFTTS", "polymarket_event_slug_regex": r"^mls-.+-\d{4}-\d{2}-\d{2}",
            "_rx": re.compile(r"^mls-.+-\d{4}-\d{2}-\d{2}"), "status": "approved",
            "polymarket_market_kinds": ["first-to-score-home", "first-to-score-away"]}]
    ev = "mls-lag-col-2026-09-26-more-markets"
    assert status(fam, "KXMLSFTTS", ev, pm_market_slug="mls-lag-col-2026-09-26-first-to-score-home")[0] == "approved"
    assert status(fam, "KXMLSFTTS", ev, pm_market_slug="mls-lag-col-2026-09-26-first-to-score-neither")[0] == "unreviewed"
    assert status(fam, "KXMLSFTTS", ev)[0] == "approved"       # no market slug known: event-level approval


def test_lapsing_approvals_listed():
    from datetime import date
    from scripts.arb_scanner import _lapsing_approvals
    assert any(f["kalshi_series"] == "KXUEFANLBTTS" for f in _lapsing_approvals(date(2026, 11, 20)))
    assert not any(f["kalshi_series"] == "KXMLSFTTS" for f in _lapsing_approvals(date(2026, 9, 26)))


# 2026-10-10: Polymarket's new timestamp slug suffix; team names made only
# of stop words; soccer rules-text template.
def test_slug_timestamp_suffix_stripped():
    from utils.series_map import strip_slug_id
    assert strip_slug_id("what-will-be-the-2-us-netflix-movie-this-week-20261006t230000000z") == \
        "what-will-be-the-2-us-netflix-movie-this-week"
    assert strip_slug_id("big-brother-season-28-winner-20260708173711844") == "big-brother-season-28-winner"
    assert strip_slug_id("mls-lag-col-2026-09-26-more-markets") == "mls-lag-col-2026-09-26-more-markets"


def test_stopword_only_team_name_still_checked():
    a = "Lens vs Sporting CP: BTTS — Both Teams To Score"
    assert incompatibility(a, "Defensor Sporting vs. CA Cerro: Both Teams to Score") is not None
    assert incompatibility(a, "RC Lens vs. Sporting CP: Both Teams to Score") is None


def test_soccer_rules_template():
    from utils.rules_template import soccer_period, SOCCER_SERIES
    k_full = "If A and B both score a goal ... after 90 minutes plus stoppage time (does not include extra time or penalties), then ..."
    p_full = "... each score at least one goal during the game ... This market refers only to the outcome within the first 90 minutes of regular play plus stoppage time."
    k_1h = "If A and B both score a goal in the 1st Half ... Only goals scored during the 1st Half count."
    p_1h = "... during the first half (first 45 minutes of regular play plus first-half stoppage time)."
    assert soccer_period(k_full, p_full) == "full"
    assert soccer_period(k_1h, p_1h) == "1h"
    assert soccer_period(k_full, p_1h) is None          # periods disagree
    assert soccer_period(k_full, "resolves on the full game including extra time") is None
    # Polymarket's December 2026 wording (both the full match and the first half).
    p_full_new = ("This market will resolve to \"No\" if either team fails to score (i.e., if one or both teams finish "
                  "with zero goals). This market refers only to the outcome within 90 minutes plus stoppage time. "
                  "Extra time and penalty shootouts are excluded if played. Accelerated resolution: This market may "
                  "resolve to \"Yes\" before the match has concluded once both ... have scored at least one goal and "
                  "each of those goals has stood past the next kick-off (the restart after the goal, or the start of "
                  "the second half if the goal is the last action of the first half).")
    p_1h_new = ("... each score at least one goal during the first half of regulation. This market will resolve to "
                "\"No\" if either team fails to score in the first half (i.e., if one or both teams finish the first "
                "half with zero goals). This market refers only to the outcome within the first half of regulation. "
                "Second-half goals, extra time, and penalty shootouts are excluded if played.")
    p_score_new = ("...considering only the result at the end of 90 minutes plus stoppage time. If the actual score is "
                   "not one of the explicitly listed outcomes, this market will resolve to \"Any Other Score\". This "
                   "market refers only to the outcome within 90 minutes plus stoppage time. Extra time and penalty "
                   "shootouts are excluded if played.")
    assert soccer_period(k_full, p_full_new) == "full"
    assert soccer_period(k_full, p_score_new) == "full"
    assert soccer_period(k_1h, p_1h_new) == "1h"
    assert soccer_period(k_1h, p_full_new) is None       # periods disagree
    assert soccer_period(k_full, p_1h_new) is None
    # The period sentence without its exclusion of extra time is not enough.
    assert soccer_period(k_full, "This market refers only to the outcome within 90 minutes plus stoppage time.") is None
    assert SOCCER_SERIES.match("KXEPL1HBTTS") and SOCCER_SERIES.match("KXEPLSCORE")
    assert not SOCCER_SERIES.match("KXEPLFTTS")          # first-to-score stays hand-reviewed


def test_club_word_only_names():
    # "Atletico" alone is the same club as "Club Atletico de Madrid".
    assert incompatibility("Atletico vs Manchester United: BTTS — Both Teams To Score",
                           "Club Atlético de Madrid vs. Manchester United FC: Both Teams to Score") is None
    assert incompatibility("Miami vs Loudoun United FC: BTTS — Both Teams To Score",
                           "Inter Miami CF vs. D.C. United SC: Both Teams to Score") is not None
    assert incompatibility("Manchester United vs Arsenal: BTTS — Both Teams To Score",
                           "Newcastle United vs. Arsenal FC: Both Teams to Score") is not None


# 2026-10-10: one definition per platform URL format.
def test_url_builders():
    from utils.links import kalshi_url, polymarket_url
    from scripts.elections import kalshi_url as elections_kalshi_url
    assert kalshi_url("SENATEAR", "SENATEAR-26") == "https://kalshi.com/markets/senatear/senatear-26"
    assert kalshi_url("KXNOBELPEACE", "KXNOBELPEACE-26") == "https://kalshi.com/markets/kxnobelpeace/kxnobelpeace-26"
    assert elections_kalshi_url("KXNOBELPEACE", "KXNOBELPEACE-27-CPJ", "KXNOBELPEACE-26") == \
        "https://kalshi.com/markets/kxnobelpeace/kxnobelpeace-26"     # API event, not the trimmed ticker
    assert polymarket_url("mls-lag-col-2026-09-26-more-markets", "mls-lag-col-2026-09-26-btts") == \
        "https://polymarket.com/event/mls-lag-col-2026-09-26-more-markets/mls-lag-col-2026-09-26-btts"
    assert polymarket_url("single-market-event", "single-market-event") == "https://polymarket.com/event/single-market-event"


def test_on_lapse_reject():
    import re
    from utils.series_map import status
    fam = [{"kalshi_series": "KXMLSFTTS", "_rx": re.compile(r"^mls-"), "status": "approved",
            "review_by": "2026-10-18", "on_lapse": "reject"}]
    assert status(fam, "KXMLSFTTS", "mls-x-2026-10-17", today="2026-10-17")[0] == "approved"
    assert status(fam, "KXMLSFTTS", "mls-x-2026-10-25", today="2026-10-19")[0] == "rejected"
    fam[0].pop("on_lapse")
    assert status(fam, "KXMLSFTTS", "mls-x-2026-10-25", today="2026-10-19")[0] == "unreviewed"


# 2026-10-12: the model reviewer may only auto-apply after a clean validation,
# and the labeled set it validates against stays intact.
def test_llm_review_gates(tmp_path, monkeypatch):
    import json
    import tools.llm_review as lr
    monkeypatch.setattr(lr, "VALIDATION", tmp_path / "v.json")
    assert lr.auto_allowed()[0] is False                       # no validation on record
    (tmp_path / "v.json").write_text(json.dumps({"model": lr.MODEL, "false_approvals": ["KXLEAVEOPEC"]}))
    assert lr.auto_allowed()[0] is False                       # approved a rejected family
    (tmp_path / "v.json").write_text(json.dumps({"model": lr.MODEL, "false_approvals": []}))
    assert lr.auto_allowed()[0] is True
    data = json.loads(lr.LABELED.read_text(encoding="utf8"))
    assert len(data) >= 90 and sum(o["status"] == "rejected" for o in data) >= 10


# 2026-10-12: template matching against hand-reviewed families. Leave-one-out
# on tests/data/reviewed_families.json must never approve a rejected family.
def test_template_match_leave_one_out():
    import json
    from utils.rules_template import load_template_refs, template_match
    path = "tests/data/reviewed_families.json"
    data = json.loads(open(path, encoding="utf8").read())
    refs = load_template_refs([path])
    approved = rejected = 0
    for o in data:
        fam, _ = template_match(o["kalshi_rules"], o["poly_rules"], o["kalshi_q"], o["poly_q"], refs,
                                exclude_family=o["family"])
        if fam:
            approved += o["status"] == "approved"
            rejected += o["status"] == "rejected"
    assert rejected == 0
    assert approved >= 40


def test_template_blockers():
    from utils.rules_template import template_blockers
    k = "If X records the first goal during the entire game (regulation, stoppage and any extra time periods)..."
    p = "...if X are the first to score within the first 90 minutes of regular play plus stoppage time."
    assert "extra time counted on one side only" in template_blockers(k, p)
    assert template_blockers("Official diplomatic recognition may include ...", "Only formal recognition counts.")
    assert template_blockers("same text", "same text") == []


def test_no_extra_time_competitions():
    from utils.rules_template import template_blockers, kalshi_competition
    p = "...first to score within the first 90 minutes of regular play plus stoppage time."
    league = ("If Arsenal records the first goal during the entire game (regulation, stoppage and any extra time "
              "periods) of the Arsenal vs Leeds professional EPL soccer game originally scheduled for Oct 10, 2026...")
    cup = league.replace("professional EPL soccer game", "professional FA Cup soccer game")
    assert kalshi_competition(league) == "EPL"
    assert template_blockers(league, p) == []                       # EPL games never go to extra time
    assert template_blockers(cup, p) == ["extra time counted on one side only"]


# 2026-10-12: soccer fixture markets — winner / draw / total / spread lines.
_WA = "Wales vs Albania: Regulation Time "
@pytest.mark.parametrize("a, b, bad", [
    (_WA + "BTTS — Reg Time: Both Teams To Score", "Wales vs. Albania: Both Teams to Score", False),
    (_WA + "Moneyline — Reg Time: Wales", "Will Wales win on 2026-10-13?", False),
    (_WA + "Moneyline — Reg Time: Wales", "Will Albania win on 2026-10-13?", True),
    (_WA + "Moneyline — Reg Time: Tie", "Will Wales vs. Albania end in a draw?", False),
    (_WA + "Moneyline — Reg Time: Wales", "Will Wales vs. Albania end in a draw?", True),
    ("Sevilla vs Osasuna — Tie", "Will Sevilla FC vs. CA Osasuna end in a draw?", False),
    ("Sevilla vs Osasuna — Osasuna", "Will Sevilla FC win on 2026-10-12?", True),
    (_WA + "Total Goals — Reg Time: Over 2.5 goals scored", "Wales vs. Albania: O/U 2.5", False),
    (_WA + "Total Goals — Reg Time: Over 2.5 goals scored", "Wales vs. Albania: O/U 3.5", True),
    (_WA + "Total Goals — Reg Time: Over 2.5 goals scored", "Wales vs. Albania: Wales O/U 2.5", True),   # team total
    (_WA + "Spread — Reg Time: Wales wins by more than 1.5 goals", "Spread: Wales (-1.5)", False),
    (_WA + "Spread — Reg Time: Wales wins by more than 1.5 goals", "Spread: Wales (-2.5)", True),
    (_WA + "Spread — Reg Time: Wales wins by more than 1.5 goals", "Spread: Albania (-1.5)", True),
    ("Virtus.pro vs. Geekay Esports — Virtus.pro", "Rainbow Six Siege: Geekay Esports vs Virtus.pro - Game 1 Winner", True),
    ("Game 2: Los Angeles D vs Milwaukee — Los Angeles D",
     "Will there be a run scored in the first inning?: Los Angeles Dodgers vs. Milwaukee Brewers", True),
])
def test_soccer_fixture_outcomes(a, b, bad):
    assert (incompatibility(a, b) is not None) == bad


def test_fixture_matcher_skips_other_sports():
    """KXNHLGAME 'New York I vs Toronto' must not pair with MLS 'New York Red
    Bulls vs Toronto FC' on the same date: GAME/TOTAL/SPREAD count as soccer
    only when the league also has a BTTS series."""
    from scripts.matcher import match_soccer_fixtures
    k = pd.DataFrame([
        {"series_ticker": "KXNHLGAME", "market_id": "KXNHLGAME-26OCT17NYITOR-TOR",
         "question": "New York I vs Toronto — Toronto", "game_date": "2026-10-17"},
        {"series_ticker": "KXMLSGAME", "market_id": "KXMLSGAME-26OCT17NYRBTOR-TOR",
         "question": "New York RB vs Toronto — Toronto", "game_date": "2026-10-17"},
        {"series_ticker": "KXMLSBTTS", "market_id": "KXMLSBTTS-26OCT17NYRBTOR-BTTS",
         "question": "New York RB vs Toronto: BTTS — Both Teams To Score", "game_date": "2026-10-17"},
    ])
    for c in ("implied_prob", "settle_date", "url", "category", "volume"):
        k[c] = ""
    p = pd.DataFrame([
        {"market_id": "t1", "question": "Will Toronto FC win on 2026-10-17?",
         "event_slug": "mls-nyrb-tor-2026-10-17", "market_slug": "mls-nyrb-tor-2026-10-17-tor", "game_date": "2026-10-17"},
        {"market_id": "t2", "question": "New York Red Bulls vs. Toronto FC: O/U 2.5",
         "event_slug": "mls-nyrb-tor-2026-10-17", "market_slug": "mls-nyrb-tor-2026-10-17-total-2pt5", "game_date": "2026-10-17"},
    ])
    for c in ("implied_prob", "settle_date", "url", "volume"):
        p[c] = ""
    out = match_soccer_fixtures({"kalshi": k, "polymarket": p})
    assert list(out["market_id_a"]) == ["KXMLSGAME-26OCT17NYRBTOR-TOR"]


def _league_frames(k_rows, p_rows):
    k = pd.DataFrame(k_rows); p = pd.DataFrame(p_rows)
    for df in (k, p):
        for c in ("implied_prob", "settle_date", "url", "category", "volume"):
            df[c] = ""
    return {"kalshi": k, "polymarket": p}


def test_league_futures_pair_on_season_and_team():
    """Kalshi 'Pro Basketball Champion — Los Angeles L' pairs with the Lakers,
    not the Clippers; 'Ohio St.' with Ohio State; NHL '2026-27' with 2026-27."""
    from scripts.matcher import match_league_futures
    dfs = _league_frames([
        {"market_id": "KXNBA-27-LAL", "question": "2027 Pro Basketball Champion — Los Angeles L", "yes_sub_title": "Los Angeles L"},
        {"market_id": "KXNCAAF-27-OSU", "question": "College Football National Championship Winner — Ohio St.", "yes_sub_title": "Ohio St."},
        {"market_id": "KXNHL-27-MTL", "question": "2026-27 Stanley Cup® Finals Winner — Montréal Canadiens", "yes_sub_title": "Montréal Canadiens"},
        {"market_id": "KXNCAAF-27-MIA", "question": "College Football National Championship Winner — Miami (FL)", "yes_sub_title": "Miami (FL)"},
    ], [
        {"market_id": "p1", "question": "Will Los Angeles Clippers win the 2027 NBA Finals?"},
        {"market_id": "p2", "question": "Will Los Angeles Lakers win the 2027 NBA Finals?"},
        {"market_id": "p3", "question": "Will Ohio State Buckeyes win the 2027 CFP National Championship?"},
        {"market_id": "p4", "question": "Will the Montreal Canadiens be named the 2026-27 NHL Stanley Cup Champion?"},
        {"market_id": "p5", "question": "Will Miami Hurricanes win the 2027 CFP National Championship?"},
    ])
    out = match_league_futures(dfs)
    got = dict(zip(out["market_id_a"], out["market_id_b"]))
    assert got == {"KXNBA-27-LAL": "p2", "KXNCAAF-27-OSU": "p3", "KXNHL-27-MTL": "p4", "KXNCAAF-27-MIA": "p5"}
    assert set(out["match_type"]) == {"tournament-league"}


@pytest.mark.parametrize("k_row, p_q", [
    # Different season: 2026 World Series vs a 2027 one.
    ({"market_id": "KXMLB-26-LAD", "question": "Pro Baseball Champion — Los Angeles D", "yes_sub_title": "Los Angeles D"},
     "Will the Los Angeles Dodgers win the 2027 World Series?"),
    # Ticker abbreviation and Kalshi's own label disagree (reassigned code).
    ({"market_id": "KXNBA-27-LAL", "question": "2027 Pro Basketball Champion — Los Angeles C", "yes_sub_title": "Los Angeles C"},
     "Will Los Angeles Lakers win the 2027 NBA Finals?"),
    # Title year contradicts the ticker season.
    ({"market_id": "KXNBA-27-BOS", "question": "2028 Pro Basketball Champion — Boston", "yes_sub_title": "Boston"},
     "Will Boston Celtics win the 2027 NBA Finals?"),
    # Conference title is not the championship.
    ({"market_id": "KXNBA-27-BOS", "question": "2027 Pro Basketball Eastern Conference Champion — Boston", "yes_sub_title": "Boston"},
     "Will Boston Celtics win the 2027 NBA Finals?"),
    # Texas is not Texas Tech / Texas A&M.
    ({"market_id": "KXNCAAF-27-TEX", "question": "College Football National Championship Winner — Texas", "yes_sub_title": "Texas"},
     "Will Texas Tech Red Raiders win the 2027 CFP National Championship?"),
])
def test_league_futures_reject(k_row, p_q):
    from scripts.matcher import match_league_futures
    out = match_league_futures(_league_frames([k_row], [{"market_id": "p1", "question": p_q}]))
    assert out.empty


def test_postponement_deadline_is_window_end():
    """Polymarket futures resolve 'Other' if the final is postponed past a date;
    Kalshi (closes 2029) has no cutoff. Only YES-on-Kalshi is a hedge."""
    from datetime import date
    poly = ('If this event is cancelled, postponed after June 30, 2027, 11:59 PM ET, or a champion '
            'has not been declared within this timeframe, this market will resolve to "Other".')
    kal = "If Boston wins the 2027 Pro Basketball Finals, then the market resolves to Yes."
    assert window(poly)[1] == date(2027, 6, 30)
    assert not yes_window_contains_no(poly, kal, no_end_fallback=date(2029, 7, 30))[0]
    assert yes_window_contains_no(kal, poly, yes_end_fallback=date(2029, 7, 30))[0]


def _game_frames(k_rows, p_rows):
    k = pd.DataFrame(k_rows); p = pd.DataFrame(p_rows)
    for c in ("implied_prob", "settle_date", "url", "category", "volume"):
        k[c] = ""; p[c] = ""
    k["series_ticker"] = k["market_id"].str.split("-").str[0]
    k["event_ticker"] = k["market_id"].str.rsplit("-", n=1).str[0]
    if "market_slug" not in p.columns:
        p["market_slug"] = p["event_slug"]
    p["outcomes_binary"] = False
    return {"kalshi": k, "polymarket": p}


def test_games_pair_first_listed_side():
    """Polymarket 'Thunder vs. Spurs' (first token = Thunder) pairs with
    Kalshi's Oklahoma City market, not San Antonio's; tennis by full name."""
    from scripts.matcher import match_games
    dfs = _game_frames([
        {"market_id": "KXNBAGAME-26OCT20OKCSAS-OKC", "question": "Oklahoma City vs San Antonio — Oklahoma City",
         "yes_sub_title": "Oklahoma City", "game_date": "2026-10-20"},
        {"market_id": "KXNBAGAME-26OCT20OKCSAS-SAS", "question": "Oklahoma City vs San Antonio — San Antonio",
         "yes_sub_title": "San Antonio", "game_date": "2026-10-20"},
        {"market_id": "KXWTAMATCH-26OCT13POHWAN-WAN", "question": "Pohankova vs Wang — Xiyu Wang",
         "yes_sub_title": "Xiyu Wang", "game_date": "2026-10-13"},
        {"market_id": "KXWTAMATCH-26OCT13POHWAN-POH", "question": "Pohankova vs Wang — Mia Pohankova",
         "yes_sub_title": "Mia Pohankova", "game_date": "2026-10-13"},
    ], [
        {"market_id": "p1", "question": "Spurs vs. Thunder", "event_slug": "nba-sas-okc-2026-10-20",
         "game_date": "2026-10-20", "yes_outcome": "Spurs"},
        {"market_id": "p2", "question": "Wuhan Tennis Open: Mia Pohankova vs Xiyu Wang",
         "event_slug": "wta-pohanko-wang-2026-10-12", "game_date": "2026-10-12"},
    ])
    out = match_games(dfs)
    assert dict(zip(out["market_id_b"], out["market_id_a"])) == {
        "p1": "KXNBAGAME-26OCT20OKCSAS-SAS", "p2": "KXWTAMATCH-26OCT13POHWAN-POH"}
    assert set(out["match_type"]) == {"game"}


@pytest.mark.parametrize("p_row", [
    # Next game of the series (one day later): US leagues need the exact date.
    {"question": "Tampa Bay Rays vs. Cleveland Guardians", "event_slug": "mlb-tb-cle-2026-10-17", "game_date": "2026-10-17"},
    # Same date, different opponent.
    {"question": "Tampa Bay Rays vs. Boston Red Sox", "event_slug": "mlb-tb-bos-2026-10-16", "game_date": "2026-10-16"},
    # Token order disagrees with the title: never guess which token is which.
    {"question": "Tampa Bay Rays vs. Cleveland Guardians", "event_slug": "mlb-tb-cle-2026-10-16",
     "game_date": "2026-10-16", "yes_outcome": "Cleveland Guardians"},
    # A spread inside the game event is not the moneyline.
    {"question": "Spread: Tampa Bay Rays (-1.5)", "event_slug": "mlb-tb-cle-2026-10-16",
     "market_slug": "mlb-tb-cle-2026-10-16-spread-home-1pt5", "game_date": "2026-10-16"},
])
def test_games_reject(p_row):
    from scripts.matcher import match_games
    dfs = _game_frames([
        {"market_id": "KXMLBGAME-26OCT161800TBCLE-TB", "question": "Game 4: Tampa Bay vs Cleveland — Tampa Bay",
         "yes_sub_title": "Tampa Bay", "game_date": "2026-10-16"},
        {"market_id": "KXMLBGAME-26OCT161800TBCLE-CLE", "question": "Game 4: Tampa Bay vs Cleveland — Cleveland",
         "yes_sub_title": "Cleveland", "game_date": "2026-10-16"},
    ], [dict(p_row, market_id="p1")])
    assert match_games(dfs).empty


def test_games_two_candidates_skipped():
    """Two Polymarket games fit (doubleheader / duplicate event): skip."""
    from scripts.matcher import match_games
    k = [{"market_id": "KXNHLGAME-26OCT18CARCGY-CAR", "question": "Carolina vs Calgary — Carolina",
          "yes_sub_title": "Carolina", "game_date": "2026-10-18"},
         {"market_id": "KXNHLGAME-26OCT18CARCGY-CGY", "question": "Carolina vs Calgary — Calgary",
          "yes_sub_title": "Calgary", "game_date": "2026-10-18"}]
    p = [{"market_id": f"p{i}", "question": "Hurricanes vs. Flames", "event_slug": f"nhl-car-cgy-2026-10-18{s}",
          "game_date": "2026-10-18"} for i, s in ((1, ""), (2, "-game-2"))]
    for r in p:
        r["market_slug"] = r["event_slug"]
    assert match_games(_game_frames(k, p)).empty


def test_games_college_names_exact():
    """'Fresno St.' = 'Fresno State'; 'Miami (FL)' is not paired with a bare
    'Miami' (could be Miami (OH))."""
    from scripts.matcher import match_games
    k = [
        {"market_id": "KXNCAAFGAME-26OCT17FRESDSU-FRES", "question": "Fresno St. vs San Diego St. — Fresno St.",
         "yes_sub_title": "Fresno St.", "game_date": "2026-10-17"},
        {"market_id": "KXNCAAFGAME-26OCT17FRESDSU-SDSU", "question": "Fresno St. vs San Diego St. — San Diego St.",
         "yes_sub_title": "San Diego St.", "game_date": "2026-10-17"},
        {"market_id": "KXNCAAFGAME-26OCT17MIAFSU-MIA", "question": "Miami (FL) vs Florida St. — Miami (FL)",
         "yes_sub_title": "Miami (FL)", "game_date": "2026-10-17"},
        {"market_id": "KXNCAAFGAME-26OCT17MIAFSU-FSU", "question": "Miami (FL) vs Florida St. — Florida St.",
         "yes_sub_title": "Florida St.", "game_date": "2026-10-17"},
    ]
    p = [
        {"market_id": "p1", "question": "Fresno State vs. San Diego State", "event_slug": "cfb-fresno-sdsu-2026-10-17",
         "game_date": "2026-10-17"},
        {"market_id": "p2", "question": "Miami vs. Florida State", "event_slug": "cfb-mia-fsu-2026-10-17",
         "game_date": "2026-10-17"},
    ]
    out = match_games(_game_frames(k, p))
    assert dict(zip(out["market_id_b"], out["market_id_a"])) == {"p1": "KXNCAAFGAME-26OCT17FRESDSU-FRES"}


def test_game_lines_pair_team_and_line():
    """Kalshi 'Green Bay wins by over 16.5' = Polymarket 'Spread: Packers
    (-16.5)'; 'Over 31.5 points' = 'O/U 31.5'. A different line, the other
    team's spread, a first-half spread and an Under-first token don't pair."""
    from scripts.matcher import match_games
    ev = "KXNFLGAME-26OCT18DALGB"
    k = [
        {"market_id": ev + "-GB", "question": "Dallas vs Green Bay — Green Bay", "yes_sub_title": "Green Bay", "game_date": "2026-10-18"},
        {"market_id": ev + "-DAL", "question": "Dallas vs Green Bay — Dallas", "yes_sub_title": "Dallas", "game_date": "2026-10-18"},
        {"market_id": "KXNFLSPREAD-26OCT18DALGB-GB17", "question": "Dallas vs Green Bay: Spread — Green Bay wins by over 16.5 points",
         "yes_sub_title": "Green Bay wins by over 16.5 points", "game_date": "2026-10-18"},
        {"market_id": "KXNFLSPREAD-26OCT18DALGB-DAL4", "question": "Dallas vs Green Bay: Spread — Dallas wins by over 3.5 points",
         "yes_sub_title": "Dallas wins by over 3.5 points", "game_date": "2026-10-18"},
        {"market_id": "KXNFLTOTAL-26OCT18DALGB-32", "question": "Dallas vs Green Bay: Total Points — Over 31.5 points",
         "yes_sub_title": "Over 31.5 points", "game_date": "2026-10-18"},
        {"market_id": "KXNFLTOTAL-26OCT18DALGB-35", "question": "Dallas vs Green Bay: Total Points — Over 34.5 points",
         "yes_sub_title": "Over 34.5 points", "game_date": "2026-10-18"},
    ]
    slug = "nfl-dal-gb-2026-10-18"
    p = [
        {"market_id": "ml", "question": "Cowboys vs. Packers", "market_slug": slug, "yes_outcome": "Cowboys"},
        {"market_id": "sp", "question": "Spread: Packers (-16.5)", "market_slug": slug + "-spread-home-16pt5", "yes_outcome": "Packers"},
        {"market_id": "sp_line", "question": "Spread: Dallas Cowboys (-4.5)", "market_slug": slug + "-spread-away-4pt5"},
        {"market_id": "tot", "question": "Cowboys vs. Packers: O/U 31.5", "market_slug": slug + "-total-31pt5", "yes_outcome": "Over"},
        {"market_id": "tot_under", "question": "Cowboys vs. Packers: O/U 34.5", "market_slug": slug + "-total-34pt5", "yes_outcome": "Under"},
        {"market_id": "sp_1h", "question": "1H Spread: Cowboys (-3.5)", "market_slug": slug + "-1h-spread-away-3pt5"},
    ]
    for r in p:
        r["event_slug"] = slug; r["game_date"] = "2026-10-18"
    out = match_games(_game_frames(k, p))
    assert dict(zip(out["market_id_b"], out["market_id_a"])) == {
        "ml": ev + "-DAL", "sp": "KXNFLSPREAD-26OCT18DALGB-GB17", "tot": "KXNFLTOTAL-26OCT18DALGB-32"}


def _subject_frames(k_rows, p_rows):
    k = pd.DataFrame(k_rows); p = pd.DataFrame(p_rows)
    for c in ("implied_prob", "settle_date", "url", "category", "volume"):
        k[c] = ""; p[c] = ""
    k["series_ticker"] = k["event_ticker"].str.split("-").str[0]
    k["yes_sub_title"] = k["question"].str.rsplit(" — ", n=1).str[1]
    k["market_id"] = k["event_ticker"] + "-" + k.index.astype(str)
    p["outcomes_binary"] = True
    p["market_id"] = "p" + p.index.astype(str)
    if "end_date" not in p.columns:
        p["end_date"] = "2026-12-31"
    return {"kalshi": k, "polymarket": p}


def _kal(event, prefix, names):
    return [{"event_ticker": event, "question": f"{prefix} — {n}"} for n in names]


def _pol(slug, template, names, end="2026-12-31"):
    return [{"event_slug": slug, "question": template.format(n), "end_date": end} for n in names]


def test_subject_events_pair_by_shared_names():
    """Kalshi '<event> — <name>' vs Polymarket 'Will <name> win <event>?'
    (wording differs only in neutral words) pairs name by name."""
    from scripts.matcher import match_subject_events
    names = ["Luke Combs", "Chris Stapleton", "Morgan Wallen"]
    dfs = _subject_frames(_kal("KXCMA-EOTY26", "CMA Awards: Entertainer of the Year", names),
                          _pol("cma-entertainer-of-the-year-2026",
                               "Will {} win Entertainer of the Year at the 2026 CMA Awards?", names))
    out = match_subject_events(dfs)
    assert len(out) == 3
    assert all(a.split(" — ")[1] in b for a, b in zip(out["question_a"], out["question_b"]))


@pytest.mark.parametrize("k_event, prefix, slug, template", [
    # Supporting Actor nominees vs Best Actor nominations (one word apart).
    ("KXOSCARNOMSUPACTO-27", "Oscar nominees: Best Supporting Actor", "oscars-2026-best-actor-nominations",
     "Will {} be nominated for Best Actor at the 99th Academy Awards?"),
    # Basketball regular-season title vs the football conference championship.
    ("KXNCAAMBACCREG-27", "ACC Regular Season Champion", "ncaa-football-2026-acc-conference-winner",
     "Will {} Win the 2026 ACC Championship?"),
    # LA-05 is not LA-06: numbers other than years are kept.
    ("KXHOUSERACE-LA05-26", "LA-05 House winner?", "la-06-house-election-winner",
     "Will {} win the LA-06 House seat?"),
    # Kalshi event dated Jan 2029 vs a Polymarket event ending Dec 2026.
    ("KXTRUMPPARDONS-29JAN21", "Who will Trump pardon?", "who-will-trump-pardon-before-2027",
     "Will Trump pardon {} before 2027?"),
])
def test_subject_events_reject(k_event, prefix, slug, template):
    from scripts.matcher import match_subject_events
    names = ["Alpha Person", "Bravo Person", "Charlie Person"]
    dfs = _subject_frames(_kal(k_event, prefix, names), _pol(slug, template, names))
    assert match_subject_events(dfs).empty


def test_subject_events_shared_polymarket_market_pairs_once():
    """Two Kalshi events claiming the same Polymarket markets pair with neither."""
    from scripts.matcher import match_subject_events
    names = ["Alpha Person", "Bravo Person"]
    k = _kal("KXTESTPARDONA-26DEC31", "Who will Trump pardon in 2026?", names) + \
        _kal("KXTESTPARDONB-26DEC31", "Who will Trump pardon in 2026?", names)
    dfs = _subject_frames(k, _pol("who-will-trump-pardon-before-2027", "Will Trump pardon {} before 2027?", names))
    assert match_subject_events(dfs).empty


def test_season_totals_pair_line_and_team():
    """Kalshi 'N+ wins' = Polymarket 'more than N-0.5 wins'; NHL 'N+ points'
    on both. A different line or the wrong season doesn't pair."""
    from scripts.matcher import match_season_totals
    k = pd.DataFrame([
        {"market_id": "KXNFLWINS-27BAL-12", "question": "Pro Football: Baltimore Total Wins — 12+ wins"},
        {"market_id": "KXNFLWINS-27BAL-11", "question": "Pro Football: Baltimore Total Wins — 11+ wins"},
        {"market_id": "KXNCAAFWINS-26ASU-5", "question": "College Football: Arizona St. Regular Season Wins — 5+ wins"},
        {"market_id": "KXNHLSEASONPTS-27ANA-80", "question": "NHL: ANA Ducks Total Points — 80+ points"},
        {"market_id": "KXNHLSEASONPTS-27ANA-90", "question": "NHL: ANA Ducks Total Points — 90+ points"},
    ])
    p = pd.DataFrame([
        {"market_id": "p1", "question": "Will the Baltimore Ravens have more than 11.5 wins during the 2026 NFL season?", "event_slug": "x"},
        {"market_id": "p2", "question": "Will Arizona State have more than 4.5 wins during the 2026 CFB season?", "event_slug": "x"},
        {"market_id": "p3", "question": "Will the Anaheim Ducks record 80+ points?", "event_slug": "nhl-teams-80-plus-points-2026-27"},
        {"market_id": "p4", "question": "Will the Anaheim Ducks record 90+ points?", "event_slug": "nhl-teams-90-plus-points-2025-26"},
        {"market_id": "p5", "question": "Will Arizona have more than 4.5 wins during the 2026 CFB season?", "event_slug": "x"},
    ])
    for df in (k, p):
        for c in ("implied_prob", "settle_date", "url", "category", "volume"):
            df[c] = ""
    p["outcomes_binary"] = True
    out = match_season_totals({"kalshi": k, "polymarket": p})
    assert dict(zip(out["market_id_a"], out["market_id_b"])) == {
        "KXNFLWINS-27BAL-12": "p1", "KXNCAAFWINS-26ASU-5": "p2", "KXNHLSEASONPTS-27ANA-80": "p3"}
    assert set(out["match_type"]) == {"tournament-season"}


def test_exact_score_event_borrows_fixture_teams():
    """Polymarket exact scores sit in their own event ('...-exact-score') whose
    questions have no 'A vs. B'; the teams come from the base fixture event.
    'New England wins 1-0' pairs with 'Cincinnati 0 - 1 New England'."""
    from scripts.matcher import match_soccer_fixtures
    k = pd.DataFrame([
        {"series_ticker": "KXMLSBTTS", "market_id": "KXMLSBTTS-26OCT14CINNE-BTTS",
         "question": "Cincinnati vs New England: BTTS — Both Teams To Score", "game_date": "2026-10-14"},
        {"series_ticker": "KXMLSSCORE", "market_id": "KXMLSSCORE-26OCT14CINNE-CIN0NE1",
         "question": "FC Cincinnati vs New England Revolution: Correct Score — New England Revolution wins 1-0", "game_date": "2026-10-14"},
    ])
    base = "mls-fcc-ner-2026-10-14"
    p = pd.DataFrame([
        {"market_id": "btts", "question": "FC Cincinnati vs. New England Revolution: Both Teams to Score",
         "event_slug": base, "market_slug": base + "-btts", "game_date": "2026-10-14"},
        {"market_id": "s10", "question": "Exact Score: FC Cincinnati 1 - 0 New England Revolution?",
         "event_slug": base + "-exact-score", "market_slug": base + "-exact-score-1-0", "game_date": "2026-10-14"},
        {"market_id": "s01", "question": "Exact Score: FC Cincinnati 0 - 1 New England Revolution?",
         "event_slug": base + "-exact-score", "market_slug": base + "-exact-score-0-1", "game_date": "2026-10-14"},
    ])
    for df in (k, p):
        for c in ("implied_prob", "settle_date", "url", "category", "volume"):
            df[c] = ""
    out = match_soccer_fixtures({"kalshi": k, "polymarket": p})
    assert dict(zip(out["market_id_a"], out["market_id_b"]))["KXMLSSCORE-26OCT14CINNE-CIN0NE1"] == "s01"


def test_game_lines_periods_and_team_totals():
    """1st-half lines pair only with Polymarket 1H lines, 2nd half with 2H,
    team totals by team; a full-game total never pairs with a 1H total."""
    from scripts.matcher import match_games
    ev = "KXNFLGAME-26OCT18DALGB"
    k = [
        {"market_id": ev + "-GB", "question": "Dallas vs Green Bay — Green Bay", "yes_sub_title": "Green Bay", "game_date": "2026-10-18"},
        {"market_id": ev + "-DAL", "question": "Dallas vs Green Bay — Dallas", "yes_sub_title": "Dallas", "game_date": "2026-10-18"},
        {"market_id": "KXNFL1HSPREAD-26OCT18DALGB-GB4", "question": "Dallas vs Green Bay: 1st Half Spread — Green Bay wins by over 3.5 points",
         "yes_sub_title": "Green Bay wins by over 3.5 points", "game_date": "2026-10-18"},
        {"market_id": "KXNFL2HTOTAL-26OCT18DALGB-21", "question": "Dallas vs Green Bay: 2nd Half Total — Over 20.5 points",
         "yes_sub_title": "Over 20.5 points", "game_date": "2026-10-18"},
        {"market_id": "KXNFLTEAMTOTAL-26OCT18DALGB-GB24", "question": "Dallas vs Green Bay: Team Total — Green Bay over 23.5 points",
         "yes_sub_title": "Green Bay over 23.5 points", "game_date": "2026-10-18"},
        {"market_id": "KXNFL1HTOTAL-26OCT18DALGB-45", "question": "Dallas vs Green Bay: 1st Half Total — Over 44.5 points",
         "yes_sub_title": "Over 44.5 points", "game_date": "2026-10-18"},
    ]
    slug = "nfl-dal-gb-2026-10-18"
    p = [
        {"market_id": "ml", "question": "Cowboys vs. Packers", "market_slug": slug, "yes_outcome": "Cowboys"},
        {"market_id": "h1", "question": "1H Spread: Packers (-3.5)", "market_slug": slug + "-1h-spread-home-3pt5", "yes_outcome": "Packers"},
        {"market_id": "h1_full", "question": "Spread: Packers (-3.5)", "market_slug": slug + "-spread-home-3pt5", "yes_outcome": "Packers"},
        {"market_id": "h2t", "question": "Cowboys vs. Packers: 2H O/U 20.5", "market_slug": slug + "-2h-total-20pt5", "yes_outcome": "Over"},
        {"market_id": "tt", "question": "Packers Team Total: O/U 23.5", "market_slug": slug + "-team-total-gb-23pt5", "yes_outcome": "Over"},
        {"market_id": "full45", "question": "Cowboys vs. Packers: O/U 44.5", "market_slug": slug + "-total-44pt5", "yes_outcome": "Over"},
        {"market_id": "q1", "question": "1Q Spread: Packers (-3.5)", "market_slug": slug + "-1q-spread-home-3pt5", "yes_outcome": "Packers"},
    ]
    for r in p:
        r["event_slug"] = slug; r["game_date"] = "2026-10-18"
    out = match_games(_game_frames(k, p))
    got = dict(zip(out["market_id_a"], out["market_id_b"]))
    assert got["KXNFL1HSPREAD-26OCT18DALGB-GB4"] == "h1"
    assert got["KXNFL2HTOTAL-26OCT18DALGB-21"] == "h2t"
    assert got["KXNFLTEAMTOTAL-26OCT18DALGB-GB24"] == "tt"
    assert "KXNFL1HTOTAL-26OCT18DALGB-45" not in got


def test_subject_events_edition_year():
    """Kalshi KXCONMEBOLLIB-26 (2026 Copa Libertadores) must not pair with
    Polymarket's 2027 edition; Kalshi KXHEISMAN-27 (2026-27 season) still pairs
    with Polymarket's '2026 Heisman Trophy'."""
    from scripts.matcher import match_subject_events
    names = ["Flamengo", "Palmeiras", "Fluminense"]
    dfs = _subject_frames(_kal("KXTESTCOPA-26", "Copa Libertadores Champion", names),
                          _pol("copa-libertadores-2027-winner", "Will {} win the 2027 Copa Libertadores?", names))
    assert match_subject_events(dfs).empty
    names = ["Jeremiah Smith", "Arch Manning", "Julian Sayin"]
    dfs = _subject_frames(_kal("KXTESTHEISMAN-27", "Heisman Trophy Winner", names),
                          _pol("ncaa-football-2026-heisman-award-winner", "Will {} win the 2026 Heisman Trophy?", names))
    assert len(match_subject_events(dfs)) == 3


def test_subject_events_us_scope():
    """'US' as a scope matters (Kalshi Spotify U.S. charts vs Polymarket's
    global chart); as an institution label it doesn't ('US Senate')."""
    from scripts.matcher import match_subject_events
    names = ["Iceman", "Debut Album", "Third Record"]
    dfs = _subject_frames(_kal("KXTESTALBUMUSA-26", "Top Album on Spotify U.S in 2026?", names),
                          _pol("top-spotify-album-2026", "Will {} be the top album for 2026?", names))
    assert match_subject_events(dfs).empty
    names = ["Alpha Person", "Bravo Person", "Charlie Person"]
    dfs = _subject_frames(_kal("KXTESTSENMIN-27", "Who will be Senate Minority Leader?", names),
                          _pol("next-us-senate-minority-leader", "Will {} be the next US Senate Minority Leader?", names))
    assert len(match_subject_events(dfs)) == 3


def test_playoff_qualifiers_gate():
    """'Playoff Qualifiers — X' = 'make the Playoffs'; a play-in qualifier
    is not."""
    assert incompatibility("Pro Football Playoff Qualifiers — Arizona",
                           "Will the Arizona Cardinals make the 2027 NFL Playoffs?") is None
    assert incompatibility("Eastern Conference Play-In Tournament Qualifiers — Boston",
                           "Will the Boston Celtics make the 2027 NBA Playoffs?") is not None


def test_stat_leader_category_gate():
    """KXNBASTATLEADER lists every per-game leader under one series: a
    rebounds leader is not the points-per-game leader (2026-10-15)."""
    p = "Will Anthony Edwards lead the NBA in points per game in 2026-27?"
    assert incompatibility("Pro Basketball Points Per Game (PPG) Leader — Anthony Edwards", p) is None
    assert incompatibility("Pro Basketball Rebounds Per Game (RPG) Leader — Anthony Edwards", p) is not None
    assert incompatibility("Pro Basketball Assists Per Game (APG) Leader — Anthony Edwards", p) is not None
    assert incompatibility("Champions League Golden Boot — Harry Kane",
                           "Will Harry Kane be the top goalscorer in the 2026-27 Champions League?") is None


def test_gap_ignores_display_price_outside_the_book():
    """Kalshi's last trade can be days old: Liverpool -1.5 showed last 2c
    against a 41-43c book, a fake 40pp gap vs Polymarket's 42c (2026-10-15).
    A display price inside the book is still used as is."""
    from scripts.arb_scanner import compute_arb
    stale = compute_arb(0.02, 0.42, 0.02, 0.02, bid_a=0.41, ask_a=0.43, bid_b=0.41, ask_b=0.43)
    assert stale["raw_gap_pp"] == 0.0
    inside = compute_arb(0.425, 0.42, 0.02, 0.02, bid_a=0.41, ask_a=0.43, bid_b=0.41, ask_b=0.43)
    assert inside["raw_gap_pp"] == 0.5
    no_book = compute_arb(0.02, 0.42, 0.02, 0.02)
    assert no_book["raw_gap_pp"] == 40.0


def test_comparable_sales_strike_and_company():
    """Polymarket 'Target Q3 comparable sales above 5%?' paired with other
    companies and other strikes, including negative ones (2026-10-19)."""
    p = "Will Target Q3 comparable sales growth be above 5%?"
    assert incompatibility("Target comparable sales growth in Q3 — Above 5%", p) is None
    # A different strike on the same company nests (2026-12-28): it used to
    # be rejected outright; now it pairs, but only YES on the lower strike
    # is a hedge, and compute_arb tries only that direction.
    from utils.proposition import bucket_yes_side
    k45, k55 = "Target comparable sales growth in Q3 — Above 4.5%", "Target comparable sales growth in Q3 — Above 5.5%"
    assert incompatibility(k45, p) is None and bucket_yes_side(k45, p) == "a"
    assert incompatibility(k55, p) is None and bucket_yes_side(k55, p) == "b"
    assert incompatibility("Lowe's comparable sales growth in Q3 — Above -2%", p) is not None
    assert incompatibility("Ulta comparable sales in Q3 — Above 5%", p) is not None
    assert incompatibility("Victoria's Secret comparable sales growth in Q3 — Above 5%", p) is not None
    # Same strike written differently still pairs; direction matters.
    assert incompatibility("Bitcoin above $150,000 on Dec 31?", "Will Bitcoin be above $150k on December 31?") is None
    assert incompatibility("Tesla deliveries above 400k in Q4?", "Will Tesla deliveries be below 400k in Q4?") is not None
    # A range bracket is not a tail.
    assert incompatibility("Target comparable sales growth in Q3 — Above 3%",
                           "Will Target Q3 comparable sales growth be between 3% and 5%?") is not None


def test_in_game_window():
    """Baskets on a game are held back once it kicks off (Athletic vs
    Valencia showed both sides as locked mid-game); old gameStartTime values
    on season-long futures don't count (2026-10-19)."""
    from datetime import datetime, timezone
    from scripts.arb_scanner import in_game_window
    now = datetime(2026, 10, 19, 20, 0, tzinfo=timezone.utc)
    assert in_game_window("2026-10-19T18:45:00Z", now)
    assert not in_game_window("2026-10-19T21:00:00Z", now)        # not started
    assert not in_game_window("2026-04-17T23:00:00Z", now)        # futures market
    assert not in_game_window("", now)


def test_israeli_club_prefix():
    """'Hapoel Acre' (soccer) paired with 'Hapoel Holon BC' (basketball) on
    the shared prefix (2026-10-19)."""
    a = "Hapoel Kfar Shelem vs Hapoel Acre: Spread — Hapoel Acre wins by more than 2.5 goals"
    assert incompatibility(a, "Spread: Hapoel Holon BC (-2.5)") is not None
    assert incompatibility(a, "Spread: Hapoel Acre FC (-2.5)") is None


def test_mvp_scope():
    """Finals MVP is not the regular-season MVP (KXNBAFINMVP paired with
    'Will LeBron James win the 2026-27 NBA MVP?', 2026-10-20); Kalshi's
    'Championship Series MVP' is the World Series MVP."""
    assert incompatibility("Pro Basketball Finals MVP Winner — LeBron James",
                           "Will LeBron James win the 2026-27 NBA MVP?") is not None
    assert incompatibility("Pro Basketball Finals MVP Winner — LeBron James",
                           "Will LeBron James win the 2027 NBA Finals MVP?") is None
    assert incompatibility("Pro Baseball Championship Series MVP Winner — Blake Snell",
                           "Will Blake Snell win the 2026 World Series MVP?") is None


# 2026-11-12 review of the arbitrage logic.

def test_threshold_year_is_part_of_the_window():
    """From December both platforms list next year's markets beside this
    year's: "in 2026" must not pair with "by December 31, 2027"."""
    k26 = _extract_threshold_key("How high will Bitcoin get in 2026? - Above $200,000", "kalshi")
    p26 = _extract_threshold_key("Will Bitcoin reach $200,000 by December 31, 2026?", "polymarket")
    p27 = _extract_threshold_key("Will Bitcoin reach $200,000 by December 31, 2027?", "polymarket")
    bef = _extract_threshold_key("Will Bitcoin reach $200,000 before 2027?", "polymarket")
    assert k26[3] == p26[3] == bef[3] == "year2026"
    assert p27[3] == "year2027"
    k = pd.DataFrame([{"question": "How high will Bitcoin get in 2027? - Above $200,000", "market_id": "K27",
                       "implied_prob": 0.2, "settle_date": "2028-01-01"}])
    p = pd.DataFrame([{"question": "Will Bitcoin reach $200,000 by December 31, 2026?", "market_id": "P26",
                       "implied_prob": 0.05, "settle_date": "2027-01-01"}])
    assert match_threshold_pairs({"kalshi": k, "polymarket": p}).empty


def test_threshold_yearless_title_takes_the_settle_year():
    """"by end of December" names no year; the settle date supplies it, so it
    still pairs with "in 2026" and not with next year's market."""
    p = pd.DataFrame([{"question": "Will Gold (GC) hit (HIGH) $5,000 by end of December?", "market_id": "P",
                       "implied_prob": 0.1, "settle_date": "2026-12-31"}])
    k26 = pd.DataFrame([{"question": "How high will gold get in 2026? - Above $5,000", "market_id": "K26",
                         "implied_prob": 0.1, "settle_date": "2027-01-01"}])
    k27 = pd.DataFrame([{"question": "How high will gold get in 2027? - Above $5,000", "market_id": "K27",
                         "implied_prob": 0.3, "settle_date": "2028-01-01"}])
    assert len(match_threshold_pairs({"kalshi": k26, "polymarket": p})) == 1
    assert match_threshold_pairs({"kalshi": k27, "polymarket": p}).empty


@pytest.mark.parametrize("title,src,asset", [
    ("How high will Brent crude oil get in 2026? - Above $90", "kalshi", "BRENT"),     # was read as WTI
    ("Will WTI crude oil hit (HIGH) $90 by December 31, 2026?", "polymarket", "OIL"),
    ("Will Ethereum reach $5,000 by December 31, 2026?", "polymarket", "ETH"),
    ("Will natural gas hit (HIGH) $6 by December 31, 2026?", "polymarket", "NATGAS"),
])
def test_threshold_asset_whole_words(title, src, asset):
    assert _extract_threshold_key(title, src)[0] == asset


@pytest.mark.parametrize("title", [
    "Will the Golden Knights reach $5 billion in value by December 31, 2026?",   # 'gold' inside Golden
    "Will Bitcoin Cash reach $600 by December 31, 2026?",                         # a fork, not BTC
    "Will Ethereum Classic reach $30 by December 31, 2026?",
    "Will anyone resolve to reach $100 by December 31, 2026?",                    # 'sol' inside resolve
])
def test_threshold_asset_not_a_substring(title):
    assert _extract_threshold_key(title, "polymarket") is None


def test_single_game_stays_in_play_after_eight_hours():
    """A single-game market is held back from kickoff until it is gone: the
    start time is the scheduled one (a rain-delayed tennis match, a late UFC
    main event). Futures keep the 8-hour window."""
    from datetime import datetime, timezone
    from scripts.arb_scanner import in_game_window
    now = datetime(2026, 11, 15, 8, 0, tzinfo=timezone.utc)
    assert not in_game_window("2026-11-14T22:00:00Z", now)                      # 10 h on, capped
    assert in_game_window("2026-11-14T22:00:00Z", now, cap_hours=None)          # a game: still held
    assert not in_game_window("2026-11-15T09:00:00Z", now, cap_hours=None)      # not started
    assert in_game_window("2026-11-14 22:00:00+00", now, cap_hours=None)        # gamma's format


def test_basket_below_minimum_order():
    from scripts.arb_scanner import below_min_size
    assert below_min_size(0.47) and below_min_size(4.99)
    assert not below_min_size(5) and not below_min_size(1707.59)
    assert not below_min_size(None) and not below_min_size(float("nan"))        # size unknown: no claim


def test_annualized_return():
    from scripts.arb_scanner import annualized_return_pct
    assert annualized_return_pct(0.28, 231) == 0.44        # 0.28% locked to July 2027
    assert annualized_return_pct(1.0, 365) == 1.0
    assert annualized_return_pct(1.0, 0) is None and annualized_return_pct(1.0, None) is None
    assert annualized_return_pct(None, 30) is None


def test_polymarket_fee_exponent_guard():
    """utils/fees.py's rate x p(1-p) is the schedule's formula only at
    exponent 1; anything else must fall back to the flat fee."""
    from scrapers.polymarket import _fee_rate
    assert _fee_rate({"feesEnabled": True, "feeSchedule": {"exponent": 1, "rate": 0.07}}) == 0.07
    assert _fee_rate({"feesEnabled": True, "feeSchedule": {"exponent": 2, "rate": 0.25}}) is None
    assert _fee_rate({"feesEnabled": False}) == 0.0


def test_health_tells_a_failed_fetch_from_a_failed_rules_check(tmp_path, monkeypatch):
    # 2026-12-28: Polymarket reworded its soccer rules in mid-December and every
    # soccer pair failed the template check, while the health issue called it a
    # failed fetch ("info", no notification) for two weeks. A soccer family whose
    # two texts were read and still failed is now something a person must look at.
    import pandas as pd
    from tools import health
    cols = ["kalshi_series", "polymarket_family", "pairs", "baskets", "best_return_pct",
            "example_a", "example_b", "url_a", "url_b"]
    rows = [["KXEPLGAME", "epl-*-<date>", 60, 1, 2.0, "a", "b", "", ""],
            ["KXSERIEATOTAL", "sea-*-<date>", 52, 0, None, "a", "b", "", ""],
            ["KX1SONG", "billboard", 17, 6, 3.0, "a", "b", "", ""]]
    monkeypatch.setattr(health, "PROCESSED", tmp_path)
    monkeypatch.setattr(health, "_board", lambda: {"races": []})

    pd.DataFrame([r + [n] for r, n in zip(rows, [60, 0, 17])], columns=cols + ["rules_read"]) \
        .to_csv(tmp_path / "series_review.csv", index=False)
    act, info = health.collect()
    text = "\n".join(act)
    assert "1 soccer families failed the automatic rules check" in text and "KXEPLGAME" in text
    assert any("1 soccer families waiting" in i and "KXSERIEATOTAL" in i for i in info)
    assert "**1 unreviewed market families**" in text and "KX1SONG" in text

    # A file written before the column existed reads as before: all waiting.
    pd.DataFrame(rows, columns=cols).to_csv(tmp_path / "series_review.csv", index=False)
    act, info = health.collect()
    assert not any("failed the automatic rules check" in a for a in act)
    assert any("2 soccer families waiting" in i for i in info)


def test_window_reads_kalshi_calendar_year():
    # 2026-12-28: the approved pardon family paired Kalshi "in 2027 (ET)" with
    # Polymarket's Nov 12 - Dec 31, 2026 window as a 15% guaranteed basket; a
    # 2027 pardon loses both legs. Kalshi's text states no date, so its window
    # read as unknown and the containment check passed.
    from datetime import date
    from utils.rules_window import window, yes_window_contains_no
    k = ("Will Trump grant clemency to Jensen Huang in 2027? If Jensen Huang has been given a presidential pardon, "
         "commutation, or reprieve by Donald Trump in 2027 (ET), then the market resolves to Yes.")
    p = ("Will Trump pardon Jensen Huang before 2027? This market will resolve to \"Yes\" if the listed individual "
         "receives a presidential pardon, commutation, or reprieve from Donald Trump between November 12, 2026 and "
         "December 31, 2026, 11:59 PM ET.")
    assert window(k) == (date(2027, 1, 1), date(2027, 12, 31))
    assert not yes_window_contains_no(p, k)[0]
    assert not yes_window_contains_no(k, p, today=date(2026, 12, 28))[0]
    # The year of an event is not a window: approved award and primary
    # families against Polymarket's later "Other" deadlines stay unflagged.
    nobel_k = "If Donald Trump wins the Nobel Peace Prize in 2027, then the market resolves to Yes."
    nobel_p = ("Will Donald Trump win the Nobel Peace Prize in 2027? ... If the 2027 Nobel Peace Prize is not announced "
               "by March 31, 2028, 11:59 PM ET, this market will resolve to \"No\".")
    assert window(nobel_k) == (None, None)
    assert yes_window_contains_no(nobel_k, nobel_p)[0]
    assert window("Michigan is expected to hold a Republican presidential primary or caucus in 2028.") == (None, None)
    # An explicit date wins over the year; two different years read as unknown.
    assert window("by Donald Trump in 2027 (ET) and before Jan 1, 2027") == (None, date(2027, 1, 1))
    assert window("in 2026 (ET) or in 2027 (ET)") == (None, None)


def test_rejected_family_is_no_template_reference():
    # 2026-12-28: the Greek PM family was approved on Oct 13 (and recorded as a
    # template reference), then rejected: Kalshi voids every name if a repeat
    # election is called. A reference the series map has since rejected must
    # not approve look-alike families (Finland's PM family was in the queue).
    import json
    from utils.rules_template import load_template_refs
    from utils.series_map import load
    refs_path = "data/template_refs.json"
    greek = "KXGREEKPM | ^next-prime-minister-of-greece"
    assert any(o["family"] == greek for o in json.loads(open(refs_path, encoding="utf8").read()))
    assert greek in {r["family"] for r in load_template_refs([refs_path])}
    rejected = {f"{f['kalshi_series']} | {f['polymarket_event_slug_regex']}" for f in load() if f.get("status") == "rejected"}
    assert greek in rejected
    assert greek not in {r["family"] for r in load_template_refs([refs_path], withdrawn=rejected)}


# ── buckets: which side's range contains the other's (2026-12-28) ──────────

from utils.proposition import bucket, bucket_relation, bucket_yes_side

_SHIP_K = "How many SpaceX Starship launches will reach space in 2027? — {}"
_SHIP_P = "Will {} SpaceX Starship launches successfully reach Space in 2027?"


@pytest.mark.parametrize("title,iv", [
    (_SHIP_K.format("10 to 19"), (10, True, 19, True)),
    (_SHIP_P.format("5-9"), (5, True, 9, True)),
    (_SHIP_P.format("30 or more"), (30, True, float("inf"), False)),
    (_SHIP_P.format("30+"), (30, True, float("inf"), False)),
    (_SHIP_K.format("Above 69"), (69, False, float("inf"), False)),
    (_SHIP_P.format("<5"), (-float("inf"), False, 5, False)),
    ("Will 4 or fewer seats flip?", (-float("inf"), False, 4, True)),
    ("Will the high in NYC be 57° or below?", (-float("inf"), False, 57, True)),
    ("Highest temperature in NYC on Dec 30? — 85° to 86°", (85, True, 86, True)),
    ("Will the high be 84-85°F?", (84, True, 85, True)),
    ("Will inflation be between 3% and 3.5%?", (3, True, 3.5, True)),
    ("Will Tesla deliver 400k-450k vehicles in Q4?", (400000, True, 450000, True)),
    ("Bitcoin above $150,000 on Dec 31?", (150000, False, float("inf"), False)),
    ("Will Bitcoin be above $150k on December 31?", (150000, False, float("inf"), False)),
    ("Lowe's comparable sales growth in Q3 — Above -2%", (-2, False, float("inf"), False)),
    # Not buckets: dates, year spans, formations, scores, odds, model names.
    ("Will it happen January 5 to 10?", None),
    ("2026-27 Premier League winner", None),
    ("Will the 2026-2027 season start on time?", None),
    ("Will X happen on 2026-12-28?", None),
    ("Will they play a 4-3-3?", None),
    ("Poland vs Bosnia and Herzegovina: Correct Score — Poland wins 2-0", None),
    ("Will X win 10 to 1?", None),
    ("Will GPT-5 launch this year?", None),
    ("How high will Bitcoin get in 2026? - Above $200,000", (200000, False, float("inf"), False)),
])
def test_bucket_forms(title, iv):
    assert bucket(title) == iv


@pytest.mark.parametrize("k,p,rel", [
    # The pairs the matcher made (the family showed 16.79%): Kalshi's
    # 10-wide bucket contains Polymarket's 5-wide one, so YES Kalshi only.
    ("0 to 9", "5-9", "a"), ("10 to 19", "10-14", "a"), ("10 to 19", "15-19", "a"),
    ("20 to 29", "20-24", "a"), ("20 to 29", "25-29", "a"),
    # Above 30 the nesting flips: Polymarket's open bucket holds Kalshi's.
    ("30 to 34", "30 or more", "b"), ("Above 69", "30 or more", "b"),
    # A count from 0 up: "<5 launches" is 0-4, inside "0 to 9".
    ("0 to 9", "<5", "a"),
    # Overlapping in part, or not at all: different questions.
    ("10 to 19", "5-9", "differ"), ("0 to 9", "9-14", "differ"), ("10 to 19", "15-24", "differ"),
])
def test_starship_buckets(k, p, rel):
    a, b = _SHIP_K.format(k), _SHIP_P.format(p)
    assert bucket_relation(a, b) == rel
    assert (incompatibility(a, b) is None) is (rel != "differ")
    assert bucket_yes_side(a, b) == (rel if rel in ("a", "b") else None)


def test_count_buckets_compare_whole_numbers():
    # Polymarket counts "only played games resulting in a win": more than
    # 9.5 wins is 10+ wins, so both directions stay open (they did before).
    k = "Pro Football: New England Total Wins — 10+ wins"
    p = "Will the New England Patriots have more than 9.5 wins during the 2026 NFL season?"
    assert bucket_relation(k, p) == "same" and bucket_yes_side(k, p) is None
    # No shared count noun, or a unit: real numbers, endpoints matter.
    k = "Chicago, IL home values in December — Above $327,000"
    p = "Will the median home value in the Chicago Metro be at least $327,000?"
    assert bucket_relation(k, p) == "b"
    assert bucket_relation("Will Bitcoin be above 4.5?", "Will Bitcoin be at least 5?") == "a"
    assert bucket_relation("Will MLB play more than 600 games?", "Will more than 600 games be played?") == "same"
    assert bucket_relation("Will Trump say ICE 3+ times?", "What will Trump say? — ICE") is None


def test_compute_arb_yes_only():
    # Cheap YES on B + cheap NO on A is the better basket, but with nested
    # buckets only YES on A is a hedge: that direction alone is tried.
    q = dict(bid_a=0.80, ask_a=0.81, bid_b=0.10, ask_b=0.12,
             no_bid_a=0.18, no_ask_a=0.19, no_bid_b=0.88, no_ask_b=0.90)
    assert compute_arb(0.8, 0.1, 0.02, 0.02, **q)["yes_leg"] == "b"
    r = compute_arb(0.8, 0.1, 0.02, 0.02, yes_only="a", **q)
    assert r["yes_leg"] is None and r["arb_type"] == "price-gap" and r["bucket_yes_leg"] == "a"
    r = compute_arb(0.8, 0.1, 0.02, 0.02, yes_only="b", **q)
    assert r["yes_leg"] == "b" and r["arb_type"] == "guaranteed"


def test_scanner_bucket_side_skips_flipped_rows():
    from scripts.arb_scanner import _bucket_yes
    row = {"question_a": _SHIP_K.format("10 to 19"), "question_b": _SHIP_P.format("10-14")}
    assert _bucket_yes(row) == "a"
    assert _bucket_yes({**row, "question_b": "[flipped] " + row["question_b"]}) is None
    assert _bucket_yes({"question_a": float("nan"), "question_b": None}) is None


# ── FOMC-meeting deadlines (2026-12-28) ────────────────────────────────────

KALSHI_FEDCUT = ("Will the Federal Reserve cut rates by {d}? If the Federal Open Market Committee announces a reduction in "
                 "the target range for the federal funds rate at least once after market Issuance and on or before {d}, "
                 "then the market resolves to Yes. The announcement date controls, regardless of when the reduction takes effect.")
POLY_FEDCUT = ("Fed rate cut by July 2027 meeting? This market will resolve to \"Yes\" if the upper bound of the target "
               "federal funds rate is decreased at any point between December 16, 2025 and the completion of the Federal "
               "Open Market Committee (FOMC) meeting for July 2027, currently scheduled for July 27 to 28. Otherwise, this "
               "market will resolve to \"No\".\n\nIf no July meeting takes place by August 7, 2027, 11:59 PM ET, and no "
               "qualifying rate cut has been announced, this market will resolve to \"No\".")


def test_fomc_meeting_window():
    from datetime import date
    from utils.rules_window import window_latest_end
    # Closes at the scheduled meeting, can slip to the fallback date.
    assert window(POLY_FEDCUT) == (date(2025, 12, 16), date(2027, 7, 28))
    assert window_latest_end(POLY_FEDCUT) == date(2027, 8, 7)
    jun, jul = KALSHI_FEDCUT.format(d="June 30, 2027"), KALSHI_FEDCUT.format(d="July 31, 2027")
    assert window(jun) == (None, date(2027, 6, 30)) and window_latest_end(jun) == date(2027, 6, 30)
    # Kalshi "Before July 2027" (Jun 30): only YES Polymarket is a hedge.
    assert yes_window_contains_no(POLY_FEDCUT, jun)[0]
    assert not yes_window_contains_no(jun, POLY_FEDCUT)[0]
    # Kalshi "Before Aug 2027" (Jul 31): neither. A Jul 30 emergency cut
    # loses YES Polymarket + NO Kalshi; a meeting moved into August loses
    # YES Kalshi + NO Polymarket.
    assert not yes_window_contains_no(POLY_FEDCUT, jul)[0]
    assert not yes_window_contains_no(jul, POLY_FEDCUT)[0]
    # No schedule and no fallback: anywhere in the named month.
    bare = "decreased between December 16, 2025 and the completion of the FOMC meeting for September 2027."
    assert window(bare)[1] == date(2027, 9, 1) and window_latest_end(bare) == date(2027, 9, 30)


_MARGIN = "What will be the popular vote margin in the 2028 presidential election? — {}"


@pytest.mark.parametrize("a,b,rel", [
    # A Democratic 0-2 point win and a Republican one share only a tie.
    (_MARGIN.format("Dem, 0 to 2%"), _MARGIN.format("GOP, 0 to 2%"), "differ"),
    (_MARGIN.format("Dem, 0 to 2%"), "Will the Republican candidate win the popular vote by 0-2%?", "differ"),
    ("What will be the national vote margin in the 2026 House midterms? — Democrats 12-15%",
     "Will Republicans win the House popular vote by 12-15%?", "differ"),
    (_MARGIN.format("Dem, 0 to 2%"), _MARGIN.format("Dem, 0 to 2%"), "same"),
    (_MARGIN.format("GOP, 2 to 4%"), "Will the Republican candidate win the popular vote by 2-4%?", "same"),
    # Signed the same way, the nesting still reads: GOP 12+ inside GOP 10+.
    (_MARGIN.format("GOP, 12% or more"), "Will the Republican candidate win the popular vote by 10% or more?", "b"),
    # A side against no side, and a margin against a non-margin: not comparable.
    (_MARGIN.format("Dem, 0 to 2%"), "Will the popular vote margin be under 2%?", "differ"),
    ("Will the Democrat win by 0-2%?", "Will the vote be 0-2%?", "differ"),
    # Spreads are margins with no party: compared as before.
    ("Kansas City vs Atlanta: Spread — Kansas City wins by over 5.5 points",
     "Will Kansas City win by more than 5.5 points?", "same"),
])
def test_margin_buckets_have_a_side(a, b, rel):
    assert bucket_relation(a, b) == rel
    assert (incompatibility(a, b) is None) is (rel != "differ")


def test_one_way_note():
    from scripts.arb_scanner import _one_way_note
    arb = {"bucket_yes_leg": "a", "arb_type": "guaranteed", "action": "Buy Yes on Kalshi at 40.0c + Buy No on Polymarket at 55.0c"}
    assert "one way only" in _one_way_note(arb)["action"] and "$2" in arb["action"]
    for arb in ({"bucket_yes_leg": "a", "arb_type": "price-gap", "action": ""},
                {"bucket_yes_leg": None, "arb_type": "guaranteed", "action": "Buy"}):
        assert "one way" not in _one_way_note(dict(arb))["action"]


def test_bucket_rules_skip_proper_names():
    # "United States" is not a count of states: 3.3 is above 3.2 and not
    # above 3.5, so the two stay one-way instead of rounding to "4 or more".
    assert bucket_relation("Will United States inflation be above 3.5?",
                           "Will the United States inflation rate be above 3.2?") == "b"
    from utils.proposition import _COUNT_NOUN, _margin_side
    assert _COUNT_NOUN.findall("will the new york times report it 5+ times?") == ["times"]
    assert _COUNT_NOUN.findall("will x win 5+ games at the olympic games?") == ["games"]
    # "win ... by" is a margin only with a number after "by".
    assert _margin_side("Will the Lakers win 50+ games by April?") is None
    assert _margin_side("Kansas City vs Atlanta: Spread — Kansas City wins by over 5.5 points") == "?"
    # The Democratic Republic of the Congo is not a party.
    assert _margin_side("Will the Democratic Republic of the Congo win by 2+ goals?") == "?"
    assert _margin_side("Will the Democratic candidate win the popular vote by 0-2%?") == "dem"


def test_rules_text_states_the_title_bucket():
    from utils.proposition import rules_bucket_differs
    k_rules = ("Will 0 to 9 Starship launches reach space in 2027? If between 0 to 9 Starship launches reach "
               "Space in 2027, then the market resolves to Yes.")
    assert not rules_bucket_differs(_SHIP_K.format("0 to 9"), k_rules)
    # A title put together with the wrong outcome label.
    assert rules_bucket_differs(_SHIP_K.format("10 to 19"), k_rules)
    # Same bucket in other words, and a count read as whole numbers.
    assert not rules_bucket_differs("Pro Football: New England Total Wins — 10+ wins",
                                    "Will the New England pro football team win at least 10 games this season? If ...")
    assert not rules_bucket_differs("Will the Patriots have more than 9.5 wins?",
                                    "Will the Patriots have 10 or more wins? This market ...")
    # Nothing to compare: no bucket in the title, or none in the question.
    assert not rules_bucket_differs("Will Michigan win?", k_rules)
    assert not rules_bucket_differs(_SHIP_K.format("0 to 9"), "This market resolves on launches. 5 to 9 count.")
    assert not rules_bucket_differs(_SHIP_K.format("0 to 9"), None)
    # Kalshi's statement titles open "<title> If <rule>".
    k_tt = "Pittsburgh over 20.5 points scored If Pittsburgh scores over 20.5 points in the Pittsburgh vs Tennessee game"
    assert not rules_bucket_differs("Pittsburgh vs Tennessee: Team Total — Pittsburgh over 20.5 points", k_tt)
    assert rules_bucket_differs("Pittsburgh vs Tennessee: Team Total — Pittsburgh over 19.5 points", k_tt)


# 2026-12-28: once nested buckets passed the gate, the fuzzy matcher paired
# "New Mexico home values ... Above $313,000" (and New Jersey, Minnesota,
# Memphis) with "Will the median home value in NYC be at least $510,000".
_NYC = "Will the median home value in NYC be at least $510,000 on December 31?"


def test_places_must_agree():
    from utils.proposition import us_places
    assert incompatibility("New Mexico home values in December — Above $313,000", _NYC) \
        == "place new mexico vs new york"
    assert incompatibility("Memphis, TN home values in December — Above $150,000", _NYC)
    # Same place, other words: NYC, New York, New York City are one.
    assert incompatibility("New York home values in December — Above $510,000", _NYC) is None
    assert us_places("Highest temperature in New York City?") == us_places("NYC high temp")
    assert us_places("Washington, D.C.") == us_places("Washington Commanders") == {"washington"}
    assert us_places("Tampa Bay Buccaneers") == us_places("Tampa") == {"tampa"}
    # Longest name first.
    assert us_places("Kansas City Chiefs") == {"kansas city"}
    assert us_places("West Virginia") == {"west virginia"}
    assert incompatibility("Kansas City Chiefs to win", "Kansas Jayhawks to win").startswith("place")
    # One title naming no place, or a place the list lacks, is not compared.
    assert incompatibility("Home values in December — Above $510,000", _NYC) is None
    assert us_places("LA Rams") == frozenset()
    # Any shared place is enough: a game names both teams' cities.
    assert incompatibility("Boston vs Chicago — Boston", "Will the Boston Celtics win on 2027-01-05?") is None


def test_matcher_number_guard_joins_thousands():
    from scripts.matcher import _guard_numbers
    assert _guard_numbers("Above $313,000") == {"313000"}
    assert not _guard_numbers("Above $313,000") & _guard_numbers("at least $510,000")
    assert _guard_numbers("$1,234,567.89 or 4.5%") == {"1234567.89", "4.5%"}
    # Not a thousands group: read as separate numbers, as before.
    assert _guard_numbers("12,34") == {"12", "34"}
    assert _guard_numbers("5, 6 or 7") == {"5", "6", "7"}
