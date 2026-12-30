# Handoff — Pred Arbitrage

**Last updated:** 2026-10-15 (docs consolidated; the June-era handoff, AUDIT,
NOTES_FOR_REVIEWER and MATCHING_REVIEW are in [history/](history/))
**Live:** https://pjmerica.github.io/pred-arbitrage/ (GitHub Pages from `docs/` on `master`)

Pred-arbitrage scrapes every open market on Kalshi, Polymarket and PredictIt, pairs markets
that ask the same question, and prices a cross-platform basket (YES on one platform + NO on
the other) at the live order books. A basket that costs less than $1 after real fees is a
locked profit. Its election-only sibling is `polling-agg-2026`. The two repos share some files
(below) but never import from each other.

Other docs:
- [CHANGELOG.md](CHANGELOG.md): every hand-written change and why.
- [SCRAPER_NOTES.md](SCRAPER_NOTES.md): platform API quirks.
- [tools/README.md](tools/README.md): the CI checks.
- [history/](history/): how the project got here, including the incident write-ups.

---

## 1. Start here

**Work from the GitHub issue "Board health: needs attention"** (`tools/health.py`, the last
CI step). It opens itself when something needs a human, which notifies the owner. It updates
itself while the problem persists and closes itself when it clears. No open issue means nothing
to do. It lists:
- unreviewed market families with live pairs (`data/processed/series_review.csv`);
- series-map approvals lapsing within 14 days;
- links the link check had to repair;
- stale data (full scrape > 14 h old, or no re-price for > 4 h);
- held-back baskets: unverified, with a positive return.

Every CI run's job summary also shows the live re-check of each guaranteed basket
(`tools/livecheck.py`) and the link check.

### CI

| Workflow | Schedule (UTC) | What it does |
|---|---|---|
| `refresh.yml` "Daily refresh" | 00:07, 12:07 | tests → `run_all.py` (scrape everything, re-match, price) → link check/repair → dashboard smoke test → live re-check → commit → health issue. ~10-15 min. |
| `reprice.yml` "Re-price (hourly)" | :17 every hour | watchdog (dispatches `refresh.yml` if the last full scrape is > 14 h old) → tests → `run_all.py --reprice` (re-fetch only the matched pairs' books + PredictIt, ~1,200 requests) → same checks → commit → health issue. ~6-8 min. |
| `keeper.yml` "Keep prices hourly" | always running; :41 cron as backstop | `tools/keeper.py`: starts a re-price ~57 min after the last pricing run started, unless one is queued or running; hands off to its successor after ~5h45m. Holds 1 of the account's 20 job slots. Stop: `gh workflow disable keeper.yml`, then cancel its run. |
| `llm-validate.yml` | manual | Scores `tools/llm_review.py` against the hand-reviewed families. Unused: the owner prefers deterministic rules to an API key. |

The workflows share the `pred-arb-data` concurrency group, so they never overlap. The link check
and live re-check have `continue-on-error` and can't block a publish; failing tests or a failing
smoke test do block it, and the live page then keeps its last good data.

**GitHub's cron is best-effort and fires late or not at all.** From October to December 2026 the
hourly re-price ran about 4 times a day, which is why `keeper.yml` starts it since 2026-12-30. Full
refreshes start up to ~6 h late, and the watchdog only runs when a re-price does. Health only
runs inside a CI run, so it can't report a gap while nothing is running.

### Running locally

```bash
py -m pytest tests -q          # regression suite (one case per past fake-arb class)
py run_all.py                  # full refresh (~15 min)
py run_all.py --reprice        # re-price the last full run's pairs (~6 min)
node tools/dash_smoke.js docs tools/dash_exercise.js
```

Python is `py` on the owner's machine. Before committing code, revert the generated files
(`docs/arb_data.js`, `data/processed/*`, `data/raw/*`, `data/reprice/*`); CI regenerates them.

**Commits:** plain messages, **no Claude co-author line**. Every hand-written commit gets a
CHANGELOG entry: write `[pending]`, commit, then fill in the hash in a follow-up
`changelog: log own commit hash for <hash>` commit. If a rebase changes the hash, correct it.

---

## 2. The rules (each one exists because of a real incident)

- **Only structured match types can be `guaranteed`** (`VERIFIED_MATCH_TYPES` in
  `scripts/arb_scanner.py`):
  - threshold;
  - tournament-tennis, tournament-worldcup, tournament-league, tournament-season;
  - game;
  - primary-nominee;
  - general.

  A title-similarity (`fuzzy`) pair can be guaranteed only when its market family is
  **approved in the series map** or **template-matched** (below). Anything else shows as
  `unverified`.
- **Every fuzzy pair must pass `utils/proposition.incompatibility()`.** It is the outcome
  gate: placement (win / 2nd / top-N / finalist / qualify / playoffs), period, division,
  fixture teams and date, day vs window, "or above" vs "exactly", exact score, mention counts,
  numeric buckets, US places, subject, full person name and same-city club initials. **A new fake class
  gets a new field here** (plus a regression test), not a one-off guard. The scanner re-runs
  the gate on every pass, so a fix applies at the next re-price.
- **US places** (`us_places`, in the gate since 2026-12-28): two titles that both name a US state or
  big city must share one, so "New Mexico home values" no longer meets "median home value in NYC"
  even at the same strike. A title naming no place, or only one the list lacks ("LA", "OKC"), is not
  compared, and a state and its same-named city count as one (New York, Washington). Over 10,554
  matched pairs (1,170 naming a place on both sides) it rejected only the 8 wrong home-value pairs. Person names that are
  also places (Sam Houston, Wellington Phoenix, Austin Millz) can't trip it alone: both titles about
  one subject carry the name, and any shared place passes.
- **Numeric buckets have a direction** (`bucket`, `bucket_relation`, `bucket_yes_side` in
  `utils/proposition.py`, 2026-12-28). Each title's number is read as one interval: "0 to 9",
  "5-9", "between 3% and 5%" are closed ranges; "at least 30", "30 or more", "30+" are
  [30, inf); "above 69", "more than 600", ">69" are (69, inf); "at most 4", "4 or fewer",
  "up to 4" are (-inf, 4]; "below 5", "fewer than 5", "<5" are (-inf, 5). Dates, year spans
  ("2026-27"), formations, exact scores and odds ("10 to 1") are not buckets. A YES + NO basket
  is a hedge only when the YES leg's bucket **contains** the NO leg's, so:
  - equal buckets: either direction;
  - one contains the other: only YES on the containing side. `compute_arb(yes_only=)` does not
    try the other direction at all, and the row carries `bucket_yes_leg` (`a` / `b`). Kalshi
    "10 to 19" vs Polymarket "10-14": YES Kalshi only (YES 10-14 + NO 10-19 loses both at
    15-19, the 16.79% the Starship family showed);
  - overlapping in part, or not at all: different questions, the gate rejects the pair.

  A one-way basket can pay $2: YES on the wider range + NO on the narrower pays both legs when
  the result falls between them. Its action text says so, and the board shows a "one way" badge.
  **Margin buckets carry a side** (2026-12-29): in a title about a margin ("margin", "win ... by")
  a Republican-side bucket reads as negative, so Kalshi "popular vote margin — Dem, 0 to 2%" and
  "— GOP, 0 to 2%" ([0, 2] and [-2, 0]) share only a tie and are rejected. A margin naming no side
  (or both) is not compared with one naming a side, nor a margin with a non-margin. Spreads ("X wins
  by over 5.5 points") are margins with no party and compare as before.

  Endpoints count ("above $327,000" holds less than "at least $327,000"). Values compare as
  real numbers, except that when both titles name the same count noun (`_COUNT_NOUN`: wins,
  launches, games, goals, seats, ...) and no number carries %, $ or a magnitude, both buckets
  are read as whole numbers from 0 up: "more than 9.5 wins" is "10+ wins", and "<5 launches"
  nests in "0 to 9". Whether the two venues count the same things (ties as half wins, say) is
  the family review's question, as it is for equal strikes. Directions come from the titles;
  for a basket, each title is also checked against the opening of its own rules text (both
  venues restate the market's question there, or Kalshi its title before "If ..."):
  `rules_bucket_differs` holds a basket back as `criteria_warn:bucket` ("rules text differs")
  when they state different buckets (2026-12-29: all 2,529 texts behind a matched title with a
  bucket agreed). Until 2026-12-28 the gate knew only "above/below X"
  and "between X and Y", compared them for equality (within 0.1%), and let any other form
  through unread.
- **Election party legs go through `utils/election_shapes.py`** (identical file in
  polling-agg). It is an allowlist; Polymarket lists margin buckets, "within 5%",
  "closest race" and governor+Senate combos under every race.
- **The scanner downgrades guaranteed → unverified** when:
  - one leg is effectively settled;
  - the rules texts look different (`criteria_warn`);
  - the resolution windows don't nest (`window_mismatch`);
  - a crypto basket buys YES on Kalshi (`basis_risk_direction`: CF trimmed mean vs Binance wick);
  - the return is above 25% (15% until 2026-10-19);
  - a game leg kicked off in the last 8 h (`in_play`, from Polymarket's `gameStartTime`); a single-game
    market (`match_type` game) stays held back from kickoff on, with no 8 h limit (2026-11-12);
  - fewer than 5 contracts are fillable at the quoted prices on both legs (`below_min_size`:
    Polymarket's minimum order, and the size below which Kalshi's fee round-up beats the margin);
  - it is an election basket settling 2026-11-03 .. 2027-01-31 (`ELECTION_SETTLING`).

  The action text names the reason.
- **Window containment** (`utils/rules_window.py`): the YES leg's resolution window must
  contain the NO leg's. "Postponed after <date>" counts as a window end, and Kalshi's close
  date stands in for a missing end on tournament / primary / template pairs. Kalshi's
  "in <year> (ET)" with no other date reads as that calendar year (2026-12-28: an approved
  family can roll to next year's Kalshi event while Polymarket's stays on this year's; the
  pardon family did, and showed 15% "guaranteed" on disjoint windows). A window that closes
  at an FOMC meeting ("the completion of the ... (FOMC) meeting for July 2027, currently
  scheduled for July 27 to 28", "If no July meeting takes place by August 7, 2027") has an
  earliest end (the scheduled last day, else the 1st of the month) and a latest end (the
  fallback date, else the scheduled day, else the month's end); the YES leg is judged on its
  earliest end and the NO leg on its latest (2026-12-28: the fallback was read as the end, which
  would have passed YES Polymarket against Kalshi's "Before Aug 2027"). A family's `safe_yes`
  is enforced here. The window check runs after the basket is priced, so a blocked direction is
  downgraded to unverified, not swapped for the other one. Swapping would never find a basket: on
  each venue a YES ask plus a NO ask costs at least $1, so the two directions' costs add up to at
  least $2 and at most one of them can be under $1.
- **Stakes are proportional to price** (equal contracts on both legs). Return and profit are
  per $ staked. Never size by inverse odds: that split was backwards and lost money in the
  likely outcome.
- **Fees are real per leg** (`utils/fees.py`, identical in polling-agg):
  - Kalshi: 0.07 × series multiplier × P(1−P).
  - Polymarket: market fee rate × p(1−p).
  - PredictIt: 10% of profit + 5% withdrawal.
  - Plus a 0.5¢ margin per basket.

  Guaranteed needs ≥ 0.25% return. The "net gap" column uses the same fees at the display prices (2026-12-30); the flat `FEES`
  dict is only the fallback when no per-leg fees are passed.
  A Polymarket fee schedule whose exponent is not 1 is treated as unknown (flat fee).
- **`annualized_return_pct`** (2026-11-12): return x 365 / days to settle, shown under the return.
  Most baskets settle months out: on 2026-11-12, 33 of 42 guaranteed baskets were under 4% a year.
- **Links** are built only in `utils/links.py`:
  - Kalshi: `/markets/{series}/{event}`, lowercase, series = event-ticker prefix.
  - Polymarket: `/event/{event}/{market}`.

  CI re-derives every link from the API by the priced ID and repairs it (`tools/linkcheck.py --fix`).
- **Don't:**
  - feed non-Yes/No Polymarket markets (team moneylines) into fuzzy matching: their two tokens
    are two teams, so a "basket" is a double bet;
  - remove the `[flipped]` quote swap in the scanner (the fake 85% Wyoming arb);
  - pair across category groups;
  - let scrutiny drop pairs on low rules-text similarity (identical questions score 5-13 across
    venues);
  - approve a family without reading **both rules texts in full**.

### Series map and templates

`data/series_map.json` holds hand-reviewed Kalshi-series ↔ Polymarket-event families (290 on
2026-10-15). Each entry has the following fields:
- `status`: approved / rejected;
- `note`: what both sides resolve on;
- `caveat`: ties, deadlines, extra time;
- optional `safe_yes`: the only hedged direction, when one fits every pair in the family. A
  family whose direction varies pair by pair needs none if the gate or the window check can
  tell: nested buckets (Starship launches) and FOMC-meeting deadlines (Fed cut) are held to
  their own direction pair by pair;
- optional `review_by`, plus `on_lapse: "reject"` to retire it on that date (otherwise it
  returns to the queue);
- optional `polymarket_market_kinds`.

Kalshi `*MENTION*` series are rejected by rule.

Unreviewed families with live pairs go to `data/processed/series_review.csv` and the health
issue. **Template match** (`utils/rules_template.py`) auto-reviews a family when both of its
rules texts (names, dates and numbers masked) match both texts of an approved reference. The
references are `tests/data/reviewed_families.json` plus the auto-grown `data/template_refs.json`.
Soccer BTTS / correct-score / winner / total / spread pairs are checked per pair from the
standard period clause (`_SOCCER`: each platform's sentence for full match, first half, second
half). When a platform rewords that sentence every soccer pair falls to hand review; Polymarket
did in mid-December 2026 and it went unnoticed for two weeks, so the health issue now flags a
soccer family whose two texts were read and still failed (`rules_read` in series_review.csv).
First-to-score always stays hand-reviewed, because Kalshi counts extra time.

---

## 3. Pipeline

`run_all.py` (full refresh):

```
scrapers/kalshi.py            -> data/raw/kalshi_markets.csv      (trade-api v2; aborts below 7,000 events)
scrapers/polymarket.py        -> data/raw/polymarket_markets.csv  (/events/keyset; aborts below 10,000 events)
scripts/freshen_polymarket.py    live CLOB bid/ask/mid over gamma's stale snapshot
scrapers/predictit.py         -> data/raw/predictit_markets.csv
scrapers/house_incumbents.py  -> data/processed/house_incumbents.json
scripts/matcher.py            -> data/processed/matched_pairs.csv
scripts/elections.py          -> data/processed/election_pairs.csv (US 2026 races, ported from polling-agg)
scripts/arb_scanner.py           pass 1: writes depth_targets.csv
scripts/fetch_depth.py        -> data/raw/orderbook_depth.csv     (YES and NO books of matched markets)
scripts/arb_scanner.py           pass 2: docs/arb_data.js
scripts/trim_reprice_inputs.py-> data/reprice/*.csv               (matched rows only, for --reprice)
```

`--reprice` restores `data/reprice/*.csv` into `data/raw/` and runs only PredictIt, the two
scanner passes and `fetch_depth`. The scanner's freshness guard refuses to publish if a raw
CSV is older than 12 h (26 h for the Kalshi/Polymarket inputs in re-price mode).

The full Kalshi/Polymarket scrapes are **not committed**. CI commits only an explicit file
list: `docs/arb_data.js`, `data/reprice/*`, `predictit_markets.csv`, `orderbook_depth.csv` (full
refresh only, to keep the repo small),
`matched_pairs.csv`, `election_pairs.csv`, `series_review.csv`, `house_incumbents.json`,
`series_map.json` and `template_refs.json`. On a rebase conflict the full refresh keeps its
own generated files, but master's `series_map.json` (the human edit).

### Matchers (`scripts/matcher.py`)

| Function | match_type | Keys on |
|---|---|---|
| `match_threshold_pairs` | threshold | asset (whole words), direction, exact strike, month/day or year window with its year, touch vs level (crypto, commodities) |
| `match_tournament_winner` | tournament-tennis / -worldcup | tournament, gender, player / country |
| `match_league_futures` | tournament-league | league, season, team (`_LEAGUE_TEAMS`), cross-checked with Kalshi's label |
| `match_season_totals` | tournament-season | team, season, win-total / points line |
| `match_games` | game | league, date, teams; moneyline, spread, total, halves, team totals; tennis, UFC |
| `match_primary_nominee` | primary-nominee | race_id, party, person |
| `match_political` / `elections.py` | political / general / general_candidate | race_id + party side via election_shapes |
| `match_soccer_fixtures` | fuzzy (so family/template checks apply) | date, teams (base slug), market kind; one Polymarket market per pair (clash guard) |
| `match_subject_events` | fuzzy | Kalshi subject-list events ↔ Polymarket by shared names, wording rule, edition year, event date ±45 d |
| `match_fuzzy` | fuzzy | rapidfuzz `token_sort_ratio` within category groups, per-category thresholds, then the gate |

### Prices: display vs fillable (don't mix them)

- `implied_prob_*` is the **display** price, matching each platform's own UI:
  - Kalshi: last price;
  - Polymarket: bid/ask midpoint, never `last_trade_price` (the Espaillat incident);
  - PredictIt: midpoint.

  The dashboard no longer shows these (its price cells are live asks); they only feed the
  gap columns. Where a display price sits outside the live bid/ask (Kalshi's last trade can be
  days old), `compute_arb` uses the book midpoint for the gap instead.
- `fillable_ask_*` / `fillable_no_ask_*` are the **live order book** prices, and the basket
  math uses only these (the Somaliland incident: midpoint math overstated a basket by 3 pp).
- Polymarket NO is its own token with its own book: fetch it, don't infer `1 − YES bid`.
  Kalshi NO ask = 1 − best YES bid.
- `arb_type`:
  - `guaranteed`: basket < $1 after fees, verified;
  - `unverified`: the same math but held back;
  - `pre-fee`: < $1 only before fees;
  - `price-gap`: no basket;
  - `one-sided`: no real book on either direction.
- Don't trust `active` / `open` flags on either platform: filter on the dates. Polymarket
  bids/asks aren't sorted best-first.

---

## 4. Shared with polling-agg

`utils/fees.py`, `utils/election_shapes.py` and `tools/linkcheck.py` are identical in both
repos; change both together. `tools/health.py` is the same tool plus pred-arb-only parts.
`utils/races.py` and `scrapers/house_incumbents.py` were ported once and have since diverged.

---

## 5. When something breaks

1. Open the failing run in [Actions](https://github.com/pjmerica/pred-arbitrage/actions) and
   expand the failed step.
2. **Tests failed:** a code change reintroduced a fake class. Fix the code, never the test.
3. **Scraper aborted below its sanity floor:** a platform outage or a changed API. The board
   keeps its last data; check SCRAPER_NOTES.md.
4. **Freshness guard:** a raw CSV is stale (often a skipped full refresh). Dispatch
   `refresh.yml`.
5. **Smoke test failed:** the page would throw on the new data. Run `dash_smoke.js` locally.
6. **Push failed after 3 attempts:** concurrent commits. Re-run.
7. **A wrong pair on the board:** find which gate field should have caught it, add the field
   to `utils/proposition.py` (or reject the family in the series map), and add a regression
   test.

`tools/deep_check.py` is a manual diagnostic. It re-fetches full books for the top 50 rows and
grades them REAL / MARGINAL / THIN / GONE / WRONG_PAIR at 0/1/3 pp slippage.

---

## 6. Open items

- **Cron reliability:** see §1. Owner decided 2026-10-15 not to add an outside trigger
  (external cron service, local scheduled task or a sleeping runner); the board updates when
  GitHub's cron fires, about 4 times a day. Don't propose it again.
- **Repo history is ~800 MB** (old committed scrapes). Shrinking it needs a history rewrite
  and force-push (owner's call).
- **Lapsing approvals** (the health issue lists each 14 days ahead):
  - **Retire themselves** (`on_lapse: reject`):
    - KXMLSFTTS 10-18;
    - KXHOUSERACE and KXAKSENGOVCOMBO 11-02;
    - KXUEFANLFTTS 11-18;
    - KXLIGAMXFTTS 11-30;
    - KXUECLFTTS 12-20;
    - KXUCLFTTS and KXUELFTTS 2027-01-28;
    - KXAFCCLFTTS 2027-02-20;
    - KXPRESPERSON 2028-11-06.
  - **Return to the review queue** 11-30: KXUEFANLBTTS, KXUEFANL1HBTTS, KXUEFANLSCORE and
    KXCONCACAFNLBTTS.
- **Unplayed games** (accepted by the owner 2026-10-19): a tennis walkover or cancelled game pays 50-50 on
  Polymarket but a Kalshi-determined "fair price" on Kalshi, so a game basket can return less than its cost
  (~1-2% of tennis matches). No warning or hold-back; don't re-propose.
- **PredictIt** has no public order book, and its API can be ~5 min stale.
- **pandas is pinned below 4** (`requirements.txt`, 2026-12-29). CI installs the newest pandas, and
  3.x logged three `Pandas4Warning`s that 4.0 turns into errors: `.at` adding a column in the
  scanner's re-price loop, and `&` / `~` on an empty text column in `elections.py` (both fixed). Lift
  the pin once a run under pandas 4 logs no warnings.
- **Bucket and deadline limits** (2026-12-28, after the bucket reader and the FOMC deadline went in;
  see §2). What they still don't do:
  - The matcher's own numeric guard (`match_fuzzy`) drops a pair whose titles share no number, so
    Kalshi "Above 69" never meets Polymarket "30 or more", and "0 to 9" never meets "<5", although
    both nest. Those baskets are simply not found; nothing wrong reaches the board.
    The guard reads a thousands separator as part of its number (`_guard_numbers`): split, "$313,000"
    and "$510,000" shared a "000", and once nested buckets passed the gate the matcher paired New
    Mexico, New Jersey, Minnesota and Memphis home values with NYC's (2026-12-28 refresh).
  - Only the opening of a rules text is compared with its title, not the rest of the rules (a
    rule that redefines the count further down is the family review's to catch).
  - The only deadline kind added is the FOMC meeting. Other event-relative deadlines ("by the next
    OPEC meeting", "before the season ends") are read only where the rules text states a date.
- **Residual risks the board does not price** (2026-11-12 review; none is a bug, all are the owner's call):
  - **Crypto touch baskets (YES Polymarket + NO Kalshi).** Kalshi settles on the CF index in dollars, Polymarket
    on Binance's USDT pair. If the index touches the strike and Binance stops short (USDT above $1, or a few
    dollars of basis) and the price then turns, both legs lose. Small, not zero.
  - **Legs are priced minutes apart** (all Kalshi books, then all Polymarket books). `tools/livecheck.py`
    re-prices each basket back to back but only reports.
  - **Who decides.** Polymarket outcomes are settled by UMA's vote, Kalshi's by Kalshi; the same rules text can
    still be settled differently. Postponed games are the standing example (see Unplayed games).
  - **Return is on the basket cost**, not cost plus fees (overstates by about 2% of itself), and money sits on
    two platforms until the later leg settles.
