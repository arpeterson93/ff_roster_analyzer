"""Thin wrappers over nflreadpy: polars frames, team-abbrev normalization, and a
local file cache so repeated local runs don't re-download the 4 history seasons.

nflreadpy's own cache is in-memory only by default and does not persist across
process invocations, so it does not risk caching a stale 404 for the current
season across pipeline runs (see CURRENT_SEASON_TTL below for the local-cache
equivalent).
"""
from __future__ import annotations

import io
import os
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import nflreadpy as nfl
import polars as pl
import requests

CACHE_DIR = Path(".cache/nflverse")
# seconds; past seasons never change, cached forever. CI's "refresh" stage
# overrides this to 0 (NFLVERSE_CURRENT_SEASON_TTL=0) so a post-game refresh
# never serves a <=12h-old cached current-season parquet restored from the
# Actions cache - it always re-fetches, since the whole point of a refresh
# run is picking up data that's newer than what's on disk.
CURRENT_SEASON_TTL = int(os.environ.get("NFLVERSE_CURRENT_SEASON_TTL", 12 * 3600))

# Canonical NFL team abbreviations (nflverse's own convention) that everything
# in engine/ can rely on. Maps ESPN, FantasyPros, and DynastyProcess variants
# (plus a couple of legacy relocations that still appear in older data) to it.
_TEAM_ALIASES = {
    # ESPN
    "LAR": "LA",
    "WSH": "WAS",
    # ESPN's proTeam for a player with no NFL team (an unsigned free agent) is the literal string "None".
    "None": "FA",
    # FantasyPros
    "JAC": "JAX",
    # DynastyProcess (load_ff_playerids)
    "LVR": "LV",
    "GBP": "GB",
    "KCC": "KC",
    "NEP": "NE",
    "NOS": "NO",
    "SFO": "SF",
    "TBB": "TB",
    # legacy relocations
    "OAK": "LV",
    "SD": "LAC",
    "STL": "LA",
}


def normalize_team(abbr: str | None) -> str | None:
    if abbr is None:
        return None
    return _TEAM_ALIASES.get(abbr, abbr)


def _normalize_team_columns(df: pl.DataFrame, columns: list[str]) -> pl.DataFrame:
    exprs = [pl.col(col).replace(_TEAM_ALIASES).alias(col) for col in columns if col in df.columns]
    if not exprs:
        return df
    return df.with_columns(exprs)


def _cache_path(name: str, seasons: list[int]) -> Path:
    key = "-".join(str(s) for s in seasons)
    return CACHE_DIR / f"{name}_{key}.parquet"


def _is_current_season(seasons: list[int], current_season: int | None) -> bool:
    return current_season is not None and current_season in seasons


def _cached_load(name: str, seasons: list[int], loader, *, current_season: int | None, max_age: float | None = None) -> pl.DataFrame:
    """max_age (seconds) re-fetches a cached file older than that even for a completed season - for columns nflverse
    recomputes after the fact (nflfastR's fg_prob changed by up to 6 points between two cached copies of 2025)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _cache_path(name, seasons)
    fresh_for_current = _is_current_season(seasons, current_season)
    if path.exists():
        age = time.time() - path.stat().st_mtime
        if max_age is not None and age > max_age:
            pass  # too old for this caller - fall through to a re-fetch
        elif not fresh_for_current or age < CURRENT_SEASON_TTL:
            return pl.read_parquet(path)
    df = loader()
    df.write_parquet(path)
    return df


_SCHEDULES_CSV_URL = "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv"


def load_schedules(seasons: int | list[int]) -> pl.DataFrame:
    """nfl.load_schedules, with a CSV fallback. nflverse dropped schedules/games.parquet from its release (only
    games.csv remains), so nflreadpy 0.1.5 404s; the CSV has the same columns."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        return nfl.load_schedules(seasons_list)
    except ConnectionError:
        resp = requests.get(_SCHEDULES_CSV_URL, timeout=60)
        resp.raise_for_status()
        df = pl.read_csv(io.BytesIO(resp.content), null_values=["NA"], infer_schema_length=10000)
        return df.filter(pl.col("season").is_in(seasons_list))


def schedules(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    df = _cached_load(
        "schedules", seasons_list, lambda: load_schedules(seasons_list), current_season=current_season
    )
    return _normalize_team_columns(df, ["away_team", "home_team"])


def play_by_play(seasons: int | list[int], current_season: int | None = None, max_age_days: float | None = None) -> pl.DataFrame:
    """Play-by-play (nflfastR), for engine/play_log.py's per-play scoring
    breakdown - one row per play, not per player-week. Same graceful-empty-
    frame-on-failure behavior as player_stats below (a fresh current season
    before any real plays have happened yet shouldn't crash the pipeline)."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load(
            "pbp", seasons_list, lambda: nfl.load_pbp(seasons_list), current_season=current_season,
            max_age=max_age_days * 86400 if max_age_days is not None else None,
        )
    except ConnectionError:
        probe = _cached_load("pbp_schema_probe", [2023], lambda: nfl.load_pbp([2023]), current_season=None)
        return probe.clear()
    return _normalize_team_columns(df, ["posteam", "defteam", "home_team", "away_team"])


def non_offense_points(pbp: pl.DataFrame) -> dict[tuple[str, str], float]:
    """(game_id, team) -> points that team scored without its offense AND that ESPN leaves out of
    the other defense's points allowed: defensive TDs (interception / fumble / blocked-kick
    returns) with their extra point / 2-pointer, safeties, and defensive 2-point returns.

    Kickoff and punt RETURN touchdowns (and their tries) are deliberately NOT here: ESPN charges
    them to the defense that was on the field as points allowed (e.g. a 95-yard kickoff return
    TD plus the PAT is 7 against the kicking team's D/ST)."""
    out: dict[tuple[str, str], float] = {}
    if pbp.height == 0:
        return out

    def add(game_id, team, pts):
        if team:
            out[(game_id, team)] = out.get((game_id, team), 0.0) + pts

    cols = set(pbp.columns)
    for g in pbp.sort("play_id").partition_by("game_id", maintain_order=True):
        rows = g.to_dicts()
        game_id = rows[0]["game_id"]
        for i, r in enumerate(rows):
            is_return_td = r.get("play_type") == "kickoff" or (r.get("play_type") == "punt" and r.get("punt_blocked") != 1)
            if r.get("touchdown") == 1 and r.get("td_team") and not is_return_td and (r.get("td_team") != r.get("posteam") or r.get("own_kickoff_recovery_td") == 1):
                team = r["td_team"]
                pts = 6.0
                for nxt in rows[i + 1:i + 4]:  # the try is the next scrimmage-type play
                    if nxt.get("extra_point_attempt") == 1 or nxt.get("two_point_attempt") == 1:
                        if nxt.get("extra_point_result") == "good":
                            pts += 1
                        elif nxt.get("two_point_conv_result") == "success":
                            pts += 2
                        break
                add(game_id, team, pts)
            if r.get("safety") == 1:
                add(game_id, r.get("defteam"), 2.0)
            if "defensive_two_point_conv" in cols and r.get("defensive_two_point_conv") == 1:
                add(game_id, r.get("defteam"), 2.0)
    return out


def ff_opportunity_weekly(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    """Weekly expected-fantasy-points components (ffverse/ffopportunity's
    xgboost model: completions/yards/TDs/INTs/first-downs an AVERAGE player
    would be expected to produce given this player's exact same volume of
    opportunity - targets, air yards, carries, down/distance/field position
    on each of their real plays). One row per player-week. Same graceful-
    empty-frame-on-failure behavior as player_stats above. See
    engine/expected_points.py for how this gets turned into league-scored
    xFPTS - deliberately NOT this frame's own pre-baked `*_fantasy_points_exp`
    columns, which assume one fixed generic scoring format."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load(
            "ff_opportunity_weekly",
            seasons_list,
            lambda: nfl.load_ff_opportunity(seasons_list, stat_type="weekly"),
            current_season=current_season,
        )
    except ConnectionError:
        probe = _cached_load(
            "ff_opportunity_weekly_schema_probe",
            [2023],
            lambda: nfl.load_ff_opportunity([2023], stat_type="weekly"),
            current_season=None,
        )
        return probe.clear()
    return _normalize_team_columns(df, ["posteam"])


def ff_opportunity_pbp(
    seasons: int | list[int], stat_type: str, current_season: int | None = None
) -> pl.DataFrame:
    """Play-by-play version of ff_opportunity_weekly - one row per
    (game_id, play_id) per passer/receiver (stat_type="pbp_pass") or rusher
    (stat_type="pbp_rush"), joinable against ingest.nfl_data.play_by_play on
    (game_id, play_id) - confirmed 100% join coverage for 2025. Powers the
    Player Modal Game Log's per-play expected-points visual (see
    engine/xfp_play_log.py)."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    cache_name = f"ff_opportunity_{stat_type}"
    try:
        df = _cached_load(
            cache_name,
            seasons_list,
            lambda: nfl.load_ff_opportunity(seasons_list, stat_type=stat_type),
            current_season=current_season,
        )
    except ConnectionError:
        probe = _cached_load(
            f"{cache_name}_schema_probe",
            [2023],
            lambda: nfl.load_ff_opportunity([2023], stat_type=stat_type),
            current_season=None,
        )
        return probe.clear()
    return _normalize_team_columns(df, ["posteam"])


def player_stats(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    """Weekly per-player stats. Returns an empty frame with the expected columns
    if the season's file does not exist yet (e.g. the current season before
    week 1 completes)."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load(
            "player_stats",
            seasons_list,
            lambda: nfl.load_player_stats(seasons_list),
            current_season=current_season,
        )
    except ConnectionError:
        # Load a season with data purely to steal its schema (columns/dtypes),
        # then return an empty frame with the same shape.
        probe = _cached_load(
            "player_stats_schema_probe",
            [2023],
            lambda: nfl.load_player_stats([2023]),
            current_season=None,
        )
        return probe.clear()
    return _normalize_team_columns(df, ["team", "opponent_team"])


def team_stats(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load(
            "team_stats", seasons_list, lambda: nfl.load_team_stats(seasons_list), current_season=current_season
        )
    except ConnectionError:
        probe = _cached_load(
            "team_stats_schema_probe",
            [2023],
            lambda: nfl.load_team_stats([2023]),
            current_season=None,
        )
        return probe.clear()
    return _normalize_team_columns(df, ["team", "opponent_team"])


def snap_counts(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    """Weekly per-player offense/defense/special-teams snap counts (offense_pct
    etc.) - used for the FAAB bid estimator's usage-trend features (see
    engine/faab_estimate.py), joined by pfr_player_id (NOT name - see
    tools/faab_history/build_training_table.py's notes on that)."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load(
            "snap_counts", seasons_list, lambda: nfl.load_snap_counts(seasons_list), current_season=current_season
        )
    except ConnectionError:
        probe = _cached_load(
            "snap_counts_schema_probe", [2023], lambda: nfl.load_snap_counts([2023]), current_season=None
        )
        return probe.clear()
    return _normalize_team_columns(df, ["team", "opponent"])


def injuries(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    """Weekly per-player injury PRACTICE-REPORT status (report_status -
    Questionable/Doubtful/Out etc.) - day-to-day game-status uncertainty
    leading up to a game, NOT the same thing as a player already on
    injured reserve and not practicing at all (see rosters_weekly below,
    and tools/faab_history/build_training_table.py's own notes on why
    both sources are needed together - a real, weeks-long IR stint can
    have zero rows here for most of its duration)."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load("injuries", seasons_list, lambda: nfl.load_injuries(seasons_list), current_season=current_season)
    except ConnectionError:
        probe = _cached_load("injuries_schema_probe", [2023], lambda: nfl.load_injuries([2023]), current_season=None)
        return probe.clear()
    return _normalize_team_columns(df, ["team"])


def rosters_weekly(seasons: int | list[int], current_season: int | None = None) -> pl.DataFrame:
    """Weekly per-player roster status (status: ACT/RES/INA/CUT/etc.) - RES
    (Reserve/Injured, PUP, NFI) is what actually catches a player on
    injured reserve WEEK BY WEEK, unlike the injuries() practice report
    above, which only tracks pre-game status uncertainty and can miss a
    real, sustained IR absence almost entirely (confirmed live 2026-09-16:
    a real ~10-week 2024 IR stint had zero injuries() rows for 8 of those
    10 weeks, while this status showed RES correctly the whole time)."""
    seasons_list = [seasons] if isinstance(seasons, int) else list(seasons)
    try:
        df = _cached_load(
            "rosters_weekly", seasons_list, lambda: nfl.load_rosters_weekly(seasons_list), current_season=current_season
        )
    except ConnectionError:
        probe = _cached_load(
            "rosters_weekly_schema_probe", [2023], lambda: nfl.load_rosters_weekly([2023]), current_season=None
        )
        return probe.clear()
    return _normalize_team_columns(df, ["team"])


_FETCH_ATTEMPTS = 4
_FETCH_BASE_DELAY = 3.0  # seconds; doubles each retry (3, 6, 12)


def _load_reference(path: Path, loader) -> pl.DataFrame:
    """A reference table that barely changes (player ids / bios), cached in `path`. With the TTL at 0 (CI) it is
    re-downloaded every run, so one GitHub 503 ("Backend.max_conn reached") used to kill the whole run. Retry with
    backoff; if every attempt fails, fall back to a cached copy of any age, and only raise when there is none."""
    if path.exists() and (time.time() - path.stat().st_mtime) < CURRENT_SEASON_TTL:
        return pl.read_parquet(path)
    last: Exception | None = None
    for attempt in range(_FETCH_ATTEMPTS):
        try:
            df = loader()
            df.write_parquet(path)
            return df
        except (ConnectionError, requests.RequestException) as exc:
            last = exc
            if attempt < _FETCH_ATTEMPTS - 1:
                time.sleep(_FETCH_BASE_DELAY * 2**attempt)
    if path.exists():
        print(f"warning: could not refresh {path.name} ({last}); using the cached copy")
        return pl.read_parquet(path)
    raise last


def playerids() -> pl.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df = _load_reference(CACHE_DIR / "playerids.parquet", lambda: nfl.load_ff_playerids())
    return _normalize_team_columns(df, ["team"])


def players() -> pl.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df = _load_reference(CACHE_DIR / "players.parquet", lambda: nfl.load_players())
    return _normalize_team_columns(df, ["team"] if "team" in df.columns else [])


def game_scores(schedules_df: pl.DataFrame, season: int) -> dict[str, dict[str, float]]:
    """{game_id: {team: points_scored}} for a REG season, from load_schedules."""
    rows = schedules_df.filter((pl.col("season") == season) & (pl.col("game_type") == "REG"))
    scores: dict[str, dict[str, float]] = {}
    for row in rows.iter_rows(named=True):
        if row["home_score"] is None or row["away_score"] is None:
            continue
        scores[row["game_id"]] = {row["home_team"]: row["home_score"], row["away_team"]: row["away_score"]}
    return scores


def home_away_from_schedule(schedules_df: pl.DataFrame, season: int) -> dict[tuple[str, int], bool]:
    """{(team, week): True if that team is home that week}, REG season only."""
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")
    is_home: dict[tuple[str, int], bool] = {}
    for row in reg.iter_rows(named=True):
        is_home[(row["home_team"], row["week"])] = True
        is_home[(row["away_team"], row["week"])] = False
    return is_home


EASTERN = ZoneInfo("America/New_York")
_UTC = ZoneInfo("UTC")


def kickoff_utc_from_schedule(schedules_df: pl.DataFrame, season: int) -> dict[tuple[str, int], str | None]:
    """{(team, week): kickoff time as an ISO-8601 UTC timestamp ("...Z")},
    REG season only. nflverse reports `gameday`/`gametime` in US Eastern time
    (verified against known kickoff slots) - converted here via
    America/New_York (so DST is handled automatically for the Nov/Dec
    EST games) rather than left for the frontend to guess a source zone.
    The frontend then renders this in each *viewer's own* local time zone via
    plain `new Date(iso)` - no timezone math needed there."""
    reg = schedules_df.filter((pl.col("season") == season) & (pl.col("game_type") == "REG"))
    kickoff: dict[tuple[str, int], str | None] = {}
    for row in reg.iter_rows(named=True):
        gameday, gametime = row.get("gameday"), row.get("gametime")
        if not gameday or not gametime:
            continue
        try:
            local_dt = datetime.strptime(f"{gameday} {gametime}", "%Y-%m-%d %H:%M").replace(tzinfo=EASTERN)
        except ValueError:
            continue
        iso = local_dt.astimezone(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        kickoff[(row["home_team"], row["week"])] = iso
        kickoff[(row["away_team"], row["week"])] = iso
    return kickoff


def game_context_from_schedule(schedules_df: pl.DataFrame, season: int) -> dict[tuple[str, int], dict]:
    """{(team, week): {"implied_total", "opponent_implied_total", "neutral_site",
    "roof", "stadium_id", "stadium"}}, REG season only.

    implied_total/opponent_implied_total come from nflverse's own spread_line/
    total_line - live-verified against ESPN's own odds for the same games:
    nflverse's spread_line is POSITIVE when the HOME team is favored (e.g.
    Bengals -3.5 at home shows spread_line=3.5), the OPPOSITE sign convention
    from a bettor-facing "team -3.5" line, so:
        home_implied = (total_line + spread_line) / 2
        away_implied = (total_line - spread_line) / 2
    Both are None until the book has posted lines for that week (usually
    within a few days of kickoff, not the whole season up front).

    stadium_id/stadium/roof are the REAL per-game venue (not each team's own
    usual home venue) - this is what makes a neutral-site game (location ==
    "Neutral", e.g. a London/Mexico City/Melbourne game) resolve correctly
    without any special-casing: the row's own venue for that week is already
    wherever the game actually is."""
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")
    ctx: dict[tuple[str, int], dict] = {}
    for row in reg.iter_rows(named=True):
        total, spread = row.get("total_line"), row.get("spread_line")
        if total is not None and spread is not None:
            home_total, away_total = (total + spread) / 2, (total - spread) / 2
        else:
            home_total = away_total = None
        shared = {
            "neutral_site": row.get("location") == "Neutral",
            "roof": row.get("roof"),
            "stadium_id": row.get("stadium_id"),
            "stadium": row.get("stadium"),
        }
        ctx[(row["home_team"], row["week"])] = {**shared, "implied_total": home_total, "opponent_implied_total": away_total}
        ctx[(row["away_team"], row["week"])] = {**shared, "implied_total": away_total, "opponent_implied_total": home_total}
    return ctx


def nfl_week_context(
    season: int, schedules_df: pl.DataFrame
) -> tuple[int, dict[str, int], dict[tuple[str, int], str | None]]:
    """Derive (weeks_played, bye_weeks, opponent) from a REG-season schedule frame.

    weeks_played = highest week with both scores present (0 if none yet).
    bye_weeks[team] = the one week that team has no game in the REG schedule.
    opponent[(team, week)] = opposing team, or None if that team is on bye.
    """
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")

    played = reg.filter(pl.col("away_score").is_not_null() & pl.col("home_score").is_not_null())
    weeks_played = int(played["week"].max()) if played.height else 0

    all_weeks = sorted(reg["week"].unique().to_list())
    teams = sorted(set(reg["away_team"].to_list()) | set(reg["home_team"].to_list()))

    opponent: dict[tuple[str, int], str | None] = {}
    team_weeks: dict[str, set[int]] = {t: set() for t in teams}
    for row in reg.iter_rows(named=True):
        opponent[(row["away_team"], row["week"])] = row["home_team"]
        opponent[(row["home_team"], row["week"])] = row["away_team"]
        team_weeks[row["away_team"]].add(row["week"])
        team_weeks[row["home_team"]].add(row["week"])

    bye_weeks: dict[str, int] = {}
    for team in teams:
        missing = [w for w in all_weeks if w not in team_weeks[team]]
        if missing:
            bye_weeks[team] = missing[0]
        for w in all_weeks:
            opponent.setdefault((team, w), None if w == bye_weeks.get(team) else opponent.get((team, w)))

    return weeks_played, bye_weeks, opponent


def game_final_by_team_week(schedules_df: pl.DataFrame, season: int) -> dict[tuple[str, int], bool]:
    """{(team, week): True} for both teams of every REG game with both scores
    present - the per-game (not per-week) completion signal. nfl_week_context's
    weeks_played flips the moment ANY game in a week is final, which lets a
    single Thursday game contaminate every OTHER team's week-W numbers with a
    same-week 0.0 (their game hasn't kicked off yet); this gives each team's
    own game-completion state instead, so a team-week only ever counts once
    that specific game has a final score."""
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")
    result: dict[tuple[str, int], bool] = {}
    for row in reg.iter_rows(named=True):
        if row["home_score"] is None or row["away_score"] is None:
            continue
        result[(row["home_team"], row["week"])] = True
        result[(row["away_team"], row["week"])] = True
    return result


def weeks_complete(schedules_df: pl.DataFrame, season: int) -> int:
    """Largest W such that every REG game in weeks 1..W has a final score (0
    if none) - unlike weeks_played (nfl_week_context), which flips as soon as
    ANY game in a week is final, this is the "a whole week's worth of new
    data actually exists" signal used for blend weights (curve blending,
    matchup-index prior-season blend) so one early game doesn't get treated
    as a full week of current-season signal."""
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")
    if reg.height == 0:
        return 0
    all_weeks = sorted(reg["week"].unique().to_list())
    result = 0
    for w in all_weeks:
        week_rows = reg.filter(pl.col("week") == w)
        if week_rows.filter(pl.col("home_score").is_null() | pl.col("away_score").is_null()).height > 0:
            break
        result = w
    return result


def week_for_date(target: date, schedules_df: pl.DataFrame, season: int) -> int | None:
    """Which REG-season week a calendar date falls in, by each week's
    earliest game day (weeks run roughly Thu/Sun-Mon; a week's games start
    on that earliest day and run until the next week's earliest day).
    Used to turn an external "expected date" (e.g. an injury return
    estimate) into a week number. None if `target` is before the season's
    first game."""
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")
    week_start: dict[int, date] = {}
    for row in reg.iter_rows(named=True):
        gameday = row.get("gameday")
        if not gameday:
            continue
        d = date.fromisoformat(gameday)
        w = row["week"]
        if w not in week_start or d < week_start[w]:
            week_start[w] = d

    result = None
    for w, start in sorted(week_start.items()):
        if start <= target:
            result = w
        else:
            break
    return result


def week_for_kickoff(target: datetime, schedules_df: pl.DataFrame, season: int) -> int | None:
    """Which REG-season week has actually KICKED OFF as of `target` (a
    timezone-aware instant), by each week's earliest real kickoff moment -
    not just whether the calendar date has reached that week's first game
    DAY (see week_for_date above, which is date-only and can be hours off
    from the real kickoff time, e.g. a Thursday game that doesn't start
    until 8:15pm ET). Used by engine/pipeline.py's _faab_week_override to
    decide whether the current week has genuinely started yet. None if
    `target` is before the season's first kickoff."""
    reg = schedules_df.filter(pl.col("season") == season, pl.col("game_type") == "REG")
    week_start: dict[int, datetime] = {}
    for row in reg.iter_rows(named=True):
        gameday, gametime = row.get("gameday"), row.get("gametime")
        if not gameday or not gametime:
            continue
        try:
            local_dt = datetime.strptime(f"{gameday} {gametime}", "%Y-%m-%d %H:%M").replace(tzinfo=EASTERN)
        except ValueError:
            continue
        kickoff = local_dt.astimezone(_UTC)
        w = row["week"]
        if w not in week_start or kickoff < week_start[w]:
            week_start[w] = kickoff

    result = None
    for w, start in sorted(week_start.items()):
        if start <= target:
            result = w
        else:
            break
    return result
