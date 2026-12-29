"""Outcome signature: what a market title actually resolves on.

Title similarity says two markets are ABOUT the same thing; it can't say
they resolve on the same OUTCOME. Every fake pair found in the
2026-09-23 review differed in exactly one of these fields while scoring
80+ on token_sort_ratio:

  position  win / place-2 / place-3 / top-N / last / qualify
            ("Big Brother — 2nd place — X" vs "Will X win Big Brother?")
  period    full game / 1st half / 2nd half
            ("BTTS" vs "Both Teams to Score in Second Half")
  division  women / men / open
            ("Chess Olympiad Women's — China" vs "... Open Tournament")
  teams     the two sides of an "A vs B" fixture
            ("Austria vs Israel" vs "Australia vs Brazil")
  game_date fixture date (series repeat the same matchup on consecutive days)
  day_scope a specific calendar day vs a whole month/year
            ("How high will XRP get in September" vs "above $1.70 on Sept 25")
  person    every name token of the subject
            ("Mojtaba Khamenei" vs "Will Ali Khamenei be ...")

`incompatibility(a, b)` returns the first field on which two titles
disagree (or None). It's a gate, not a matcher: fuzzy scoring still
proposes candidates; this rejects any candidate whose outcome differs.
"""

import re
import unicodedata

from rapidfuzz import fuzz

_ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
        "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}


def fold(s) -> str:
    """Lowercase, strip diacritics, hyphens/dashes -> space."""
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"\s+", " ", re.sub(r"[-‐–—_/]", " ", s)).strip()


def position(title) -> str | None:
    """Placement the market pays on; None when unspecified (treated as
    'win-compatible': "2028 Democratic nominee — X" ≈ "Will X win the
    nomination?")."""
    t = fold(title)
    # "Pro Football Playoff Qualifiers — Arizona" = "Will the Arizona
    # Cardinals make the 2027 NFL Playoffs?" (2026-10-14); a play-in
    # tournament qualifier is not a playoff team.
    if re.search(r"\bplayoffs? qualif(?:y|ies|ier|iers|ication)\b|\bqualif\w* for the playoffs?\b", t):
        return "playoffs"
    if re.search(r"\bqualif(?:y|ies|ier|iers|ication)\b", t):
        return "qualify"
    if re.search(r"\b(?:finish(?:es)?|place[sd]?|come in)\s+last\b|\blast place\b", t):
        return "last"
    # "Dancing with the Stars — Finalists — X" vs "Will X win DWTS?" scored
    # 134% fake returns (2026-09-24): reaching the final ≠ winning it.
    # "Worlds 2026 Quarterfinalists — Hanwha" vs "Will Hanwha win Worlds
    # 2026?" (143% fake return, 2026-10-13).
    if re.search(r"\bquarter ?finalists?\b|\bquarter ?finals?\b", t):
        return "quarterfinal"
    if re.search(r"\bsemi ?finalists?\b|\bsemi ?finals?\b", t):
        return "semifinal"
    if re.search(r"\b(?:make|makes|reach|reaches|qualify for)\s+the\s+(?:\w+\s+){0,3}playoffs?\b", t):
        return "playoffs"
    if re.search(r"\bfinalists?\b|\b(?:reach|make|advance to)\b.{0,40}?\bfinals?\b", t):
        return "finalist"
    m = re.search(r"\btop\s+(\d+)\b", t)
    if m:
        return f"top{m.group(1)}"
    m = re.search(r"\b(first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th)[\s-]*place\b", t)
    if m:
        n = _ORD[m.group(1)]
        return "win" if n == 1 else f"place{n}"
    if re.search(r"\b(?:winner|champion|top finisher|win|wins|won)\b", t):
        return "win"
    return None


def period(title) -> str | None:
    t = fold(title)
    if re.search(r"\b(?:second|2nd)\s+half\b|\b2h\b", t):
        return "2H"
    if re.search(r"\b(?:first|1st)\s+half\b|\b1h\b", t):
        return "1H"
    return None


def division(title) -> str | None:
    t = fold(title)
    if re.search(r"\bwomen'?s?\b|\bwomens\b|\bladies\b", t):
        return "women"
    if re.search(r"\bmen'?s?\b", t):
        return "men"
    if re.search(r"\bopen tournament\b|\bopen section\b", t):
        return "open"
    return None


# Stat-leader category (2026-10-15): Kalshi KXNBASTATLEADER lists every
# per-game leader under one series, and "Rebounds Per Game Leader - Anthony
# Edwards" passed the gate against Polymarket "Will Anthony Edwards lead the
# NBA in points per game?". Compared only when both titles name a stat.
_STAT_KINDS = [
    ("ppg", r"\bpoints per game\b|\bppg\b|\bscoring (?:title|leader|champion)\b"),
    ("rpg", r"\brebounds per game\b|\brpg\b|\brebounding (?:title|leader)\b"),
    ("apg", r"\bassists per game\b|\bapg\b"),
    ("spg", r"\bsteals per game\b|\bspg\b"),
    ("bpg", r"\bblocks per game\b|\bbpg\b"),
    ("3pm", r"\b(?:three|3)[ -]?pointers?\b|\bthrees made\b"),
    ("hr", r"\bhome runs?\b"),
    ("rbi", r"\brbis?\b|\bruns batted in\b"),
    ("avg", r"\bbatting average\b|\bbatting title\b"),
    ("so", r"\bstrikeouts?\b"),
    ("passyd", r"\bpassing yards?\b"),
    ("rushyd", r"\brushing yards?\b"),
    ("recyd", r"\breceiving yards?\b"),
    ("sacks", r"\bsacks?\b"),
    ("assists", r"\bmost assists\b|\bassists? leader\b"),
    ("goals", r"\bmost goals\b|\btop (?:goal ?)?scorer\b|\bgolden boot\b"),
]


# MVP scope (2026-10-20): Kalshi "Pro Basketball Finals MVP Winner - LeBron
# James" paired with Polymarket "Will LeBron James win the 2026-27 NBA MVP?"
# (the regular-season award). Kalshi calls the World Series MVP "Pro
# Baseball Championship Series MVP", so that phrase is the postseason award.
_MVP_SCOPES = [
    ("lcs", r"\b(?:league championship series|alcs|nlcs)\b"),
    ("conference", r"\bconference finals?\b"),
    ("allstar", r"\ball[- ]star\b"),
    ("postseason", r"\bfinals\b|\bworld series\b|\bsuper bowl\b|\bchampionship series\b|\bconn smythe\b|\bstanley cup\b"),
]


def mvp_scope(title) -> str | None:
    t = fold(title)
    if not re.search(r"\bmvp\b|\bmost valuable player\b|\bconn smythe\b", t):
        return None
    for kind, rx in _MVP_SCOPES:
        if re.search(rx, t):
            return kind
    return "season"


def stat_kind(title) -> str | None:
    t = fold(title)
    for kind, rx in _STAT_KINDS:
        if re.search(rx, t):
            return kind
    return None


# Strike (2026-10-19): Kalshi "Lowe's comparable sales growth in Q3 - Above
# -2%" paired with Polymarket "Will Target Q3 comparable sales growth be
# above 5%?" - the matcher's threshold guard missed negative numbers and
# allowed a 0.5 difference (4.5% vs 5%). Direction + signed value + unit;
# compared only when both titles state one.
_STRIKE_RE = re.compile(
    r"\b(above|over|more than|greater than|at least|below|under|less than|at most)\s+"
    r"\$?\s*(-?\d[\d,]*\.?\d*)\s*(%|k|m|bn?|million|billion|thousand)?", re.IGNORECASE)
_STRIKE_DIR = {"above": "gt", "over": "gt", "more than": "gt", "greater than": "gt", "at least": "gt",
               "below": "lt", "under": "lt", "less than": "lt", "at most": "lt"}
_STRIKE_UNIT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}


_RANGE_RE = re.compile(r"\bbetween\s+\$?\s*(-?\d[\d,]*\.?\d*)\s*%?\s*(?:and|to|-)\s+\$?\s*(-?\d[\d,]*\.?\d*)",
                       re.IGNORECASE)


def strike(title):
    """(direction, value) of the first 'above/below X' phrase, ('range',
    (lo, hi)) for 'between X and Y' brackets, else None."""
    r = _RANGE_RE.search(str(title or ""))
    if r:
        try:
            return "range", (float(r.group(1).replace(",", "")), float(r.group(2).replace(",", "")))
        except ValueError:
            return None
    m = _STRIKE_RE.search(str(title or ""))
    if not m:
        return None
    try:
        v = float(m.group(2).replace(",", ""))
    except ValueError:
        return None
    u = (m.group(3) or "").lower()
    v *= _STRIKE_UNIT.get(u, 1)
    return _STRIKE_DIR[m.group(1).lower()], v


def _strikes_differ(a, b) -> bool:
    sa, sb = strike(a), strike(b)
    if not sa or not sb:
        return False
    if sa[0] != sb[0]:
        return True
    if sa[0] == "range":
        return sa[1] != sb[1]
    return abs(sa[1] - sb[1]) > max(1e-3 * max(abs(sa[1]), abs(sb[1])), 1e-9)


# Company metric subject (2026-10-19): the same Polymarket "Target Q3
# comparable sales" market paired with Lowe's, Ulta, Canadian Tire and
# Victoria's Secret. The subject is the name before the metric phrase.
_METRIC_RE = re.compile(
    r"^(?:will\s+)?(?:the\s+)?(.+?)\s*(?:'s\s+)?(?:\(\w+\)\s*)?(?:q[1-4]\s+|fy\s*\d{2,4}\s+|20\d\d\s+)*"
    r"(?:comparable|same[- ]store|comp)\s+sales\b"
    r"|^(?:will\s+)?(?:the\s+)?(.+?)\s*(?:'s\s+)?(?:q[1-4]\s+|fy\s*\d{2,4}\s+|20\d\d\s+)*"
    r"(?:quarterly\s+)?(?:revenue|eps|earnings per share|deliveries|net income)\b", re.IGNORECASE)


def metric_subject(title) -> set | None:
    m = _METRIC_RE.search(fold(title).strip())
    if not m:
        return None
    subj = m.group(1) or m.group(2) or ""
    words = {w for w in re.findall(r"[a-z0-9]+", subj) if w not in {"s", "q1", "q2", "q3", "q4", "inc", "corp", "the"}}
    return words or None


def _bound(title) -> str | None:
    t = fold(title)
    if re.search(r"\bor (?:above|higher|more|greater|stronger)\b|\bat least\b", t):
        return "gte"
    if re.search(r"\bpeak (?:at|as)\b|\bexactly\b", t):
        return "eq"
    return None


def _category(title) -> str | None:
    m = re.search(r"\bcategory\s*(\d)\b", fold(title))
    return m.group(1) if m else None


_TEAM_STOP = {"fc", "sc", "cf", "cd", "ec", "afc", "club", "the", "of", "and",
              "de", "la", "del", "republic", "city", "united", "real", "sporting",
              "athletic", "atletico", "st", "saint", "ir", "e", "y"}


def _team_tokens(name) -> set:
    toks = re.findall(r"[a-z0-9]+", fold(name).replace("&", " "))
    out = {t for t in toks if len(t) >= 3 and t not in _TEAM_STOP}
    # A name made only of stop words / short tokens ("Sporting CP") used to
    # come back empty, which made teams() return None and skipped the
    # fixture check entirely: Kalshi "Lens vs Sporting CP: BTTS" paired with
    # Polymarket "Defensor Sporting vs. CA Cerro" (2026-10-10). Fall back to
    # every 2+ letter token.
    return out or {t for t in toks if len(t) >= 2 and t not in ("the", "of", "and")}


def teams(title):
    """(teamA, teamB) token sets for "A vs B" titles, else None."""
    t = str(title or "")
    # "... ?: Toronto Blue Jays vs. Baltimore Orioles" -> take the part
    # after a question-colon; Kalshi "A vs B: BTTS — ..." -> before colon.
    if "?:" in t:
        t = t.split("?:", 1)[1]
    m = re.search(r"([^:?—–]+?)\s+vs\.?\s+([^:?—–]+)", t, re.IGNORECASE)
    if not m:
        return None
    a, b = _team_sig(m.group(1)), _team_sig(m.group(2))
    return (a, b) if a[1] and b[1] else None


def _team_sig(name):
    """(distinctive tokens, fallback tokens). Distinctive drops every club
    word ("united", "atletico", "sporting"...) and may be empty; fallback
    drops only the purely generic ones (_TEAM_GENERIC). Dots are removed so
    "D.C. United" gives "dc"."""
    toks = re.findall(r"[a-z0-9]+", fold(name).replace(".", "").replace("&", " "))
    return ({t for t in toks if len(t) >= 3 and t not in _TEAM_STOP},
            {t for t in toks if len(t) >= 2 and t not in _TEAM_GENERIC})


# Words that never identify a club on their own (a strict subset of
# _TEAM_STOP: "atletico", "sporting", "real" stay, they're half a name).
_TEAM_GENERIC = {"fc", "sc", "cf", "cd", "ec", "afc", "club", "the", "of", "and", "de", "la",
                 "del", "united", "city", "st", "saint"}


def _same_team(x, y) -> bool:
    # Both sides have distinctive tokens: those must overlap (keeps
    # "Manchester United" and "Newcastle United" apart). Otherwise compare
    # raw tokens: "Atletico" vs "Club Atletico de Madrid" (same club;
    # dropped by a distinctive-only fallback 2026-10-10) and "Sporting CP"
    # vs "Defensor Sporting" (different clubs, caught by the fixture's
    # other team).
    if x[0] and y[0]:
        return bool(x[0] & y[0])
    return bool(x[1] & y[1])


def _initial_conflict(a, b) -> bool:
    """Kalshi disambiguates same-city clubs with a trailing capital initial
    ("Tokyo V" = Tokyo Verdy, "New York I" = Islanders). Name matching drops
    one-letter tokens, so "Tokyo V wins by more than 2.5" paired with
    "Spread: FC Tokyo (-2.5)" (2026-10-14). Only that trailing form counts
    (one-letter words inside names - "Deportivo A Coruna", "D.C. United",
    "Defensa y Justicia" - are left alone): its letter must start a word the
    other name adds."""
    for x, y in ((a, b), (b, a)):
        m = re.search(r"(?:^|\s)([A-Z])\s*$", str(x or "").strip())
        if not m:
            continue
        tx = re.findall(r"[a-z0-9]+", fold(x)); ty = re.findall(r"[a-z0-9]+", fold(y))
        extra = [w for w in ty if w not in tx]
        if not any(w.startswith(m.group(1).lower()) for w in extra):
            return True
    return False


def _teams_compatible(ta, tb) -> bool:
    (a1, a2), (b1, b2) = ta, tb
    return bool((_same_team(a1, b1) and _same_team(a2, b2)) or (_same_team(a1, b2) and _same_team(a2, b1)))


def score(title):
    """Exact-score markets -> list of (team_tokens, goals), else None.

    Kalshi:     "Poland vs Bosnia and Herzegovina: Correct Score — Poland wins 2-0"
    Polymarket: "Exact Score: Poland 0 - 2 Bosnia and Herzegovina?"
    The Polymarket one is a BOSNIA 2-0 win: order in the title is the
    fixture order, not winner-first (fake pair 2026-09-24)."""
    t = str(title or "")
    m = re.search(r"exact score:\s*(.+?)\s+(\d+)\s*-\s*(\d+)\s+(.+?)\s*\??\s*$", t, re.IGNORECASE)
    if m:
        return [(_team_tokens(m.group(1)), int(m.group(2))),
                (_team_tokens(m.group(4)), int(m.group(3)))]
    m = re.search(r"^(.+?)\s+vs\.?\s+(.+?):\s*correct score\s*[—–-]\s*(.+?)\s+wins\s+(\d+)\s*-\s*(\d+)",
                  t, re.IGNORECASE)
    if m:
        home, away, winner = (_team_tokens(m.group(i)) for i in (1, 2, 3))
        hi, lo = sorted((int(m.group(4)), int(m.group(5))), reverse=True)
        return [(home, hi if home & winner else lo), (away, hi if away & winner else lo)]
    m = re.search(r"^(.+?)\s+vs\.?\s+(.+?):\s*correct score\s*[—–-]\s*(?:draw|tie)\s+(\d+)\s*-\s*(\d+)",
                  t, re.IGNORECASE)
    if m:
        g = int(m.group(3))
        return [(_team_tokens(m.group(1)), g), (_team_tokens(m.group(2)), g)]
    return None


def _scores_compatible(sa, sb) -> bool:
    for toks_a, goals_a in sa:
        match = [g for toks_b, g in sb if toks_a & toks_b]
        if not match or match[0] != goals_a:
            return False
    return True


_MONTHS = r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"


def day_scope(title) -> bool:
    """True if the title pins a specific calendar day ("on September 25",
    "Sept 25", "2026-09-25"). Year-end phrasing ("December 31, 2026",
    "Dec 31") is a year window, not a day, so it doesn't count."""
    t = fold(title)
    for m in re.finditer(rf"\b({_MONTHS})\.?\s+(\d{{1,2}})\b", t):
        if not (m.group(1).startswith("dec") and m.group(2) == "31"):
            return True
    return bool(re.search(r"\b20\d\d-\d\d-\d\d\b", t))


_NAME_STOP = {"the", "jr", "sr", "ii", "iii", "iv", "of", "and", "de", "la", "van", "von", "bin", "al"}


def _subject(title) -> str | None:
    """Kalshi-style trailing subject: text after the last em/en dash."""
    t = str(title or "")
    for sep in ("—", "–"):
        if sep in t:
            # Drop Kalshi period labels ("Reg Time: Wales", "1st Half: Both
            # Teams To Score"): the period is checked separately, and the
            # label read as part of a person's name made "Regulation Time
            # BTTS" fail the person check (2026-10-12).
            return re.sub(r"^(?:reg(?:ulation)? time|1st half|2nd half|first half|second half)\s*:\s*",
                          "", t.rsplit(sep, 1)[1].strip(), flags=re.IGNORECASE)
    return None


def person_mismatch(a, b) -> bool:
    """A multi-word trailing subject on one side must appear token-by-token
    (fuzzily, for spelling variants like Vasil/Vassil) in the other title.
    Single-word subjects are left to the existing subject guards (country
    names like "USA" vs "the US" need their own aliasing)."""
    for x, y in ((a, b), (b, a)):
        subj = _subject(x)
        # Only proper names: every significant word capitalised, no digits.
        # "Game goes to extra innings" / "Category 5 or above" are outcome
        # labels, not people, and their wording legitimately varies.
        if not subj or re.search(r"\d", subj):
            continue
        words = [w for w in re.findall(r"[^\W\d_][\w'.]*", subj) if len(w) >= 3
                 and fold(w) not in _NAME_STOP]
        if not words or not all(w[0].isupper() for w in words):
            continue
        toks = [t for t in re.findall(r"[a-z]+", fold(subj)) if len(t) >= 3 and t not in _NAME_STOP]
        if len(toks) < 2:
            continue
        other = re.findall(r"[a-z]+", fold(y))
        for tok in toks:
            if not any(fuzz.ratio(tok, o) >= 85 for o in other):
                return True
    return False


# Single-word subjects (2026-09-25): Kalshi "Who will host the 2028 Copa
# America? — USA" paired with Polymarket "Will Peru host the 2028 Copa
# America?" (208% "return"). Aliases stay narrow: "america" would match
# "Copa America".
_SUBJECT_ALIASES = {
    "usa": {"us", "u s", "united states", "usmnt", "uswnt"},
    "us": {"usa", "united states"},
    "uk": {"united kingdom", "britain", "british", "great britain"},
    "uae": {"united arab emirates"},
    "korea": {"south korea", "korea republic"},
}
_OUTCOME_WORDS = re.compile(r"(democrat|republican|gop|independent|yes$|no$|other|none|tie$|draw)")


def single_subject_mismatch(a, b) -> bool:
    """A one-word capitalised trailing subject ("— USA", "— Peru") must
    appear (fuzzily, or via _SUBJECT_ALIASES) in the other title."""
    for x, y in ((a, b), (b, a)):
        subj = _subject(x)
        if not subj or re.search(r"\d", subj) or not subj.strip()[:1].isupper():
            continue
        toks = [t for t in re.findall(r"[a-z]+", fold(subj)) if t not in _NAME_STOP]
        if len(toks) != 1 or _OUTCOME_WORDS.match(toks[0]):
            continue
        tok, yf = toks[0], fold(y)
        other = re.findall(r"[a-z]+", yf)
        if tok in other or any(fuzz.ratio(tok, o) >= 85 for o in other if len(o) >= 3):
            continue
        if any(re.search(rf"\b{re.escape(al)}\b", yf) for al in _SUBJECT_ALIASES.get(tok, ())):
            continue
        return True
    return False


# "X" vs "X State" (2026-12-28): Kalshi "Men's 2027 College Basketball
# Champion — Michigan" paired with Polymarket "Will Michigan State win the 2027
# NCAA Men's Basketball National Championship?" and showed 1.99% guaranteed.
# The subject check passed because "Michigan" appears inside "Michigan State",
# and both venues list both schools. Same for Ohio / Ohio State, Iowa / Iowa
# State, Penn / Penn State and the rest.
_STATE_TAIL = re.compile(r"\s+(?:state|st)\.?$")


def state_school_mismatch(a, b) -> bool:
    """A trailing subject "X" must not meet only "X State" in the other
    title, nor "X State" / "X St." only a bare "X"."""
    for x, y in ((a, b), (b, a)):
        subj = _subject(x)
        if not subj:
            continue
        s = fold(subj).strip()
        has_state = bool(_STATE_TAIL.search(s))
        base = _STATE_TAIL.sub("", s).strip()
        if len(base) < 3:
            continue
        hits = [bool(m.group(1)) for m in
                re.finditer(rf"\b{re.escape(base)}\b(\s+(?:state|st)\b)?", fold(y))]
        if hits and has_state not in hits:
            return True
    return False


def _times(title) -> int:
    """'3+ times' / '5 or more times' -> 3 / 5; 1 when no count is stated."""
    m = re.search(r"\b(\d+)\s*(?:\+|or more)\s*times\b", fold(title))
    return int(m.group(1)) if m else 1


def incompatibility(a, b, game_date_a=None, game_date_b=None) -> str | None:
    """First outcome field on which titles `a` and `b` disagree, else None."""
    # pandas hands missing dates over as NaN, which is truthy.
    game_date_a = game_date_a if isinstance(game_date_a, str) else None
    game_date_b = game_date_b if isinstance(game_date_b, str) else None
    pa, pb = position(a), position(b)
    if pa != pb and not ({pa, pb} <= {"win", None}):
        return f"position {pa} vs {pb}"
    if period(a) != period(b):
        return f"period {period(a)} vs {period(b)}"
    da, db = division(a), division(b)
    if da != db and da is not None and db is not None:
        return f"division {da} vs {db}"
    if (da is None) != (db is None) and "women" in (da, db):
        return f"division {da} vs {db}"
    ka, kb = stat_kind(a), stat_kind(b)
    if ka and kb and ka != kb:
        return f"stat {ka} vs {kb}"
    va, vb = mvp_scope(a), mvp_scope(b)
    if va and vb and va != vb:
        return f"MVP {va} vs {vb}"
    if _strikes_differ(a, b):
        return f"strike {strike(a)} vs {strike(b)}"
    ma, mb = metric_subject(a), metric_subject(b)
    if ma and mb and not (ma & mb):
        return f"metric subject {' '.join(sorted(ma))} vs {' '.join(sorted(mb))}"
    # Storm category ("any Category 5 hurricane in the US" vs "a hurricane
    # in Hawaii") — one-sided counts as a mismatch.
    ca, cb = _category(a), _category(b)
    if ca != cb:
        return f"category {ca} vs {cb}"
    # "Category 2 or above" (≥) vs "peak at Category 2" (exactly): Kalshi
    # 99.5¢ vs Polymarket 0.5¢ once Polo passed Cat 2. Equal only at the
    # top of a scale (Cat 5).
    ba, bb = _bound(a), _bound(b)
    if ba and bb and ba != bb and ca != "5":
        return f"bound {ba} vs {bb}"
    # Mention counts: Kalshi "What will Trump say? — ICE" (once) vs
    # Polymarket "Will Trump say 'ICE' 3+ times?" (2026-10-14). A missing
    # count means once.
    if _times(a) != _times(b):
        return f"count {_times(a)} vs {_times(b)} times"
    sa, sb = score(a), score(b)
    if (sa is None) != (sb is None):
        return "score vs non-score"
    if sa and not _scores_compatible(sa, sb):
        return "different exact score"
    ta, tb = teams(a), teams(b)
    if ta and tb:
        if not _teams_compatible(ta, tb):
            return "teams differ"
        if game_date_a and game_date_b and game_date_a != game_date_b:
            return f"game date {game_date_a} vs {game_date_b}"
    if day_scope(a) != day_scope(b):
        return "day vs window"
    if person_mismatch(a, b):
        return "person differs"
    if single_subject_mismatch(a, b):
        return "subject differs"
    if state_school_mismatch(a, b):
        return "X vs X State"
    oa, ob = soccer_outcome(a), soccer_outcome(b)
    if oa or ob:
        if not (oa and ob) or oa[0] != ob[0]:
            return f"soccer market kind {oa and oa[0]} vs {ob and ob[0]}"
        if oa[0] == "winner":
            if (oa[1] == "draw") != (ob[1] == "draw"):
                return "winner: draw vs a team"
            if oa[1] != "draw" and (_club_sim(oa[1], ob[1]) < (70, 0) or _initial_conflict(oa[1], ob[1])):
                return "winner: different team"
        elif oa[0] == "total" and oa[1] != ob[1]:
            return f"total line {oa[1]} vs {ob[1]}"
        elif oa[0] == "spread":
            if oa[2] != ob[2]:
                return f"spread line {oa[2]} vs {ob[2]}"
            if _club_sim(oa[1], ob[1]) < (70, 0) or _initial_conflict(oa[1], ob[1]):
                return "spread: different team"
    fa, fb = first_scorer(a), first_scorer(b)
    if (fa is None) != (fb is None):
        return "first-to-score vs other market"
    if fa and fb:
        if (fa[0] == "none") != (fb[0] == "none"):
            return "first scorer: neither vs a team"
        if fa[0] not in ("none", "?") and fb[0] not in ("none", "?") and fb[1]:
            if _club_sim(fa[0], fb[0]) <= _club_sim(fa[0], fb[1]):
                return "first scorer: different team"
    return None


# ── first team to score (2026-09-25) ──────────────────────────────────────
# Kalshi "Charlotte FC vs Chicago Fire: First Team to Score — Charlotte FC"
# paired with Polymarket "Chicago Fire FC to score first vs. Charlotte FC?"
# (the matcher's subject guard passed on the shared token "FC"), and with
# "...: Neither team to score first?" (the 0-0 outcome) at 50-74% "returns".

_FTS_RE = re.compile(r"first team to score|to score first|score first", re.IGNORECASE)
_NO_SCORER_RE = re.compile(r"\bneither\b|\bno goals?\b|\bno team\b", re.IGNORECASE)
# Suffix/filler words only. "city"/"united" stay: they are what tells
# Manchester City from Manchester United, NYCFC from the Red Bulls.
_CLUB_WORDS = {"fc", "sc", "cf", "afc", "cd", "ac", "club", "de", "la", "the", "fk", "sk", "bc"}
_CLUB_PREFIXES = {"hapoel", "maccabi", "beitar", "bnei", "ironi"}


def first_scorer(title):
    """None if not a first-to-score market; ('none', None) for the no-goal
    outcome; (subject, opponent) otherwise; ('?', None) if unparsed."""
    t = str(title or "")
    if not _FTS_RE.search(t):
        return None
    if _NO_SCORER_RE.search(t):
        return ("none", None)
    m = re.match(r"^\s*(?:will\s+)?(.+?)\s+score first\s+vs\.?\s+(.+?)\s*\??\s*$", t, re.IGNORECASE) \
        or re.match(r"^\s*(?:will\s+)?(.+?)\s+to score first\s+vs\.?\s+(.+?)\s*\??\s*$", t, re.IGNORECASE)
    if m:
        subj = re.sub(r"\s+to$", "", m.group(1).strip(), flags=re.IGNORECASE)
        return (subj, m.group(2))
    m = re.match(r"^\s*(.+?)\s+vs\.?\s+(.+?):.*first team to score.*?[—–-]\s*(.+?)\s*$", t, re.IGNORECASE)
    if m:
        home, away, subj = m.group(1), m.group(2), m.group(3)
        opp = away if _club_sim(subj, home) >= _club_sim(subj, away) else home
        return (subj, opp)
    return ("?", None)


def _club_norm(name):
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace(".", "")
    toks = [w for w in re.findall(r"[a-z0-9]+", s) if w not in _CLUB_WORDS]
    # Israeli club prefixes (2026-10-19): "Hapoel Acre" vs "Hapoel Holon BC"
    # scored 70.6 on the shared prefix alone. Dropped unless that's all.
    core = [w for w in toks if w not in _CLUB_PREFIXES]
    return " ".join(core or toks) or s


def _club_sim(x, y):
    """(token-set, plain) similarity; the plain ratio breaks token-set ties
    (derbies where one name's tokens are a subset of the other's)."""
    a, b = _club_norm(x), _club_norm(y)
    return (fuzz.token_set_ratio(a, b), fuzz.ratio(a, b))


_KALSHI_DATE = re.compile(r"-(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d{2})")
_MON_NUM = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def kalshi_game_date(ticker) -> str | None:
    """'KXMLBEXTRAS-26SEP252215LADSF-EXTRAS' -> '2026-09-25'."""
    m = _KALSHI_DATE.search(str(ticker or "").upper())
    if not m:
        return None
    return f"20{m.group(1)}-{_MON_NUM[m.group(2)]:02d}-{m.group(3)}"


def slug_game_date(slug) -> str | None:
    """'mlb-tor-bal-2026-09-22' -> '2026-09-22'."""
    m = re.search(r"(20\d\d-\d\d-\d\d)", str(slug or ""))
    return m.group(1) if m else None


# ── soccer winner / total / spread (2026-10-12) ───────────────────────────
# Kalshi "Wales vs Albania: Regulation Time Moneyline — Reg Time: Wales" /
# "— Reg Time: Tie" / "Total Goals — Reg Time: Over 2.5 goals scored" /
# "Spread — Reg Time: Wales wins by more than 1.5 goals" vs Polymarket
# "Will Wales win on 2026-10-13?" / "Will Wales vs. Albania end in a draw?" /
# "Wales vs. Albania: O/U 2.5" (Over = YES) / "Spread: Wales (-1.5)" (Wales
# covers = YES). Without this the gate passed a team vs the draw and
# mismatched lines (2.5 vs 3.5 goals, -1.5 vs -2.5).

_K_TOTAL = re.compile(r"[—–]\s*(?:reg(?:ulation)? time\s*:\s*)?over\s+(\d+(?:\.\d+)?)\s+goals?", re.IGNORECASE)
_P_TOTAL = re.compile(r":\s*o/u\s+(\d+(?:\.\d+)?)\s*$", re.IGNORECASE)
_K_SPREAD = re.compile(r"[—–]\s*(?:reg(?:ulation)? time\s*:\s*)?(.+?)\s+wins by more than\s+(\d+(?:\.\d+)?)\s+goals?", re.IGNORECASE)
_P_SPREAD = re.compile(r"^\s*spread:\s*(.+?)\s*\(-(\d+(?:\.\d+)?)\)\s*$", re.IGNORECASE)
_K_WINNER = re.compile(r"(?:moneyline|winner\??)\s*[—–]\s*(?:reg(?:ulation)? time\s*:\s*)?(.+?)\s*$", re.IGNORECASE)
_P_WIN = re.compile(r"^\s*will\s+(.+?)\s+win on\s+\d{4}-\d{2}-\d{2}\s*\??\s*$", re.IGNORECASE)
_P_DRAW = re.compile(r"\bend in a draw\b", re.IGNORECASE)


def soccer_outcome(title):
    """('winner', team|'draw') / ('total', line) / ('spread', team, line)
    for soccer fixture markets on either platform, else None."""
    t = str(title or "")
    m = _K_TOTAL.search(t) or _P_TOTAL.search(t)
    if m:
        return ("total", float(m.group(1)))
    m = _K_SPREAD.search(t) or _P_SPREAD.search(t)
    if m:
        return ("spread", m.group(1).strip(), float(m.group(2)))
    if _P_DRAW.search(t):
        return ("winner", "draw")
    m = _P_WIN.search(t)
    if m:
        return ("winner", m.group(1).strip())
    m = _K_WINNER.search(t)
    if m and " vs" in t.lower():
        who = m.group(1).strip()
        return ("winner", "draw" if who.lower() in ("tie", "draw") else who)
    # Kalshi league format "Sevilla vs Osasuna — Sevilla" / "— Tie": the
    # subject must be (almost exactly) one of the two sides, or Tie/Draw, so
    # "— Sevilla wins 2-1" or "— Both Teams To Score" don't qualify.
    m = _K_BARE_WIN.search(t)   # search: Kalshi MLB titles start "Game 2: ..."
    if m:
        home, away, who = m.group(1), m.group(2), m.group(3).strip()
        if who.lower() in ("tie", "draw"):
            return ("winner", "draw")
        if max(fuzz.ratio(_club_norm(who), _club_norm(home)), fuzz.ratio(_club_norm(who), _club_norm(away))) >= 85:
            return ("winner", who)
    return None


_K_BARE_WIN = re.compile(r"([^:—–]+?)\s+vs\.?\s+([^:—–]+?)\s*[—–]\s*(?:reg(?:ulation)? time\s*:\s*)?(.+?)\s*$", re.IGNORECASE)
