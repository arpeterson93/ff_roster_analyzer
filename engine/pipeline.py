"""Orchestrates ingestion + engine computation per configured league and
writes docs/data/<slug>/*.json plus the top-level docs/data/leagues.json."""
from __future__ import annotations

import argparse
import bisect
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import resource  # POSIX only (fine on the CI's ubuntu-latest runner) - absent on Windows
except ImportError:
    resource = None

import polars as pl

from engine.curve import Curve, blend_current, build_curve, build_dst_curve, load_outcome_sd
from engine.expected_points import weekly_xfp_points
from engine.kicker_xpts import kicker_weekly_xpts, team_weekly_kicker_xpts
from engine.faab_estimate import (
    INJURY_FLAG_STATUSES,
    POOLED_TRAINING_TABLE_PATH,
    TEAMMATE_INJURY_FLAG_STATUSES,
    FaabModel,
    build_gsis_to_pfr_map,
    build_injury_indices,
    build_snap_counts_index,
    build_snap_pct_index,
    build_stats_index,
    is_faab_relevant,
    recent_air_yard_share,
    recent_carry_share,
    recent_snap_pct,
    recent_target_share,
    team_position_totals,
    team_snap_totals,
)
from engine.matchups import (
    allowed_by_team_week_pos,
    compute_matchup_index,
    compute_schedule_strength,
    dst_points_by_team_week_pos,
    expected_points_by_team_week_pos,
    opponent_avg_excl_by_team,
    points_by_team_week_pos,
    team_weeks_from_opponent,
)
from engine.play_log import (
    build_game_play_index, game_durations_by_game_id, incomplete_targets_for_player,
    scoring_plays_for_player, scoring_time_index, zero_point_plays_for_player,
)
from engine.points_against import dst_points_against_detail, points_against_detail, with_kick_attempts, with_remaining_schedule
from engine.scoring import ScoringRules, espn_points_allowed, register_non_offense_points
from engine import odds_history, standings_stage
from engine.faab_league import build_faab_league, processed_weeks_of, snapshot_entries, update_estimate_log
from engine.history import load_and_build as load_history
from engine.xfp_play_log import expected_plays_for_player
from engine.team_strength import (
    PlayerCtx,
    fa_pool_value,
    lineup_total,
    optimal_lineup_for_week,
    optimal_lineup_for_week_with_bye_fill,
    pickups,
    position_strength,
    position_value_by_player,
    rank_and_compare,
    slot_strength,
    trade_targets,
)
from engine.valuation import project_player
from ingest import ids as ids_mod
from ingest import nfl_data as nd
from ingest import rankings as rk
from ingest.base import sort_slot_instances
from ingest.config import load_all_league_configs
from ingest.espn_client import EspnClient
from ingest.espn_scoreboard import fetch_remaining_game_fraction
from ingest.settings_sheet import SettingsSheetError, apply_remote_settings, fetch_remote_settings
from ingest.sleeper_client import get_future_sleeper_projections
from ingest.weather import fetch_game_weather
from tools import nflverse_freshness

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

_last_checkpoint = {"t": None}


def _log_checkpoint(label: str) -> None:
    """Temporary diagnostic (see the conversation this was added from -
    three consecutive CI runs died with 'the runner has received a shutdown
    signal' partway through this same stretch of nflverse stats/curve
    loading, no traceback, on a public repo with no minutes cap and no
    reported GitHub incident - the leading theory is memory growth as the
    season's stat volume accumulates week over week). Logs elapsed time
    since the last checkpoint and current process RSS (ru_maxrss is
    peak-so-far, not instantaneous, but that's exactly what matters for
    spotting an OOM trend) so a future runner kill leaves a last-known
    checkpoint + memory trajectory in the log instead of just silence.
    Safe to delete once the cause is confirmed."""
    now = time.perf_counter()
    elapsed = f"{now - _last_checkpoint['t']:.1f}s" if _last_checkpoint["t"] is not None else "n/a"
    _last_checkpoint["t"] = now
    if resource is not None:
        # ru_maxrss is KB on Linux, bytes on macOS - CI is ubuntu-latest, so KB.
        rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        logger.info("checkpoint[%s]: +%s since last, peak RSS %.0f MB", label, elapsed, rss_mb)
    else:
        logger.info("checkpoint[%s]: +%s since last (RSS unavailable on this platform)", label, elapsed)


_IR_SLOTS = {"IR"}

# ESPN's raw box-score lineupSlot strings -> the same base labels
# engine/lineup.py's display_label uses for computed-lineup slot keys, so a
# real past-week ESPN slot and a computed-optimal slot instance line up under
# one label space in the frontend (mirrors docs/js/schedule.js's slotBase).
_PAST_LINEUP_SLOT_BASE = {"D/ST": "DST", "RB/WR/TE": "FLEX", "RB/WR": "FLEX", "WR/TE": "FLEX", "TQB": "QB"}
_PAST_LINEUP_BENCH_SLOTS = {"BE", "IR", "", None}

# Raw actual stat lines for the player-detail modal's game log (position-aware
# columns are a frontend concern - this just exposes everything relevant).
_OFFENSE_STAT_FIELDS = [
    "completions", "attempts", "passing_yards", "passing_tds", "passing_interceptions",
    "carries", "rushing_yards", "rushing_tds",
    "receptions", "targets", "receiving_yards", "receiving_tds",
    "fumbles_lost_total", "special_teams_tds",
    "fg_made_0_19", "fg_made_20_29", "fg_made_30_39", "fg_made_40_49", "fg_made_50_59", "fg_made_60_", "pat_made",
    # Attempts per distance (made + missed) and PAT attempts, for the
    # "made/att" kicker columns - see engine/points_against.py's
    # with_kick_attempts. fg_att_* are derived in _actual_stats_row, not raw
    # nflverse columns.
    "fg_att_0_19", "fg_att_20_29", "fg_att_30_39", "fg_att_40_49", "fg_att_50_59", "fg_att_60_", "pat_att",
]
_DST_STAT_FIELDS = [
    "def_sacks", "def_interceptions", "fumble_recovery_opp", "def_tds", "def_safeties", "special_teams_tds",
    "points_allowed", "blocked_kicks",
]

# nflverse's player_stats only includes a row for a player who recorded at
# least one offensive stat that week - a player who was active but drew zero
# targets/carries/etc. (e.g. Mike Gesicki, 2026 wk2: active, zero targets)
# has NO row at all, indistinguishable from a bye/inactive/practice-squad
# week unless cross-checked against his own roster status. "ACT" on
# nflverse's weekly roster status is the closest available signal for
# "should count as a real 0", not "didn't play" - see _actual_weekly_stats.
ACTIVE_ROSTER_STATUS = "ACT"


def _actual_stats_row(row: dict, fields: list[str]) -> dict:
    row = with_kick_attempts(row)
    stats = {f: row.get(f) for f in fields}
    stats["two_pt_conversions"] = (
        (row.get("passing_2pt_conversions") or 0)
        + (row.get("rushing_2pt_conversions") or 0)
        + (row.get("receiving_2pt_conversions") or 0)
    )
    return stats


# nflfastR recomputes fg_prob after the fact, so the kicker xFP code re-fetches a cached play-by-play file older than this.
_KICK_PBP_MAX_AGE_DAYS = 30


def _fa_not_yet_started(nfl_team, week, kickoff, game_final, now_iso) -> bool:
    """Can a free agent on this NFL team still be added for `week`? Not once his game has kicked off or
    finished (a locked player isn't an option). An unknown team/kickoff is allowed (his projection is
    already 0 for a bye or no team, so he can't be picked anyway)."""
    if nfl_team is None:
        return True
    if game_final.get((nfl_team, week), False):
        return False
    kick = kickoff.get((nfl_team, week))
    return kick is None or kick > now_iso


def _actual_weekly_stats(
    position, nfl_team, pid, week, game_final, offense_lookup, dst_lookup, active_lookup, opponent, player_rules,
    ff_opp_lookup=None, k_xpts_lookup=None,
):
    """Real (not projected) stat line + points for one already-played week -
    powers both the Game Log and every FAAB "prior week"/season-average
    feature (see run_league's own weekly[] comment). None means a genuinely
    missing week (future, bye, inactive, practice squad, or - the TNF bug
    this per-game `game_final` check fixes - a game that just hasn't kicked
    off yet even though another game that week is already final); a played
    week with zero recorded production is a real 0, not None - see
    active_lookup.

    `xfp_points` (expected fantasy points, see engine/expected_points.py) is
    a sibling of `points` throughout: None wherever there is no model at
    all (DST; kickers come from engine/kicker_xpts.py) or simply has
    no row for this player-week, never 0.0 standing in for "no model"."""
    if not game_final.get((nfl_team, week), False):
        return None
    if position == "DST":
        row = dst_lookup.get((nfl_team, week))
        if not row:
            return None
        stats = _actual_stats_row(row, _DST_STAT_FIELDS)
        stats["xpr"] = None  # not available from nflverse - see engine/points_against.py
        return {"stats": stats, "points": row["_points"], "xfp_points": None}
    row = offense_lookup.get((pid, week))
    ff_opp_row = (ff_opp_lookup or {}).get((pid, week))
    xfp_points = weekly_xfp_points(ff_opp_row, player_rules) if ff_opp_row else None
    if position == "K" and k_xpts_lookup is not None:
        # Kickers: expected points from their kicks' make probabilities (engine/kicker_xpts.py); a played week with no
        # attempts is a real 0.
        xfp_points = k_xpts_lookup.get((pid, week), 0.0)
    if row:
        return {
            "stats": _actual_stats_row(row, _OFFENSE_STAT_FIELDS), "points": player_rules.points_for_row(row),
            "xfp_points": xfp_points,
        }
    if opponent.get((nfl_team, week)) is not None and (pid, week) in active_lookup:
        # Active roster status, team actually played that week (not a bye),
        # but no player_stats row at all - a real 0 (e.g. zero targets), not
        # a missing week the way a bye/inactive/practice-squad week
        # legitimately is.
        zero_row = {f: 0 for f in _OFFENSE_STAT_FIELDS}
        return {
            "stats": _actual_stats_row(zero_row, _OFFENSE_STAT_FIELDS), "points": 0.0, "xfp_points": xfp_points,
        }
    return None


def _id_lookup(ranks_df, id_map: ids_mod.IdMap) -> dict[str, dict]:
    """canonical id -> FantasyPros ranking row, for either the ROS or weekly frame."""
    lookup = {}
    for row in ranks_df.iter_rows(named=True):
        res = id_map.resolve(fp_id=row.get("fp_id"), name=row["name"], pos=row["pos"], team=row.get("team"))
        lookup[res.id] = row
    return lookup


def _prior_ros_pos_rank_snapshot(prior_players: list[dict] | None) -> dict[str, float]:
    """id -> ros_pos_rank_snapshot from the PREVIOUS run's own players.json
    (already sitting in docs/data before this run overwrites it - see
    main()), for _resolve_ros_pos_rank_snapshot below to carry forward. Only
    non-null entries - a player who's never had a real ROS rank has nothing
    to carry forward."""
    if not prior_players:
        return {}
    return {p["id"]: p["ros_pos_rank_snapshot"] for p in prior_players if p.get("ros_pos_rank_snapshot") is not None}


def _resolve_ros_pos_rank_snapshot(ros_pos_rank: float | None, prior_snapshot: float | None) -> float | None:
    """This player's CURRENT ros_pos_rank if FantasyPros still ranks him,
    else whatever the last run that DID see a real rank for him recorded -
    sticky across runs via _prior_ros_pos_rank_snapshot above, so it survives
    any number of consecutive runs where he's absent from the live feed, not
    just one. Exists because FantasyPros drops a player from ROS rankings
    entirely the moment a season-ending injury lands - exactly when
    _compute_faab_estimates' teammate-relevance check needs to know he WAS a
    real starter, not that he's suddenly unranked. See the conversation this
    was built from (De'Von Achane going to IR mid-week-3, dropping him out
    of the ROS rankings feed and silently killing Ollie Gordon II's
    teammate_position_injury_flag)."""
    return ros_pos_rank if ros_pos_rank is not None else prior_snapshot


def _price_comps_are_single_observation(comps: list[dict]) -> bool:
    """True when every price comp shown - however many rows the k-NN
    returned - collectively traces back to just ONE distinct real (league,
    season, week, player) bid, via each comp's own bid_distribution (see
    engine.faab_estimate._price_comp_bid_distribution - every pooled
    league's own real winning price for that comp's same real-world
    event). Catches both the single-neighbor fallback (one comp, one
    league) AND a subtler case: several comp ROWS that are all actually
    the same underlying (league, player, week) observation surfacing
    more than once. False for a genuinely empty comps list -
    below_relevance_threshold/the unranked gate above already cover that,
    nothing here to flag - or when at least 2 distinct real observations
    back it."""
    distinct = {
        (bd.get("source_league_id"), c["season"], c["week"], c["name"])
        for c in comps
        for bd in c.get("bid_distribution", [])
    }
    return len(distinct) == 1


def _positional_ranks_from_overall(players: list[dict]) -> None:
    """Recomputes each player's ros_pos_rank IN PLACE, from where they land
    among same-position players within ros_overall_rank's own order - not
    fetch_ros's independent per-position page (ros-<format>-<pos>.php),
    which draws its own separate expert-vote consensus and doesn't have to
    (and often doesn't) nest into the same order as the combined overall
    page. Rankings' primary "Rank" column already shows ros_overall_rank -
    the positional figure shown beside it should be consistent with THAT
    ordering, not silently sourced from a different one.

    A player absent from the overall list (outside FantasyPros' own cutoff
    there) keeps whatever ros_pos_rank fetch_ros already gave them from
    their own position's page - the two lists don't cover equal depth, and
    losing a positional rank entirely for everyone outside the overall
    Top-N would be a worse regression than leaving them with a figure from
    a slightly different consensus."""
    by_position: dict[str, list[dict]] = {}
    for p in players:
        if p.get("ros_overall_rank") is not None:
            by_position.setdefault(p["position"], []).append(p)
    for plist in by_position.values():
        plist.sort(key=lambda p: p["ros_overall_rank"])
        for i, p in enumerate(plist, start=1):
            p["ros_pos_rank"] = i


def annotate_missed_games(players_out: list[dict], injury_by_player_week: dict, weeks_complete: int) -> None:
    """Marks each COMPLETED week a player's team played but he has no stat row for
    (`weekly[i]["missed"] = True`) - injured, inactive, or not on the team yet - so
    the player modal's Game Log shows an empty row for it instead of silently
    skipping the week. `missed_status` carries nflverse's injury-report status for
    that week (Out / Doubtful / Reserve ...) when there is one; without it the modal
    labels the row DNP. A bye week has no opponent and is left unmarked (the modal
    renders it as BYE)."""
    for p in players_out:
        for w in p.get("weekly", []):
            if w["week"] > weeks_complete or w.get("actual") or not w.get("opponent"):
                continue
            w["missed"] = True
            status = injury_by_player_week.get((p["id"], w["week"]))
            if status:
                w["missed_status"] = status


def _faab_week_override(current_week: int, week_started: int | None) -> int:
    """FAAB gets its OWN week number, one ahead of ESPN's real current_week -
    but ONLY once current_week's own games have actually KICKED OFF (the
    earliest real kickoff instant that week - see ingest/nfl_data.py's
    week_for_kickoff - not ESPN's scoringPeriodId, which doesn't flip until
    the whole week is over). Deliberately NOT current_week + 1 unconditionally:
    once ESPN's own current_week catches up to what this already bumped to,
    it correctly stops advancing further until THAT week's games start in
    turn. State machine: current_week=1 mid-week -> returns 2; ESPN then
    flips to 2 before week 2's games start -> still returns 2 (week_started
    is still 1, not yet equal to current_week); week 2's games start ->
    returns 3. Deliberately scoped to the FAAB estimate call only -
    current_week itself, and everything derived from it (Rankings, Start/
    Sit's default week, projections), stays on ESPN's real value untouched."""
    return current_week + 1 if week_started == current_week else current_week


_FAAB_HISTORY_DIR = Path(__file__).resolve().parent.parent / "tools" / "faab_history"


def _compute_faab_league(
    cfg: dict, client: EspnClient, players_out: list[dict], season: int, current_week: int,
    faab_estimates: dict | None = None, prior_estimate_log: dict | None = None, faab_week: int | None = None,
) -> tuple[dict, dict | None]:
    """faab_league.json - this league's own FAAB transaction history (see
    engine/faab_league.py). History = the frozen <slug>-tx-history.json (if the
    league has one - only The O League does so far) plus the live season,
    pulled here every full run so it fills in week by week. Per-league
    `faab_history` config: cents_scale (does ESPN report this league's bidAmount
    in cents - default no) and freeagent_flat_cost (house fee for an uncontested
    add - default 0)."""
    from tools.faab_history.pull_o_league_bids import classify, collapse_contingent_bids

    slug = cfg["slug"]
    hist_cfg = cfg.get("faab_history") or {}
    frozen_path = _FAAB_HISTORY_DIR / f"{slug}-tx-history.json"
    frozen = json.loads(frozen_path.read_text(encoding="utf-8")) if frozen_path.exists() else None
    baselines_path = _FAAB_HISTORY_DIR / "global_price_baselines.json"
    baselines = json.loads(baselines_path.read_text(encoding="utf-8")) if baselines_path.exists() else None

    weeks = list(range(1, min(current_week, 17) + 1))
    raw = client.get_faab_season_transactions(season, weeks, cents_scale=bool(hist_cfg.get("cents_scale", False)))
    live_rows = classify(collapse_contingent_bids(raw), float(hist_cfg.get("freeagent_flat_cost", 0.0)))
    position_by_espn_id = {p["espn_id"]: p["position"] for p in players_out if p.get("espn_id") is not None}
    for r in live_rows:
        r["position"] = position_by_espn_id.get(r["add_player_id"])
    try:
        budget = client.get_acquisition_budget()
    except Exception as exc:
        logger.warning("faab_league: acquisition budget unavailable: %s", exc)
        budget = None
    # Model tracking: snapshot what the estimator says for the week whose waivers
    # are about to run, then join the log to what the league actually paid.
    estimate_log = prior_estimate_log
    if faab_estimates and faab_week is not None:
        estimate_log = update_estimate_log(
            prior_estimate_log, snapshot_entries(faab_estimates, players_out), season, faab_week,
            processed_weeks_of(live_rows, season), datetime.now(timezone.utc).isoformat(),
        )
    backtest_path = _FAAB_HISTORY_DIR / f"{slug}-model-backtest.json"
    backtest = json.loads(backtest_path.read_text(encoding="utf-8")) if backtest_path.exists() else None
    out = build_faab_league(
        season=season, frozen=frozen, live_rows=live_rows, live_budget=budget, baselines=baselines,
        estimate_log=estimate_log, backtest=backtest,
    )
    return out, estimate_log


def _compute_faab_estimates(
    cfg: dict, client: EspnClient, players_out: list[dict], season: int, current_week: int,
    team_rosters: dict[int, list[str]], team_fa_gains: dict[str, dict[str, float]],
    snap_pct_index: dict[str, dict[int, float]], gsis_to_pfr: dict[str, str],
    stats_index: dict[str, dict[int, dict]], team_rb_carries: dict[tuple[str, int], float],
    gsis_by_pid: dict[str, str],
    waiver_espn_ids: set[int] | None = None,
) -> dict[str, dict]:
    """FAAB bid estimates for currently-unrostered players on ESPN "WAIVERS"
    status (need a real bid, unlike an instant-add "FREEAGENT") - see
    engine/faab_estimate.py for the three estimation methods and
    tools/faab_history/ for how the historical training data was built.
    Opt-in per league via faab_model.enabled in config/leagues/<slug>.yml -
    the historical dataset only exists for The O League.

    current_week here is NOT necessarily ESPN's real current_week - the
    caller passes _faab_week_override's result, which runs one week ahead
    once the real current week's own games have started (see that
    function). That's intentional: it lets this treat the in-progress
    week's own partial stats as "prior week" data, giving an early,
    progressively-filling-in read on the upcoming waiver picture instead of
    waiting for ESPN's own scoringPeriodId to flip once the week is fully over.

    Also attaches team_interest (see below) per candidate - team_rosters
    (team_id -> that team's own player ids, already built earlier in
    run_league for the standings/lineup passes) and team_fa_gains (team_id
    str -> {player_id: gain vs. that team's own weakest droppable player at
    his position, under the new points-above-replacement calc - see
    run_league's own comment on why this is computed separately from the
    team-agnostic fa_pool_value the Rankings NMD column uses) are both
    already sitting in run_league's scope by the time this is called, at no
    extra computation cost here.
    snap_pct_index/gsis_to_pfr/stats_index/team_rb_carries are ALSO already
    sitting in run_league's scope, built early (before _register's own
    per-player `weekly[]` construction needs them for the Rankings Stats
    tab's usage columns) rather than reloaded a second time here.
    gsis_by_pid resolves a candidate's internal id to its real gsis_id, for
    FaabModel.same_week_signal - the k-NN estimate itself never needed to
    know WHICH real player it's estimating for (query is pure features), but
    the same-week cross-league lookup is a literal same-player-same-week
    match, not a similarity search, so it needs the real identity.

    Week 1 is a hard cutoff, not just a quiet edge case: there is no PRIOR
    completed week yet (the lookback window is always current_week - 1, by
    design - real FAAB claims process the Tuesday after a week wraps, using
    that week's now-final results, matching how the training data itself is
    shaped - see build_training_table.py). The historical dataset has no
    no-bid rows for week 1 either, for the same reason. Computing anything
    here in week 1 would only ever match real historical BID comps (nothing
    to represent "nobody wanted this guy" exists yet for week 1), silently
    inflating every single estimate - so don't."""
    if current_week <= 1:
        return {}
    if not cfg.get("faab_model", {}).get("enabled"):
        return {}
    if waiver_espn_ids is None:
        try:
            waiver_espn_ids = client.get_waiver_status_espn_ids()
        except Exception as exc:
            logger.warning("faab_model: failed to fetch waiver-status players: %s", exc)
            return {}
    if not waiver_espn_ids:
        return {}

    by_espn_id = {p["espn_id"]: p for p in players_out}
    candidates = [by_espn_id[eid] for eid in waiver_espn_ids if eid in by_espn_id and by_espn_id[eid]["position"] in {"QB", "RB", "WR", "TE", "K"}]
    if not candidates:
        return {}

    # nflverse's own weekly injury/roster-status history - NOT used to
    # decide whether a teammate is CURRENTLY hurt (that's still ESPN's own
    # live roster injury_status below, the more accurate real-time signal)
    # - only to check whether a qualifying teammate was ALSO flagged the
    # week before, for teammate_position_injury_is_new. See the
    # conversation this was built from: FAAB bids on a newly-relevant
    # backup anecdotally spike hardest the very first week a starter goes
    # down and cool off once the market's had a week to price him in.
    injury_by_player_week, _ = build_injury_indices(
        nd.injuries(season, current_season=season), nd.rosters_weekly(season, current_season=season)
    )

    by_team_pos: dict[tuple[str, str], list[dict]] = {}
    for p in players_out:
        by_team_pos.setdefault((p["nfl_team"], p["position"]), []).append(p)

    def prior_week_actual(p: dict) -> dict | None:
        entry = next((w for w in p["weekly"] if w["week"] == current_week - 1), None)
        return entry["actual"] if entry else None

    def points_by_week(p: dict) -> dict[int, float]:
        """This player's real points for every week he's already played -
        mirrors tools/faab_history/build_training_table.py's
        _points_by_week, same source (weekly actuals), so the live
        trailing_2_3_avg_points/season_avg_points features are computed
        identically to the historical training data."""
        return {w["week"]: w["actual"]["points"] for w in p["weekly"] if w["actual"] is not None}

    def recent_form(p: dict) -> tuple[float | None, float | None]:
        """(trailing_2_3_avg_points, season_avg_points) - same disjoint-
        window definitions as build_training_table.py: weeks (t-2, t-3)
        only for the trailing window, all weeks before t-1 (cumulative) for
        the season average."""
        pts = points_by_week(p)
        trailing_weeks = [wk for wk in (current_week - 2, current_week - 3) if wk >= 1 and wk in pts]
        trailing_2_3_avg_points = (sum(pts[wk] for wk in trailing_weeks) / len(trailing_weeks)) if trailing_weeks else None
        season_weeks = [wk for wk in pts if wk < current_week]
        season_avg_points = (sum(pts[wk] for wk in season_weeks) / len(season_weeks)) if season_weeks else None
        return trailing_2_3_avg_points, season_avg_points

    # The pooled, scoring-ledger-filtered multi-league table, not just The O
    # League's own history - confirmed in backtesting to lower held-out
    # error 45-52% over the O-League-only table (see the conversation this
    # was built from), and the only way any league OTHER than The O League
    # gets real comps at all, since none of them have their own FAAB
    # history to train on.
    model = FaabModel(POOLED_TRAINING_TABLE_PATH)
    _log_checkpoint("faab_model_loaded")

    # A genuine leaguewide "FantasyPros hasn't published ANY real weekly
    # rank for this position yet this week" blackout - the live analog of
    # tools/faab_history/build_training_table.py's _compute_weekly_blackouts.
    # Checked against the FULL players_out population (not just this week's
    # waiver candidates), since it's a fact about whether the rankings
    # SOURCE has data yet, not about who happens to be on waivers. Used
    # ONLY below, for the FAAB query's own weekly_rank input - deliberately
    # never touches p["week_pos_rank"] itself, which project_player's
    # current-week valuation logic also reads and has its own, unrelated,
    # already-established behavior for a missing weekly rank.
    position_weekly_blackout = {
        pos: not any(p["week_pos_rank"] is not None for p in players_out if p["position"] == pos)
        for pos in {"QB", "RB", "WR", "TE", "K"}
    }

    def faab_weekly_rank(p: dict) -> float | None:
        """This candidate's weekly rank for FAAB purposes only - substitutes
        his own ROS rank when NO player at this position has a real weekly
        rank yet this week (see position_weekly_blackout above) OR when THIS
        player specifically has no game this week (a bye - FantasyPros has
        nothing to rank him for, which says nothing about his real caliber),
        leaving a real "just not on the weekly cheat sheet while others are"
        gap alone otherwise - see the conversation this was built from
        (Dylan Laube, 2026 wk2, and Carson Steele/Jordan Mason/Isaac
        Guerendo, all real historical comps whose OWN weekly rank was
        missing purely because their season's weekly rankings hadn't
        started publishing yet, not because they were individually obscure;
        the bye case is the same idea, scoped to one player instead of a
        whole position - a star on a bye shouldn't k-NN-match against
        genuinely replacement-level unranked players just because both show
        up with no weekly rank. See also build_training_table.py's
        forward_rank_features, which applies the identical bye rescue to
        the historical training rows this estimate's comps are drawn from)."""
        wk = p.get("week_pos_rank")
        if wk is not None:
            return wk
        if p.get("ros_pos_rank") is None:
            return None
        if position_weekly_blackout.get(p["position"]) or p.get("bye") == current_week:
            return p["ros_pos_rank"]
        return None

    # First pass: compute every candidate's own inputs, INCLUDING relevance,
    # before any per-player estimate.
    per_player: dict[str, dict] = {}
    for p in candidates:
        prior_actual = prior_week_actual(p)
        pfr_id = gsis_to_pfr.get(p["id"])

        # Every OTHER same-team/same-position player with a real injury and
        # relevant recent snap share - both the market-wide teammate_flag
        # feature (below) and the per-team handcuff attribution (team_
        # interest, further down) are keyed off this SAME qualifying set, so
        # it's computed once here instead of twice (once per purpose).
        # is_faab_relevant is the SAME shared gate a bid TARGET's own row
        # already has to clear - a real usage bar OR a good enough ROS rank
        # - applied here to the TEAMMATE instead: a committee back with a
        # real, well-known ROS ranking can have a genuinely quiet recent-
        # usage week without that making his injury any less of a real
        # crowding-out event for the backup behind him. See the
        # conversation this was built from.
        qualifying_mates = []
        for mate in by_team_pos.get((p["nfl_team"], p["position"]), []):
            if mate["id"] == p["id"] or mate.get("injury_status") not in TEAMMATE_INJURY_FLAG_STATUSES:
                continue
            mate_snap_pct = recent_snap_pct(gsis_to_pfr.get(mate["id"]), current_week, snap_pct_index)
            # ros_pos_rank_snapshot, NOT the mate's live ros_pos_rank - a
            # season-ending injury (the exact case this rank fallback exists
            # for) makes FantasyPros drop him from ROS rankings entirely, so
            # the live figure goes null right when this check needs it most.
            # See _resolve_ros_pos_rank_snapshot.
            if is_faab_relevant(None, mate_snap_pct, mate.get("ros_pos_rank_snapshot"), mate["position"]):
                qualifying_mates.append(mate)

        # Was ANY qualifying mate ALSO flagged (by nflverse's own weekly
        # data - see injury_by_player_week above) the week before, or is
        # this genuinely the first week his absence shows up at all? See
        # tools/faab_history/build_training_table.py's identical historical
        # feature for the full reasoning.
        teammate_injury_is_new = any(
            injury_by_player_week.get((mate["id"], current_week - 1)) not in INJURY_FLAG_STATUSES for mate in qualifying_mates
        )

        prior_points = prior_actual["points"] if prior_actual else None
        # Coming off a bye: week - 1 has no stat row only because his team
        # didn't play, so judge relevance on the last game he actually
        # played (week - 2) instead of reading "no production" - the same
        # fallback recent_snap_pct already applies to snaps. This feeds ONLY
        # the relevance gate below; prior_points the model sees (and the
        # had_stat_row feature) stay as-is, matching the training rows.
        relevance_points = prior_points
        if relevance_points is None and p.get("bye") == current_week - 1:
            relevance_points = points_by_week(p).get(current_week - 2)
        snap_pct = recent_snap_pct(pfr_id, current_week, snap_pct_index)
        # RB-position-scoped carry share and team-wide (any position) target
        # share - see engine.faab_estimate.recent_carry_share/recent_target_
        # share. Computed for every candidate regardless of position (cheap,
        # and matches how snap_pct is computed unconditionally too) - the UI
        # decides which to actually show based on the player's own position.
        carry_share = recent_carry_share(p["id"], current_week, stats_index, team_rb_carries)
        target_share = recent_target_share(p["id"], current_week, stats_index)
        # Display-only (FAAB Lab's comp tables, see docs/js/playermodal.js's
        # usageCellHtml) - unlike carry_share/target_share above, NOT part of
        # FEATURE_NAMES/KNN_FEATURE_NAMES, so this never reaches the actual
        # k-NN/regression model inputs (see recent_air_yard_share's own
        # docstring).
        air_yard_share = recent_air_yard_share(p["id"], current_week, stats_index)
        trailing_2_3_avg_points, season_avg_points = recent_form(p)

        # Same relevance bar the historical no_bid rows had to clear to even
        # be included as training data (see engine.faab_estimate.
        # is_faab_relevant, the ONE shared gate both this file and
        # tools/faab_history/build_training_table.py call) - a player below
        # both usage bars AND without a good enough ROS rank isn't
        # represented by any comparable "genuinely uninteresting" comp in
        # the training set either, so running them through the model would
        # just extrapolate from whatever's nearest and silently inflate a
        # should-be-$0 case.
        is_relevant = is_faab_relevant(relevance_points, snap_pct, p.get("ros_pos_rank"), p["position"])
        per_player[p["id"]] = {
            "player": p, "prior_actual": prior_actual, "prior_points": prior_points,
            "snap_pct": snap_pct, "carry_share": carry_share, "target_share": target_share,
            "teammate_flag": bool(qualifying_mates), "teammate_injury_is_new": teammate_injury_is_new,
            "qualifying_mates": qualifying_mates,
            "trailing_2_3_avg_points": trailing_2_3_avg_points, "season_avg_points": season_avg_points,
            "is_relevant": is_relevant,
        }

    # team_interest: "which of the OTHER owners in the league would actually
    # want this guy, and why" - the two things a single market-wide FAAB
    # estimate can't tell you (see the conversation this was built from). A
    # Low/Med/High bucket rather than a raw number on purpose - team_fa_
    # gains' gain is real points-above-replacement, but "is 3.2 points a
    # lot" only means anything relative to this week's actual spread of
    # add-value across the league, which varies by scoring format/roster
    # construction - so bucket by PERCENTILE of this week's own real gain
    # distribution instead of a fixed constant that would drift out of
    # calibration league to league.
    all_positive_gains = sorted(v for gains in team_fa_gains.values() for v in gains.values() if v is not None and v > 0)

    def gain_level(gain: float | None) -> str | None:
        if not all_positive_gains or gain is None or gain <= 0:
            return None
        pct = bisect.bisect_right(all_positive_gains, gain) / len(all_positive_gains)
        if pct >= 0.85:
            return "high"
        if pct >= 0.5:
            return "medium"
        return "low"

    def team_interest_for(p: dict, qualifying_mates: list[dict]) -> list[dict]:
        # Handcuff attribution reads straight off each qualifying mate's own
        # fantasy_team_id (already resolved onto every players_out record) -
        # team_rosters is only used here for the canonical set of team ids
        # to evaluate (including ones with no roster-tie to this player at
        # all, who still get a gain-only row below).
        handcuff_owner_ids = {mate.get("fantasy_team_id") for mate in qualifying_mates if mate.get("fantasy_team_id") is not None}
        rows = []
        for team_id in team_rosters:
            gain = team_fa_gains.get(str(team_id), {}).get(p["id"])
            is_handcuff = team_id in handcuff_owner_ids
            level = "high" if is_handcuff else gain_level(gain)
            if level is None:
                continue
            handcuff_name = next((m["name"] for m in qualifying_mates if m.get("fantasy_team_id") == team_id), None)
            rows.append({"team_id": team_id, "level": level, "nmd_gain": gain, "handcuff_of": handcuff_name})
        level_rank = {"high": 0, "medium": 1, "low": 2}
        rows.sort(key=lambda r: (level_rank[r["level"]], -(r["nmd_gain"] or 0)))
        return rows

    estimates: dict[str, dict] = {}
    for pid, info in per_player.items():
        p = info["player"]
        prior_actual, prior_points, snap_pct = info["prior_actual"], info["prior_points"], info["snap_pct"]
        carry_share, target_share = info["carry_share"], info["target_share"]
        teammate_flag = info["teammate_flag"]
        teammate_injury_is_new = info["teammate_injury_is_new"]
        trailing_2_3_avg_points, season_avg_points = info["trailing_2_3_avg_points"], info["season_avg_points"]
        # Roster-fit context is orthogonal to whether the broader MARKET
        # should bid - a below-threshold player can still be a real personal
        # handcuff stash for one specific owner, so this is computed and
        # attached regardless of is_relevant below. Same reasoning for
        # same_week: a player too quiet to clear the k-NN relevance bar can
        # still be a real, literal same-week bid target elsewhere - that's
        # observed fact, not a model extrapolation, so it isn't gated by
        # this same relevance threshold at all.
        team_interest = team_interest_for(p, info["qualifying_mates"])
        # Which teammate(s) the "tm inj" flag is about - shown next to the tag in the
        # FAAB Lab. Historical comps only carry the boolean, so only this player has names.
        teammate_injured = [{"name": m["name"], "status": m.get("injury_status")} for m in info["qualifying_mates"]]
        same_week = model.same_week_signal(gsis_by_pid.get(pid), current_week)
        # Independent of same_week above (see that call's own comment on why
        # roster-fit/same-week context isn't gated by is_relevant) - a real
        # leagues_with_bid/leagues_eligible fraction is observed fact same as
        # same_week is, not a model extrapolation, so it's computed and
        # attached to every branch below the same way.
        same_week_availability = model.same_week_availability(gsis_by_pid.get(pid), current_week)

        if not info["is_relevant"]:
            estimates[pid] = {
                "bid_probability": {"comp_based_mean": 0.0, "comp_based_median": 0.0, "regression": 0.0},
                "conditional_price": {"comp_based_mean": 0.0, "comp_based_median": 0.0, "regression": 0.0},
                "comps": [], "interest_comps": [], "distribution": None,
                "below_relevance_threshold": True,
                "team_interest": team_interest, "teammate_injured": teammate_injured,
                "same_week": same_week,
                "same_week_availability": same_week_availability,
                "inputs": {
                    "position": p["position"], "week": current_week,
                    "prior_week_actual_points": prior_points, "prior_week_had_stat_row": prior_actual is not None,
                    "own_injury_flag": p.get("injury_status") in TEAMMATE_INJURY_FLAG_STATUSES,
                    "teammate_position_injury_flag": teammate_flag, "teammate_position_injury_is_new": teammate_injury_is_new,
                    "snap_pct_prior_week": snap_pct,
                    "trailing_2_3_avg_points": trailing_2_3_avg_points, "season_avg_points": season_avg_points,
                    "weekly_rank": faab_weekly_rank(p), "ros_rank": p.get("ros_pos_rank"),
                    "carry_share_prior_week": carry_share, "had_carry_share_prior_week": carry_share is not None,
                    "target_share_prior_week": target_share, "had_target_share_prior_week": target_share is not None,
                    "air_yard_share_prior_week": air_yard_share,
                },
            }
            continue

        # Live FantasyPros positional ranks - already fetched for the whole
        # roster/free-agent pool earlier in this pipeline run (see ros_
        # lookup/weekly_lookup above), same ECR-style rank number as
        # tools/faab_history/build_training_table.py's forward_rank_
        # features computes historically (lower = better; None if
        # FantasyPros doesn't rank this player at all this week).
        weekly_rank = faab_weekly_rank(p)
        ros_rank = p.get("ros_pos_rank")

        # A player FantasyPros doesn't rank AT ALL, weekly or ROS, has no
        # real expert read behind him at any horizon - the k-NN/regression
        # would have to extrapolate off recent stats alone, which is
        # exactly the "quiet, not genuinely relevant" population is_relevant
        # already exists to gate out (see NO_BID_MAX_ROS_RANK) - this is
        # the SAME judgment call applied to the narrower case of a player
        # who cleared that recent-usage bar but has zero rank signal at
        # all. See the conversation this was built from.
        if weekly_rank is None and ros_rank is None:
            estimates[pid] = {
                "bid_probability": {"comp_based_mean": 0.0, "comp_based_median": 0.0, "regression": 0.0},
                "conditional_price": {"comp_based_mean": 0.0, "comp_based_median": 0.0, "regression": 0.0},
                "comps": [], "interest_comps": [], "distribution": None,
                "unranked": True,
                "team_interest": team_interest, "teammate_injured": teammate_injured,
                "same_week": same_week,
                "same_week_availability": same_week_availability,
                "inputs": {
                    "position": p["position"], "week": current_week,
                    "prior_week_actual_points": prior_points, "prior_week_had_stat_row": prior_actual is not None,
                    "own_injury_flag": p.get("injury_status") in TEAMMATE_INJURY_FLAG_STATUSES,
                    "teammate_position_injury_flag": teammate_flag, "teammate_position_injury_is_new": teammate_injury_is_new,
                    "snap_pct_prior_week": snap_pct,
                    "trailing_2_3_avg_points": trailing_2_3_avg_points, "season_avg_points": season_avg_points,
                    "weekly_rank": weekly_rank, "ros_rank": ros_rank,
                    "carry_share_prior_week": carry_share, "had_carry_share_prior_week": carry_share is not None,
                    "target_share_prior_week": target_share, "had_target_share_prior_week": target_share is not None,
                    "air_yard_share_prior_week": air_yard_share,
                },
            }
            continue

        query = {
            "position": p["position"],
            "week": current_week,
            "prior_week_actual_points": prior_points,
            "prior_week_had_stat_row": prior_actual is not None,
            "own_injury_status": p.get("injury_status") if p.get("injury_status") in TEAMMATE_INJURY_FLAG_STATUSES else None,
            "teammate_position_injury_flag": teammate_flag,
            "teammate_position_injury_is_new": teammate_injury_is_new,
            "snap_pct_prior_week": snap_pct,
            "trailing_2_3_avg_points": trailing_2_3_avg_points,
            "season_avg_points": season_avg_points,
            "weekly_rank": weekly_rank,
            "ros_rank": ros_rank,
            "carry_share_prior_week": carry_share,
            "target_share_prior_week": target_share,
            "air_yard_share_prior_week": air_yard_share,
        }
        # same_week computed above (shared with the below_relevance_
        # threshold branch) - independent of everything estimate() computes,
        # see same_week_signal's own docstring on why it's never blended
        # into the k-NN comp/regression numbers, just shown alongside them.
        estimates[pid] = model.estimate(query) | {
            "team_interest": team_interest, "teammate_injured": teammate_injured,
            "same_week": same_week, "same_week_availability": same_week_availability,
        }
        # See _price_comps_are_single_observation - a price estimate whose
        # ENTIRE comp set (however many rows are shown) still traces back
        # to just one real (league, player, week) bid is a single anecdote
        # wearing a k-NN's clothes, not real independent historical
        # precedent - flagged so the site can show it as such rather than
        # implying more support than actually exists.
        estimates[pid]["single_backing_flag"] = _price_comps_are_single_observation(estimates[pid]["comps"])

    # Reserved key, never a real player id (ESPN ids are numeric strings) -
    # tells rankings.js whether pull_current_week_bids.py actually ran for
    # THIS week, so a player with no same_week entry above can be read as a
    # real observed zero (puller ran, found no cross-league activity on
    # them) rather than silently falling back to the historical model only
    # because no one happened to notice. See docs/js/rankings.js's Rankings
    # table override for how this gets used.
    estimates["_meta"] = {
        "same_week_data_available": current_week in model.same_week_weeks_with_data,
        # Same idea, for the roster snapshot pull_current_week_bids.py now
        # also does each run - lets rankings.js's INT column tell "we have a
        # real leagues_eligible denominator this week" apart from "the
        # puller hasn't produced one yet" (e.g. an older cached run from
        # before this was added), same distinction same_week_data_available
        # already draws for the FAAB Est. column.
        "same_week_availability_data_available": current_week in model.same_week_roster_universe,
    }
    return estimates


def _build_curve_for_league(cfg: dict, offense_positions: list[str], player_rules: ScoringRules, weeks_complete: int, season: int) -> Curve:
    val_cfg = cfg["valuation"]
    curve_seasons = val_cfg["curve_seasons"]
    starter_pool = val_cfg["starter_pool"]

    hist_by_season = {s: nd.player_stats(s) for s in curve_seasons}
    hist_curve = build_curve(hist_by_season, player_rules, val_cfg["curve_min_games"], offense_positions, starter_pool)

    if weeks_complete <= 0:
        return hist_curve

    current_stats = nd.player_stats(season, current_season=season)
    cur_min_games = max(1, min(val_cfg["curve_min_games"], weeks_complete // 2))
    cur_curve = build_curve({season: current_stats}, player_rules, cur_min_games, offense_positions, starter_pool)
    return blend_current(
        hist_curve, cur_curve, weeks_complete,
        max_weight=val_cfg["curve_current_max_weight"], full_weight_weeks=val_cfg["curve_current_full_weight_weeks"],
    )


def _register_pbp_scores(seasons: list[int], current_season: int | None = None) -> None:
    """Load play-by-play so D/ST points allowed exclude the opponent's defensive/return scores exactly
    (extra points included). On failure the team_stats estimate in espn_points_allowed is used."""
    for s in seasons:
        try:
            register_non_offense_points(nd.non_offense_points(nd.play_by_play(s, current_season=current_season if s == current_season else None)))
        except Exception as exc:  # noqa: BLE001 - never block the pipeline on this refinement
            logger.warning("play-by-play D/ST scoring unavailable for %s (%s); using the team_stats estimate", s, exc)


def _build_dst_curve_for_league(cfg: dict, dst_rules: ScoringRules, weeks_complete: int, season: int) -> Curve:
    val_cfg = cfg["valuation"]
    curve_seasons = val_cfg["curve_seasons"]
    starter_pool = val_cfg["starter_pool"].get("DST", 32)

    _register_pbp_scores(list(curve_seasons))
    hist_team_stats = {s: nd.team_stats(s) for s in curve_seasons}
    hist_schedules = {s: nd.schedules(s) for s in curve_seasons}
    hist_curve = build_dst_curve(hist_team_stats, hist_schedules, dst_rules, val_cfg["curve_min_games"], starter_pool)

    if weeks_complete <= 0:
        return hist_curve

    _register_pbp_scores([season], season)
    current_team_stats = nd.team_stats(season, current_season=season)
    current_schedules = nd.schedules(season, current_season=season)
    cur_min_games = max(1, min(val_cfg["curve_min_games"], weeks_complete // 2))
    cur_curve = build_dst_curve({season: current_team_stats}, {season: current_schedules}, dst_rules, cur_min_games, starter_pool)
    return blend_current(
        hist_curve, cur_curve, weeks_complete,
        max_weight=val_cfg["curve_current_max_weight"], full_weight_weeks=val_cfg["curve_current_full_weight_weeks"],
    )


def run_league(
    cfg: dict,
    *,
    skip: frozenset[str] = frozenset(),
    prior_players: list[dict] | None = None,
    prior_last_updates: dict[str, str] | None = None,
    prior_faab_log: dict | None = None,
) -> dict:
    """Runs the full pipeline for one league. Returns {filename: json-serializable-object}.

    `skip` recognizes "faab" (skip the FAAB bid estimator - avoids the
    ~2.7 GB release-data download/parse, see engine/faab_estimate.py) and
    "pbp" (skip the play-by-play Game Log fetch - free, useful for local
    dev). A skipped output's file is omitted from the returned dict entirely
    (not written as an empty placeholder), so main() simply never writes it
    and a caller overlaying onto an existing docs/data directory (see the
    site-data branch) leaves that file's last-written version untouched.

    prior_players is the PREVIOUS run's own players.json (main() reads it
    off disk before this run overwrites it, and only when that prior run was
    the SAME season - see main()) - used solely to carry forward
    ros_pos_rank_snapshot for a player FantasyPros has since dropped from
    its ROS rankings (see _resolve_ros_pos_rank_snapshot).

    prior_last_updates is the previous run's own meta.json["last_updates"]
    (same "read off disk before this run overwrites it" pattern as
    prior_players) - {"full"/"refresh"/"faab": ISO timestamp}, each entry
    the last time THAT stage actually ran, carried forward and merged with
    this run's own stage below so the site footer (app.js) can show all
    three independently even though only one of them just ran. "faab"
    always tracks the same run as "full" (a refresh always skips it, see
    `skip` above - there's no separate FAAB-only stage today), kept as its
    own key rather than reusing "full" so the footer reads naturally and
    this doesn't need to change if FAAB ever gets its own cadence later.
    "live" isn't tracked here at all - the gameday live tier writes its own
    updated_at straight into live.json (see engine/live.py), which the
    frontend already reads directly."""
    ros_pos_rank_snapshot_by_id = _prior_ros_pos_rank_snapshot(prior_players)
    slug = cfg["slug"]
    season = cfg["season"]
    warnings: list[str] = []

    logger.info("=== %s (%s) ===", cfg["name"], slug)
    _log_checkpoint(f"{slug}_start")

    settings_sheet_id = cfg.get("settings_sheet_id")
    settings_overrides: list[str] = []
    if settings_sheet_id:
        try:
            remote = fetch_remote_settings(settings_sheet_id)
            settings_overrides = apply_remote_settings(cfg, remote.get(slug, {}))
            for change in settings_overrides:
                logger.info("settings sheet override: %s", change)
        except SettingsSheetError as exc:
            logger.warning("could not apply settings sheet overrides: %s", exc)
            warnings.append(f"settings sheet unavailable, using config/leagues/{slug}.yml defaults: {exc}")

    val_cfg = cfg["valuation"]
    strength_cfg = cfg["strength"]
    sim_cfg = cfg["sim"]

    client = EspnClient(cfg["league_id"], season, cfg.get("credentials"))
    settings = client.get_settings()
    # Sort by standings (wins desc, then points_for desc) once, up front -
    # ESPN's own team list order is arbitrary (internal team_id order), and
    # every downstream list/dropdown should reflect this same order.
    espn_teams = sorted(client.get_teams(), key=lambda t: (-t.wins, -t.points_for))
    # "Shown on site as" overrides (docs/js/settings.js's Teams table, see
    # ingest/settings_sheet.py's own comment) - applied onto .manager itself,
    # the ONE field teamLabel() already prefers everywhere on the site, so
    # every downstream consumer (teams.json, meta.json, trade targets, etc.)
    # picks this up for free with no separate field to thread through.
    team_display_names = cfg.get("team_display_names", {})
    for t in espn_teams:
        override = team_display_names.get(str(t.team_id))
        if override:
            t.manager = override

    has_dst = "DST" in settings.positions
    offense_positions = [p for p in settings.positions if p != "DST"]

    player_rules = ScoringRules.from_espn(settings.scoring_items, is_dst=False)
    dst_rules = ScoringRules.from_espn(settings.scoring_items, is_dst=True) if has_dst else None

    # --- rankings ---
    try:
        ros_ranks = rk.fetch_ros(cfg["scoring_format"])
        rankings_source = "fantasypros"
    except rk.RankingsFetchError as exc:
        logger.warning("FantasyPros ROS scrape failed (%s); using fallback", exc)
        warnings.append(f"FantasyPros ROS scrape failed: {exc}")
        ros_ranks = rk.fetch_ros_fallback()
        rankings_source = "dynastyprocess-ppr-fallback"

    try:
        weekly_ranks = rk.fetch_weekly(cfg["scoring_format"])
    except rk.RankingsFetchError as exc:
        logger.warning("FantasyPros weekly scrape failed (%s); using fallback", exc)
        warnings.append(f"FantasyPros weekly scrape failed: {exc}")
        weekly_ranks = rk.fetch_weekly_fallback()

    overall_lookup: dict[str, int] = {}
    try:
        overall_ranks = rk.fetch_ros_overall(cfg["scoring_format"])
    except rk.RankingsFetchError as exc:
        logger.warning("FantasyPros ROS overall scrape failed (%s); falling back to our own ros_total ranking", exc)
        warnings.append(f"FantasyPros ROS overall scrape failed: {exc}")
        overall_ranks = None

    id_map = ids_mod.build_id_map()
    ros_lookup = _id_lookup(ros_ranks, id_map)
    weekly_lookup = _id_lookup(weekly_ranks, id_map)
    if overall_ranks is not None:
        for row in overall_ranks.iter_rows(named=True):
            res = id_map.resolve(fp_id=row["fp_id"], name=row["name"], pos=row["pos"], team=row.get("team"))
            overall_lookup[res.id] = row["overall_rank"]

    # --- schedule / week context ---
    schedules_current = nd.schedules(season, current_season=season)
    _register_pbp_scores([season], season)
    weeks_played, bye_weeks, opponent = nd.nfl_week_context(season, schedules_current)
    game_final = nd.game_final_by_team_week(schedules_current, season)
    weeks_complete = nd.weeks_complete(schedules_current, season)
    is_home = nd.home_away_from_schedule(schedules_current, season)
    kickoff = nd.kickoff_utc_from_schedule(schedules_current, season)
    current_week = settings.current_week
    final_week = settings.final_week
    reg_season_count = settings.reg_season_count
    prior_season = season - 1
    weeks = list(range(current_week, final_week + 1))

    # Vegas-implied team totals (from nflverse's own spread_line/total_line -
    # see ingest.nfl_data.game_context_from_schedule) for every week a line
    # has been posted, plus a real hourly forecast (ingest.weather) for
    # outdoor/retractable-roof stadiums, but ONLY for the current week - a
    # forecast for a future week would be silently stale noise (NWS's own
    # hourly horizon is ~7 days) or None anyway, so there's nothing useful to
    # fetch there. One NWS call per unique stadium this week, not per team.
    game_context = nd.game_context_from_schedule(schedules_current, season)
    _weather_by_stadium: dict[str, dict | None] = {}
    weather_by_team: dict[str, dict | None] = {}
    current_week_games = schedules_current.filter(
        (pl.col("season") == season) & (pl.col("game_type") == "REG") & (pl.col("week") == current_week)
    )
    for row in current_week_games.iter_rows(named=True):
        sid = row.get("stadium_id")
        if sid not in _weather_by_stadium:
            _weather_by_stadium[sid] = fetch_game_weather(sid, row.get("roof"), kickoff.get((row["home_team"], current_week)))
        w = _weather_by_stadium[sid]
        weather_by_team[row["home_team"]] = w
        weather_by_team[row["away_team"]] = w

    # espn.com/nfl/injuries' own return-date estimates would otherwise feed
    # engine.valuation.project_player's ir_return_week param (zeroing an IR
    # player's proprietary projection out past just the current week) - the
    # fetch itself (ingest/espn_injuries.py) is disabled for now, since it's
    # been reliably failing in practice, not worth a warning on every single
    # run. Every IR player falls back to the existing current-week-only
    # zeroing this already supported before ir_return_week existed.
    ir_return_weeks_by_espn_id: dict[int, int] = {}

    # Per-league opt-in (see ingest/settings_sheet.py's "projection_source"
    # key) - every league defaults to "espn" (unset), so nothing changes
    # unless a league's Settings sheet explicitly flips this.
    projection_source = cfg.get("projection_source", "espn")

    if projection_source == "sleeper":
        # Sleeper has no separate "live current week" endpoint the way ESPN
        # does, so this covers the FULL remaining range (including the
        # current week) in one pass - _register below skips the ESPN-only
        # espn_projected_week overlay entirely for this source.
        try:
            sleeper_future_projections = get_future_sleeper_projections(weeks, season, id_map, player_rules, dst_rules if has_dst else None)
        except Exception as exc:
            logger.warning("Sleeper projections fetch failed: %s", exc, exc_info=True)
            warnings.append(f"Sleeper projections fetch failed: {exc}")
            sleeper_future_projections = {}
        espn_future_projections = {}
    else:
        # ESPN's own per-week projection for every remaining week - this IS
        # the primary number project_player uses now (see engine/
        # valuation.py's module docstring); our own baseline*matchup method
        # only fills in a week ESPN hasn't published yet. The current week
        # already has this from espn_projected_week (get_teams()), so only
        # future weeks need it here - _register merges the two into one
        # per-player {week: points} dict. Best-effort: ~2x(final_week -
        # current_week) extra ESPN requests, so a transient failure here
        # shouldn't take down the whole build.
        try:
            espn_future_projections = client.get_future_espn_projections(weeks[1:])
        except Exception as exc:
            logger.warning("ESPN future-week projections fetch failed: %s", exc, exc_info=True)
            warnings.append(f"ESPN future-week projections fetch failed: {exc}")
            espn_future_projections = {}
        sleeper_future_projections = {}
    _log_checkpoint("future_projections_done")

    # --- curves ---
    curve = _build_curve_for_league(cfg, offense_positions, player_rules, weeks_complete, season)
    # Outcome-SD tables (tools/sd_by_rank): SD of a ranked player's actual weekly points, weekly rank for the
    # current week and ROS rank for later ones. Opt out with valuation.sd_method: within_player; a league without
    # a built table file keeps the curve's within-player SD.
    outcome_sd = None
    if val_cfg.get("sd_method", "outcome") == "outcome":
        outcome_sd = load_outcome_sd(Path(__file__).resolve().parent.parent / "data" / "sd_by_rank" / f"{slug}.json")
        logger.info("sd tables: %s", "outcome-SD by rank" if outcome_sd else "within-player SD (no sd_by_rank file)")
    if has_dst:
        dst_curve = _build_dst_curve_for_league(cfg, dst_rules, weeks_complete, season)
        curve.ppg.update(dst_curve.ppg)
        curve.sd.update(dst_curve.sd)
        curve.max_rank.update(dst_curve.max_rank)
        curve.position_avg.update(dst_curve.position_avg)
    _log_checkpoint("curves_built")

    # --- matchup index (offense positions + DST share one code path) ---
    current_stats = nd.player_stats(season, current_season=season)
    _log_checkpoint("current_stats_loaded")

    # Usage-share raw material (Snap %/Att %/Tgt % - see docs/js's Rankings
    # Stats tab): indexed once here, up front, rather than inside
    # _compute_faab_estimates below (which used to load all of this itself,
    # but only ever runs for the small FAAB-candidate pool AFTER every
    # player's own `weekly[]` is already built by _register - these numbers
    # need to be available WHILE `weekly[]` is built, for every player, not
    # just candidates). current_stats above is the exact same player_stats
    # DataFrame _compute_faab_estimates used to reload a second time as its
    # own `stats_df` - reused here instead of fetching it twice.
    stats_index = build_stats_index(current_stats)
    team_rb_carries = team_position_totals(current_stats, "RB", "carries")
    team_targets = team_position_totals(current_stats, None, "targets")
    # Air yard share's denominator - any position can be the intended
    # receiver on a target, same "no position filter" reasoning team_targets
    # above already uses, so this reuses the exact same generic helper.
    team_air_yards = team_position_totals(current_stats, None, "receiving_air_yards")
    snaps_df = nd.snap_counts([season], current_season=season)
    snap_pct_index = build_snap_pct_index(snaps_df)
    offense_snaps_index = build_snap_counts_index(snaps_df)
    team_offense_snaps = team_snap_totals(snaps_df)
    gsis_to_pfr = build_gsis_to_pfr_map(nd.playerids())
    _log_checkpoint("snap_and_id_indices_built")

    prior_stats = nd.player_stats(prior_season)
    prior_schedules = nd.schedules(prior_season)
    _register_pbp_scores([prior_season])
    prior_is_home = nd.home_away_from_schedule(prior_schedules, prior_season)
    current_points = points_by_team_week_pos(current_stats, season, offense_positions, player_rules)
    prior_points = points_by_team_week_pos(prior_stats, prior_season, offense_positions, player_rules)
    _log_checkpoint("prior_season_and_matchup_points_loaded")
    matchup_positions = list(offense_positions)
    if has_dst:
        current_team_stats = nd.team_stats(season, current_season=season)
        prior_team_stats = nd.team_stats(prior_season)
        current_points.update(dst_points_by_team_week_pos(current_team_stats, schedules_current, season, dst_rules))
        prior_points.update(dst_points_by_team_week_pos(prior_team_stats, prior_schedules, prior_season, dst_rules))
        matchup_positions.append("DST")

    # Expected (xFP) points-allowed table for the Matchups page's own
    # "Expected" selector (see engine/expected_points.py and
    # engine/matchups.py's expected_points_by_team_week_pos) - computed
    # alongside current_points/prior_points above but kept entirely
    # separate from them: this never feeds project_player/valuation
    # (matchup_index below, used everywhere else, is untouched), only
    # matchups.json's own "_expected" display section further down. No K
    # (no ffopportunity kicker model - see engine/expected_points.py's
    # module docstring) and no DST (ffopportunity has no team-defense
    # concept at all).
    # Kickers are the exception: ffopportunity has none, so their expected points come from engine/kicker_xpts.py
    # (each kick's NFL-wide make probability x the league's make/miss points, summed per team per game).
    expected_matchup_positions = list(offense_positions)
    expected_current_points = expected_points_by_team_week_pos(
        nd.ff_opportunity_weekly(season, current_season=season), season, [p for p in offense_positions if p != "K"], player_rules
    )
    expected_prior_points = expected_points_by_team_week_pos(
        nd.ff_opportunity_weekly(prior_season), prior_season, [p for p in offense_positions if p != "K"], player_rules
    )
    if "K" in offense_positions:
        try:
            expected_current_points.update(team_weekly_kicker_xpts(nd.play_by_play(season, current_season=season), player_rules))
            expected_prior_points.update(team_weekly_kicker_xpts(nd.play_by_play(prior_season, max_age_days=_KICK_PBP_MAX_AGE_DAYS), player_rules))
        except Exception:
            logger.warning("kicker expected points-allowed (play-by-play) failed - K left out of the Expected matchup table", exc_info=True)
            expected_matchup_positions = [p for p in offense_positions if p != "K"]

    # Actual (not projected) per-week stat lines for weeks already played,
    # keyed for O(1) lookup while building each player's `weekly` array below.
    actual_offense_by_id_week: dict[tuple[str, int], dict] = {}
    gsis_by_pid: dict[str, str] = {}
    for row in current_stats.iter_rows(named=True):
        pid = id_map.resolve(gsis_id=row["player_id"], name=row["player_display_name"], pos=row["position"], team=row["team"]).id
        actual_offense_by_id_week[(pid, row["week"])] = row
        gsis_by_pid[pid] = row["player_id"]

    # xFPTS source (see engine/expected_points.py) - same resolve-by-gsis
    # pattern as actual_offense_by_id_week above. ffopportunity simply has
    # no row at all for a K/DST week (K is filled separately from play-by-play
    # below, see engine/kicker_xpts.py; DST has no model), so no position filter
    # is needed here; a missing lookup already falls out as the same
    # None xfp_points _actual_weekly_stats uses for "no model"/"no row".
    ff_opp_by_id_week: dict[tuple[str, int], dict] = {}
    for row in nd.ff_opportunity_weekly(season, current_season=season).iter_rows(named=True):
        pid = id_map.resolve(gsis_id=row["player_id"], name=row["full_name"], pos=row["position"], team=row["posteam"]).id
        ff_opp_by_id_week[(pid, row["week"])] = row

    # Kicker xFP (engine/kicker_xpts.py): nflfastR's per-kick make probability x this league's make/miss points.
    # Best-effort - a pbp problem leaves kicker xfp_points None, as before.
    kicker_xpts_by_id_week: dict[tuple[str, int], float] | None = None
    if "K" in offense_positions:
        try:
            gsis_to_pid = {g: pid for pid, g in gsis_by_pid.items()}
            kicker_xpts_by_id_week = {}
            for (gsis, wk), val in kicker_weekly_xpts(nd.play_by_play(season, current_season=season), player_rules).items():
                if gsis in gsis_to_pid:
                    kicker_xpts_by_id_week[(gsis_to_pid[gsis], wk)] = round(val, 2)
        except Exception:
            logger.warning("kicker xFP (play-by-play) failed - kicker xfp_points left empty", exc_info=True)
            kicker_xpts_by_id_week = None

    # Active-roster-but-no-stats-row weeks (see ACTIVE_ROSTER_STATUS above) -
    # keyed the same way as actual_offense_by_id_week so _actual_weekly_stats
    # can tell "genuinely didn't play" apart from "played, just produced
    # nothing player_stats records".
    active_by_id_week: set[tuple[str, int]] = set()
    for row in nd.rosters_weekly(season, current_season=season).iter_rows(named=True):
        if row["status"] != ACTIVE_ROSTER_STATUS or row["position"] not in offense_positions or not row["gsis_id"]:
            continue
        pid = id_map.resolve(gsis_id=row["gsis_id"], name=row["full_name"], pos=row["position"], team=row["team"]).id
        active_by_id_week.add((pid, row["week"]))

    # DST's own weekly output needs the game's final score to compute PA
    # (points allowed) and fantasy points - not present on the team_stats row
    # itself, so pull each week's opponent score in the same way
    # dst_points_by_team_week_pos does.
    actual_dst_by_team_week: dict[tuple[str, int], dict] = {}
    if has_dst:
        current_game_scores = nd.game_scores(schedules_current, season)
        current_team_stats_by_game: dict[tuple[str, str], dict] = {
            (row["game_id"], row["team"]): row for row in current_team_stats.iter_rows(named=True)
        }
        for row in current_team_stats.iter_rows(named=True):
            game = current_game_scores.get(row["game_id"])
            opp_row = current_team_stats_by_game.get((row["game_id"], row["opponent_team"]))
            if game is None or opp_row is None or row["opponent_team"] not in game:
                continue
            points_allowed = espn_points_allowed(game[row["opponent_team"]], opp_row, row["game_id"], row["opponent_team"])
            yards_allowed = (opp_row.get("passing_yards") or 0) + (opp_row.get("rushing_yards") or 0)
            entry = dict(row)
            entry["points_allowed"] = points_allowed
            entry["blocked_kicks"] = (row.get("def_punt_blocks") or 0) + (row.get("def_pat_blocks") or 0) + (row.get("def_fg_blocks") or 0)
            entry["_points"] = dst_rules.dst_points_for_row(row, points_allowed=points_allowed, yards_allowed=yards_allowed)
            actual_dst_by_team_week[(row["team"], row["week"])] = entry

    # Each season's own schedule - who a team played in a given week differs
    # year to year, so the prior-season matchup ratios must be built from the
    # prior season's own opponent map, never the current season's.
    _, prior_byes, prior_opponent = nd.nfl_week_context(prior_season, prior_schedules)

    matchup_index = compute_matchup_index(
        current_points, prior_points, season, prior_season, weeks_complete, opponent, prior_opponent, matchup_positions,
        pa_basis=val_cfg["pa_basis"], pa_l5_weight=val_cfg["pa_l5_weight"],
        pa_prior_season_weeks=val_cfg["pa_prior_season_weeks"], index_clamp=tuple(val_cfg["index_clamp"]),
        game_final=game_final,
    )
    # Same computation, same schedule/weighting config, fed the expected
    # (xFP) points table instead - the Matchups page's "Expected" selector
    # reads this one, nothing else downstream does (see expected_current_points
    # above).
    expected_matchup_index = compute_matchup_index(
        expected_current_points, expected_prior_points, season, prior_season, weeks_complete, opponent, prior_opponent,
        expected_matchup_positions,
        pa_basis=val_cfg["pa_basis"], pa_l5_weight=val_cfg["pa_l5_weight"],
        pa_prior_season_weeks=val_cfg["pa_prior_season_weeks"], index_clamp=tuple(val_cfg["index_clamp"]),
        game_final=game_final,
    )
    _log_checkpoint("matchup_index_done")

    # --- recent results: actual (not projected) points allowed by position,
    # per team, per week - "Yahoo-style" trailing performance, current season
    # plus prior season for context before/early in the year.
    all_nfl_teams = sorted(set(prior_byes.keys()) | {t for (t, _) in opponent.keys()})
    current_team_weeks = {
        t: [w for w in ws if game_final.get((t, w), False)]
        for t, ws in team_weeks_from_opponent(opponent, all_nfl_teams, list(range(1, final_week + 1))).items()
    }
    prior_all_weeks = sorted({w for (_, w) in prior_opponent.keys()})
    prior_team_weeks = team_weeks_from_opponent(prior_opponent, all_nfl_teams, prior_all_weeks)

    # "Best remaining schedule" per team/position, over the REMAINING regular
    # season and separately over the fantasy playoff weeks - a team already
    # past reg_season_count (mid-playoffs) simply has no "reg" weeks left, so
    # it's absent from that window's rank rather than assigned an arbitrary
    # one (see compute_schedule_strength).
    schedule_strength = compute_schedule_strength(
        matchup_index, opponent, all_nfl_teams, matchup_positions,
        {
            "reg": list(range(current_week, reg_season_count + 1)),
            "playoffs": list(range(reg_season_count + 1, final_week + 1)),
            # Every remaining week, regular season and fantasy playoffs together (the "Wtd Rank" column) -
            # playoff weeks count double since a bad playoff schedule costs more than a bad regular-season one.
            "wtd": list(range(current_week, final_week + 1)),
        },
        tuple(val_cfg["index_clamp"]),
        week_weights={"wtd": {w: 2.0 for w in range(reg_season_count + 1, final_week + 1)}},
    )

    current_allowed = allowed_by_team_week_pos(current_points, opponent, current_team_weeks, matchup_positions)
    prior_allowed = allowed_by_team_week_pos(prior_points, prior_opponent, prior_team_weeks, matchup_positions)
    # Matchups tab's "Opp Avg" column - current season only, same as pa_factor
    # below (never prior-season, which has no live "Opp-Adjusted" toggle to
    # feed).
    opp_avg_excl = opponent_avg_excl_by_team(current_points, opponent, current_team_weeks, matchup_positions)

    recent_results = {"current_season": season, "prior_season": prior_season, "by_position": {}}
    for pos in matchup_positions:
        recent_results["by_position"][pos] = {
            team: {
                "current": {str(w): current_allowed.get((team, w, pos), 0.0) for w in current_team_weeks.get(team, [])},
                "prior": {str(w): prior_allowed.get((team, w, pos), 0.0) for w in prior_team_weeks.get(team, [])},
                "pa_factor": matchup_index.pa_factor.get(pos, {}).get(team, 1.0),
                "opp_avg_excl": opp_avg_excl.get(pos, {}).get(team, 0.0),
            }
            for team in all_nfl_teams
        }

    # Player-level points-against detail (Yahoo-style), current + prior season.
    points_against = {
        pos: {
            "current": points_against_detail(current_stats, season, pos, player_rules, is_home),
            "prior": points_against_detail(prior_stats, prior_season, pos, player_rules, prior_is_home),
        }
        for pos in offense_positions
    }
    if has_dst:
        points_against["DST"] = {
            "current": dst_points_against_detail(current_team_stats, schedules_current, is_home, season, dst_rules),
            "prior": dst_points_against_detail(prior_team_stats, prior_schedules, prior_is_home, prior_season, dst_rules),
        }
    # Rest-of-season schedule rows (current season only - the prior season's
    # already fully played) beneath each team's real completed weeks, so the
    # Points Against modal doesn't just stop at "now" - see
    # with_remaining_schedule's own docstring for the row shape.
    # Every week from week 1, not just the remaining ones: with_remaining_schedule
    # skips weeks a team already has a real entry for, so this only ADDS the rows a
    # team has no game in - the past BYE week, which used to leave an unexplained
    # gap in the modal's week numbering - alongside the future schedule rows.
    all_weeks = list(range(1, final_week + 1))
    prior_weeks = sorted({w for (_, w) in prior_opponent.keys()})
    for pos_detail in points_against.values():
        with_remaining_schedule(pos_detail["current"], all_nfl_teams, all_weeks, opponent, is_home)
        with_remaining_schedule(pos_detail["prior"], all_nfl_teams, prior_weeks, prior_opponent, prior_is_home)
    _log_checkpoint("recent_results_done")

    # --- player universe: every rostered player + every fetched free agent ---
    # No per-position cap - request ESPN's whole free-agent pool at each
    # position (1000 comfortably exceeds any real position's full player
    # count; ESPN just returns everyone it has rather than erroring past the
    # real count). A player used to be able to fall out of Rankings/Team
    # Strength/etc. entirely just for being a deep enough waiver name (see
    # the conversation this was built from - a size cap this small used to
    # hide legitimately-searched-for players like a deep WR3).
    _FA_POOL_SIZE = 1000
    free_agents_espn = {pos: client.get_free_agents(pos, _FA_POOL_SIZE) for pos in settings.positions}
    _log_checkpoint("free_agents_fetched")

    players_out: list[dict] = []
    players_ctx: dict[str, PlayerCtx] = {}
    espn_lineup_slot: dict[str, str] = {}
    ir_ids: set[str] = set()
    unmapped: list[dict] = []

    def _usage_stats_for_week(position, nfl_team, pid, week, game_final):
        """Raw counts (not pre-divided percentages) for the Rankings Stats
        tab's Snap %/Att %/Tgt % columns - the frontend pairs these with
        their team totals to derive BOTH a single-week % and a true season
        split (sum of numerators over weeks played / sum of denominators
        over those same weeks - not an average of weekly percentages, which
        would let a low-snap week count exactly as much as a full game and
        skew the season number). All six None for a week not yet played or
        a DST (no individual snap_counts row exists for the DST construct -
        same "no nflverse stat to source it from" precedent as DST's own
        xpr field above); team_rb_carries specifically stays None (not 0.0)
        for a team-week with zero real RB carries - see
        engine.faab_estimate.recent_carry_share's docstring for why that's
        a real 0/0, not a real 0% share. player_air_yards/team_air_yards
        follow the exact same raw-counts convention (air yard share) -
        sourced straight off player_stats (stats_index/team_air_yards,
        built alongside team_rb_carries/team_targets above), not a fresh
        pbp load - see xfp-usage-stats-implementation-plan.md's D5."""
        if not game_final.get((nfl_team, week), False) or position == "DST":
            return {
                "offense_snaps": None, "team_offense_snaps": None, "team_rb_carries": None, "team_targets": None,
                "player_air_yards": None, "team_air_yards": None,
            }
        pfr_id = gsis_to_pfr.get(pid)
        return {
            "offense_snaps": offense_snaps_index.get(pfr_id, {}).get(week) if pfr_id else None,
            "team_offense_snaps": team_offense_snaps.get((nfl_team, week)),
            "team_rb_carries": team_rb_carries.get((nfl_team, week)),
            "team_targets": team_targets.get((nfl_team, week)),
            "player_air_yards": stats_index.get(pid, {}).get(week, {}).get("receiving_air_yards"),
            "team_air_yards": team_air_yards.get((nfl_team, week)),
        }

    def _past_week_entry(p, pid, w):
        """One already-played week of a player's `weekly` array. The NFL team is the one on his real
        stat row for that week, not his CURRENT team (p.nfl_team): a player now without a team (an
        unsigned free agent like Aaron Rodgers) or traded mid-season otherwise looks up a game that
        never happened under the wrong/no team and loses every stat he actually accumulated."""
        row = actual_offense_by_id_week.get((pid, w))
        team = (row.get("team") if row else None) or p.nfl_team
        opp = opponent.get((team, w))
        return {
            "week": w, "opponent": opp, "home": is_home.get((team, w)),
            "kickoff": kickoff.get((team, w)),
            # index/rank use the SAME current-snapshot matchup_index
            # a future week's opponent gets looked up against below
            # (it's a single present-day snapshot per position/team,
            # not week-specific - see compute_matchup_index) - so
            # the Game Log's Opp cell colors a past matchup by how
            # tough that opponent grades out TODAY, not a null
            # (which the frontend was rendering as a flat neutral
            # amber for every played week regardless of opponent).
            # projected/sd/our_projected stay None - nothing to
            # project for a week that already happened.
            "index": matchup_index.index.get(p.position, {}).get(opp),
            "rank": matchup_index.rank.get(p.position, {}).get(opp),
            "projected": None, "sd": None,
            "our_projected": None,
            "actual": _actual_weekly_stats(p.position, team, pid, w, game_final, actual_offense_by_id_week, actual_dst_by_team_week, active_by_id_week, opponent, player_rules, ff_opp_by_id_week, kicker_xpts_by_id_week),
            "implied_total": (game_context.get((team, w)) or {}).get("implied_total"),
            "opponent_implied_total": (game_context.get((team, w)) or {}).get("opponent_implied_total"),
            "weather": None,
            **_usage_stats_for_week(p.position, team, pid, w, game_final),
        }

    def _register(p, fantasy_team_id: int | None):
        res = id_map.resolve(espn_id=p.espn_id, name=p.name, pos=p.position, team=p.nfl_team)
        if res.source == "unmapped":
            unmapped.append({"name": p.name, "pos": p.position, "team": p.nfl_team, "source": "espn"})

        ros_row = ros_lookup.get(res.id)
        weekly_row = weekly_lookup.get(res.id)
        ros_pos_rank = ros_row["ros_pos_rank"] if ros_row else None
        ros_pos_rank_snapshot = _resolve_ros_pos_rank_snapshot(ros_pos_rank, ros_pos_rank_snapshot_by_id.get(res.id))
        week_pos_rank = weekly_row["week_pos_rank"] if weekly_row else None
        # Applies to any player with an espn.com/nfl/injuries return-date
        # estimate, not just those sitting in a fantasy roster's IR slot -
        # the injury is real regardless of whether a fantasy owner has
        # actually moved them to IR (or rosters them at all).
        ir_return_week = ir_return_weeks_by_espn_id.get(p.espn_id)

        # One merged {week: points} dict, current week included. ESPN: see
        # the espn_future_projections fetch above for why the current week
        # comes from a separate ESPN call than every other week. Sleeper:
        # already resolved to res.id and already covers every week in one
        # pass (see the sleeper_future_projections fetch above), so there's
        # no second overlay to merge in.
        if projection_source == "sleeper":
            espn_weekly = dict(sleeper_future_projections.get(res.id, {}))
        else:
            espn_weekly = dict(espn_future_projections.get(p.espn_id, {}))
            if p.espn_projected_week is not None:
                espn_weekly[current_week] = p.espn_projected_week

        proj = project_player(
            position=p.position, nfl_team=p.nfl_team, ros_pos_rank=ros_pos_rank,
            injury_status=p.injury_status,
            curve=curve, matchup_index=matchup_index, current_week=current_week, final_week=final_week,
            reg_season_count=reg_season_count, opponent=opponent, cfg=val_cfg,
            espn_weekly_projections=espn_weekly, ir_return_week=ir_return_week,
            week_pos_rank=week_pos_rank, outcome_sd=outcome_sd,
        )

        players_ctx[res.id] = PlayerCtx(
            id=res.id, position=p.position, ros_total=proj.ros_total,
            weekly={wp.week: wp.projected for wp in proj.weekly},
        )
        if fantasy_team_id is not None:
            espn_lineup_slot[res.id] = p.lineup_slot or "BE"
            if p.lineup_slot in _IR_SLOTS:
                ir_ids.add(res.id)

        position_avg = curve.position_avg.get(p.position, 0.0)
        # This player's NFL team's own 1-32 "best remaining schedule" rank at
        # his position (see compute_schedule_strength) - None if that window
        # has no weeks left for his team (e.g. already past reg_season_count
        # for "reg"), same as any other not-yet-ranked field on this site.
        reg_schedule_rank = schedule_strength.rank.get("reg", {}).get(p.position, {}).get(p.nfl_team)
        playoff_schedule_rank = schedule_strength.rank.get("playoffs", {}).get(p.position, {}).get(p.nfl_team)
        players_out.append(
            {
                "id": res.id, "espn_id": p.espn_id, "fp_id": ros_row["fp_id"] if ros_row else None,
                "name": p.name, "position": p.position, "nfl_team": p.nfl_team,
                "bye": bye_weeks.get(p.nfl_team), "fantasy_team_id": fantasy_team_id,
                "lineup_slot": p.lineup_slot, "injury_status": p.injury_status,
                "zeroed_this_week": proj.zeroed_this_week, "zero_reason": proj.zero_reason,
                "ros_pos_rank": ros_pos_rank, "ros_pos_rank_snapshot": ros_pos_rank_snapshot,
                "rank_ave": ros_row["rank_ave"] if ros_row else None,
                "rank_std": ros_row["rank_std"] if ros_row else None, "week_pos_rank": week_pos_rank,
                "baseline_ppg": proj.baseline_ppg, "ros_total": proj.ros_total, "reg_total": proj.reg_total,
                "playoff_total": proj.playoff_total, "this_week": proj.this_week,
                "reg_schedule_rank": reg_schedule_rank, "playoff_schedule_rank": playoff_schedule_rank,
                "wtd_schedule_rank": schedule_strength.rank.get("wtd", {}).get(p.position, {}).get(p.nfl_team),
                "wtd_schedule_index": schedule_strength.avg_index.get("wtd", {}).get(p.position, {}).get(p.nfl_team),
                "reg_schedule_index": schedule_strength.avg_index.get("reg", {}).get(p.position, {}).get(p.nfl_team),
                "playoff_schedule_index": schedule_strength.avg_index.get("playoffs", {}).get(p.position, {}).get(p.nfl_team),
                "value_delta": None,
                "position_avg_ratio": (proj.baseline_ppg / position_avg) if position_avg else None,
                # project_player only ever projects weeks >= current_week
                # (see its own "5-step ROS valuation" docstring - it has no
                # reason to "project" a week that's already happened), so
                # proj.weekly alone never carries a played week's real stat
                # line. Past weeks (1..current_week-1) are built here
                # separately, straight from real per-week data (opponent/
                # home/kickoff/game_context are already computed off the
                # FULL season schedule, not just the remaining one, so
                # reusing them for a past week is safe) with no projected/
                # sd/espn_projected (nothing to project once it's already
                # happened) - just the real actual, when there is one (None
                # for a bye or a week with no stat row, same as any other
                # week). This is what powers the Game Log tab/chart AND
                # every FAAB "prior week" feature (prior_week_actual_points,
                # trailing_2_3_avg_points, season_avg_points in
                # _compute_faab_estimates below) - before this, a played
                # week fell out of `weekly` the moment current_week advanced
                # past it, silently starving both of real recent data.
                "weekly": [_past_week_entry(p, res.id, w) for w in range(1, current_week)] + [
                    {
                        "week": wp.week, "opponent": wp.opponent, "home": is_home.get((p.nfl_team, wp.week)),
                        "kickoff": kickoff.get((p.nfl_team, wp.week)),
                        "index": wp.index, "rank": wp.rank, "projected": wp.projected, "sd": wp.sd,
                        "our_projected": wp.our_projected,
                        "actual": _actual_weekly_stats(p.position, p.nfl_team, res.id, wp.week, game_final, actual_offense_by_id_week, actual_dst_by_team_week, active_by_id_week, opponent, player_rules, ff_opp_by_id_week, kicker_xpts_by_id_week),
                        # implied_total is this player's OWN team; opponent_implied_total
                        # is the team they're facing that week - for a DST, the opponent's
                        # number is the one that actually matters (how many points the
                        # offense they're facing is expected to put up), so the frontend
                        # picks whichever field fits the player's position rather than
                        # this always meaning "the number to headline".
                        "implied_total": (game_context.get((p.nfl_team, wp.week)) or {}).get("implied_total"),
                        "opponent_implied_total": (game_context.get((p.nfl_team, wp.week)) or {}).get("opponent_implied_total"),
                        # Only ever populated for the CURRENT week - see the
                        # weather_by_team comment above for why a future week
                        # is never worth fetching.
                        "weather": weather_by_team.get(p.nfl_team) if wp.week == current_week else None,
                        **_usage_stats_for_week(p.position, p.nfl_team, res.id, wp.week, game_final),
                    }
                    for wp in proj.weekly
                ],
                "espn_projected_total": p.espn_projected_total, "espn_projected_week": p.espn_projected_week,
                "percent_owned": p.percent_owned, "percent_owned_delta": p.percent_owned_delta,
                "percent_started": p.percent_started,
                "fp_week_pos_rank_label": weekly_row["pos_rank"] if weekly_row else None,
                "fp_week_projected_pts": weekly_row["r2p_pts"] if weekly_row else None,
            }
        )
        return res.id

    team_rosters: dict[int, list[str]] = {t.team_id: [] for t in espn_teams}
    for t in espn_teams:
        for p in t.roster:
            pid = _register(p, t.team_id)
            team_rosters[t.team_id].append(pid)
    free_agents_ctx: dict[str, list[PlayerCtx]] = {pos: [] for pos in settings.positions}
    for pos, players in free_agents_espn.items():
        for p in players:
            pid = _register(p, None)
            free_agents_ctx[pos].append(players_ctx[pid])

    # All-position ROS rank, for Rankings' default "Rank" column/sort -
    # distinct from ros_pos_rank (FantasyPros' positional rank, e.g. "WR12").
    # Prefer FantasyPros' own overall consensus (ros-overall.php) over our own
    # points-based ranking, which skews QB-heavy in standard scoring since it
    # ignores positional scarcity.
    if overall_lookup:
        for p in players_out:
            p["ros_overall_rank"] = overall_lookup.get(p["id"])
        _positional_ranks_from_overall(players_out)
    else:
        ranked = sorted((p for p in players_out if p["ros_pos_rank"] is not None), key=lambda p: p["ros_total"], reverse=True)
        for i, p in enumerate(ranked, start=1):
            p["ros_overall_rank"] = i
        for p in players_out:
            p.setdefault("ros_overall_rank", None)

    players_by_id = {p["id"]: p for p in players_out}

    # Per-play scoring breakdown for the player modal's expandable Game Log
    # row (see engine/play_log.py) - offense/kicker only, already-played
    # weeks only. Best-effort: play-by-play is a "nice to have" detail view,
    # never worth failing the whole pipeline over - a fetch/schema problem
    # just means no play-level breakdown for this build, same degrade-
    # gracefully pattern as espn_future_projections/ir_return_weeks above.
    # Each week's value is {"plays": [...scoring plays...], "incompletions":
    # [...targets with 0 points...], "zero_point_plays": [...real carries/
    # catches worth 0 points...]} - neither incompletions nor zero-point
    # plays are scoring plays (see incomplete_targets_for_player /
    # zero_point_plays_for_player), but both are still shown, as markers
    # rather than bars, so real usage (a stuffed goal-line carry, a drop)
    # stays visible on the same time axis instead of vanishing entirely.
    # "scoring_time_index"/"expected_scoring_time_index" (see engine/
    # play_log.py's scoring_time_index) are points-weighted centroids of
    # when this game's positive production happened - actual and expected
    # (xFP) respectively, same calc run on each list - or None when there
    # isn't enough of it to mean anything.
    game_log_plays_out: dict[str, dict[str, dict]] = {}
    if "pbp" not in skip:
        try:
            pbp_current = nd.play_by_play(season, current_season=season)
            # Expected-points twin of pbp_current (see engine/xfp_play_log.py) -
            # best-effort alongside it: a fetch/schema problem here shouldn't
            # take down the ACTUAL per-play breakdown above, so it's wrapped
            # in its own inner try rather than widening this outer except.
            pbp_exp_pass = pbp_exp_rush = None
            try:
                pbp_exp_pass = nd.ff_opportunity_pbp(season, "pbp_pass", current_season=season)
                pbp_exp_rush = nd.ff_opportunity_pbp(season, "pbp_rush", current_season=season)
            except Exception:
                logger.warning("ffopportunity pbp fetch failed - expected Game Log per-play breakdown disabled for this build", exc_info=True)
                warnings.append("ffopportunity pbp fetch failed; expected per-play Game Log breakdown unavailable this build")

            for w in range(1, weeks_played + 1):
                week_rows = list(pbp_current.filter(pl.col("season") == season, pl.col("week") == w).iter_rows(named=True))
                if not week_rows:
                    continue
                play_index = build_game_play_index(week_rows)
                game_durations = game_durations_by_game_id(week_rows)
                week_exp_pass_rows = (
                    list(pbp_exp_pass.filter(pl.col("week") == w).iter_rows(named=True)) if pbp_exp_pass is not None else []
                )
                week_exp_rush_rows = (
                    list(pbp_exp_rush.filter(pl.col("week") == w).iter_rows(named=True)) if pbp_exp_rush is not None else []
                )
                for p in players_out:
                    if p["position"] not in offense_positions:
                        continue
                    gsis_id = gsis_by_pid.get(p["id"])
                    plays_for_player = play_index.get(gsis_id) if gsis_id else None
                    if not plays_for_player:
                        continue
                    scoring_plays = scoring_plays_for_player(plays_for_player, gsis_id, player_rules)
                    incompletions = incomplete_targets_for_player(plays_for_player, gsis_id)
                    zero_point_plays = zero_point_plays_for_player(plays_for_player, gsis_id, player_rules)
                    if scoring_plays or incompletions or zero_point_plays:
                        game_id = plays_for_player[0].get("game_id")
                        duration = game_durations.get(game_id, 60.0)
                        # No per-play expected list for K/DST (ffopportunity has no
                        # model; K's expected points are a weekly figure, see
                        # engine/kicker_xpts.py), but this loop is already
                        # offense_positions-only, and
                        # gsis_id simply won't appear in week_exp_pass_rows/
                        # week_exp_rush_rows for a K - expected_plays_for_player
                        # degrades to an empty list, not an error.
                        expected_plays = expected_plays_for_player(
                            week_exp_pass_rows, week_exp_rush_rows, gsis_id, player_rules
                        )
                        game_log_plays_out.setdefault(p["id"], {})[str(w)] = {
                            "plays": scoring_plays, "incompletions": incompletions,
                            "zero_point_plays": zero_point_plays, "game_duration_min": round(duration, 2),
                            "expected_plays": expected_plays,
                            "scoring_time_index": scoring_time_index(scoring_plays, duration),
                            # Same calc, run on the EXPECTED per-play list
                            # (expected_plays_for_player - same {elapsed_min,
                            # points, ...} shape, so scoring_time_index needs
                            # no changes to accept it). Lets the frontend
                            # compare "when the points actually landed" against
                            # "when this player's own usage/opportunity was
                            # expected to produce" - actual skewing late while
                            # expected doesn't is garbage-time VARIANCE (a few
                            # plays hit); both skewing late means the usage
                            # itself (targets/carries) came late, e.g. a
                            # trailing team's game script, not just luck.
                            "expected_scoring_time_index": scoring_time_index(expected_plays, duration),
                        }
        except Exception:
            logger.warning("play-by-play fetch/processing failed - Game Log per-play breakdown disabled for this build", exc_info=True)
            warnings.append("Play-by-play fetch failed; per-play Game Log breakdown unavailable this build")
            game_log_plays_out = {}

    # Which week (if any) each player is on bye - the trigger for
    # optimal_lineup_for_week_with_bye_fill's streaming fill-in. Covers free
    # agents too, not just rostered players (harmless/unused there).
    bye_week_by_player: dict[str, int | None] = {pid: p["bye"] for pid, p in players_by_id.items()}
    _log_checkpoint("player_universe_built")

    # --- team strength ---

    team_ppw: dict[int, dict] = {}
    team_slot_ppw: dict[int, dict] = {}
    slot_labels: list[str] = []
    for t in espn_teams:
        roster_ids = team_rosters[t.team_id]
        team_ppw[t.team_id] = position_strength(
            roster_ids, players_ctx, weeks, settings.slots, settings.slot_eligibility, settings.positions,
            free_agents_ctx, bye_week_by_player,
        )
        team_slot_ppw[t.team_id], slot_labels = slot_strength(
            roster_ids, players_ctx, weeks, settings.slots, settings.slot_eligibility, free_agents_ctx, bye_week_by_player,
        )
    strength_by_team = rank_and_compare(team_ppw, settings.positions)
    slot_strength_by_team = rank_and_compare(team_slot_ppw, slot_labels)

    # Team-agnostic - a free agent's own value has nothing to do with which
    # roster is asking (see fa_pool_value's own docstring) - computed ONCE
    # for the whole pool, not per team the way the old lineup-delta engine's
    # fa_values() was. Every free agent gets starting_value=0 (never a
    # starter anywhere by definition) so players.json carries the same
    # three fields for rostered and unrostered players alike.
    fa_pool_values = fa_pool_value(free_agents_ctx, weeks)
    for fa_id, v in fa_pool_values.items():
        players_by_id[fa_id]["starting_value"] = v["starting_value"]
        players_by_id[fa_id]["depth_value"] = v["depth_value"]
        players_by_id[fa_id]["value_delta"] = v["value_delta"]
    fa_values_out: dict[str, float] = {fa_id: v["value_delta"] for fa_id, v in fa_pool_values.items()}
    # Week-by-week detail behind the player modal's NMD breakdown - kept for
    # every free agent fa_pool_value considered (it's cheap now, no lineup
    # re-optimization per candidate the way the old engine needed), not
    # filtered to "beats a real bar" the way the old per-team version was,
    # since there's no per-team bar to filter against anymore.
    fa_values_detail_out: dict[str, dict] = {fa_id: {"weekly": v["weekly"]} for fa_id, v in fa_pool_values.items()}

    teams_out = []
    team_values_by_team: dict[int, dict[str, dict]] = {}
    # {team_id_str: {free_agent_id: whole-roster before/after gain}} - filled per team by
    # pickups() below and read by _compute_faab_estimates' team_interest_for (see the
    # team_fa_gains_all comment). Percentile-bucketed into Low/Med/High THERE, relative
    # to this week's own spread of gains across the league.
    team_specific_fa_gains: dict[str, dict[str, float]] = {}
    for t in espn_teams:
        roster_ids = team_rosters[t.team_id]
        team_values = position_value_by_player(roster_ids, players_ctx, free_agents_ctx, weeks, settings.slots, settings.slot_eligibility)
        team_values_by_team[t.team_id] = team_values
        for pid, vals in team_values.items():
            players_by_id[pid]["starting_value"] = vals["starting_value"]
            players_by_id[pid]["depth_value"] = vals["depth_value"]
            players_by_id[pid]["value_delta"] = vals["value_delta"]

        depth_table: dict[str, list[dict]] = {pos: [] for pos in settings.positions}
        for pid in roster_ids:
            pos = players_by_id[pid]["position"]
            vals = team_values.get(pid, {"starting_value": 0.0, "depth_value": 0.0, "value_delta": 0.0, "weekly": []})
            depth_table.setdefault(pos, []).append(
                {
                    "id": pid,
                    "value_delta": vals["value_delta"],
                    "starting_value": vals["starting_value"],
                    "depth_value": vals["depth_value"],
                    # The replacement is picked FRESH each week - the best
                    # available free agent for whichever slot/position he's
                    # scored against that week (never a bench teammate under
                    # this calc - see position_value_by_player's own
                    # docstring), so it lives in the per-week list below, not
                    # as one season-long name at the top level.
                    "weekly": vals["weekly"],
                }
            )
        for pos_list in depth_table.values():
            pos_list.sort(key=lambda x: x["value_delta"], reverse=True)

        team_ir_ids = frozenset(pid for pid in roster_ids if pid in ir_ids)
        # The same pass that builds this team's suggested pickups also records the real
        # whole-roster before/after gain for EVERY free agent that helps this team -
        # the FAAB Lab's per-owner interest (team_interest_for) buckets exactly these,
        # so "who would want him" and "who should add him" can never disagree.
        team_fa_gains_all: dict[str, float] = {}
        pickup_list = pickups(
            roster_ids, players_ctx, team_values, free_agents_ctx,
            weeks, settings.slots, settings.slot_eligibility,
            strength_cfg["max_pickups"], ir_player_ids=team_ir_ids, all_gains=team_fa_gains_all,
        )
        team_specific_fa_gains[str(t.team_id)] = team_fa_gains_all

        other_rosters = {ot.team_id: team_rosters[ot.team_id] for ot in espn_teams if ot.team_id != t.team_id}
        targets = trade_targets(
            t.team_id, roster_ids, other_rosters, players_ctx, free_agents_ctx, weeks,
            settings.slots, settings.slot_eligibility, strength_cfg["max_trade_targets"],
            roster_size=settings.roster_size,
        )
        partner_summary = []
        for ot in espn_teams:
            if ot.team_id == t.team_id:
                continue
            my_deficit = min(settings.positions, key=lambda pos: strength_by_team[t.team_id][pos]["vs_avg"])
            their_surplus = max(settings.positions, key=lambda pos: strength_by_team[ot.team_id][pos]["vs_avg"])
            partner_summary.append({"partner_team_id": ot.team_id, "their_surplus": their_surplus, "your_surplus": my_deficit})

        teams_out.append(
            {
                "team_id": t.team_id, "name": t.team_name, "manager": t.manager,
                "wins": t.wins, "losses": t.losses, "points_for": t.points_for,
                "lineup_total_ros": lineup_total(roster_ids, players_ctx, weeks, settings.slots, settings.slot_eligibility),
                "position_strength": strength_by_team[t.team_id],
                "slot_strength": slot_strength_by_team[t.team_id],
                "slot_labels": slot_labels,
                "depth": depth_table, "pickups": pickup_list, "trade_targets": targets,
                "partner_summary": partner_summary,
            }
        )
    _log_checkpoint("team_strength_done")

    # --- lineups (every remaining week, so Start/Sit can show future weeks) ---
    all_week_lineups: dict[tuple[int, int], tuple[float, dict[str, str]]] = {}
    lineups_out: dict[str, dict] = {}
    past_weeks = list(range(1, current_week))
    past_lineups = client.get_past_lineups(past_weeks) if past_weeks else {}
    espn_started_by_team: dict[int, set[str]] = {}
    real_current_assignment: dict[int, dict[str, str]] = {}
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # A past week's box score can name a player who's since been dropped from
    # every roster and fallen out of the current top-N free-agent pull (see
    # get_free_agents' fa_size) - they're real and resolvable (box_scores
    # gives their name/position/team same as anyone else), just missing from
    # players_out's "current universe" of rostered + top free agents. Keyed
    # separately here (not appended to players_out) so this doesn't leak a
    # mostly-blank row into Rankings/Team Strength/Trade Calculator, which
    # all iterate players_out wholesale - only Schedule's past-week view,
    # which resolves a specific known id, ever looks here.
    unrostered_stub_players: dict[str, dict] = {}
    for t in espn_teams:
        roster_ids = team_rosters[t.team_id]
        weeks_out = {}
        for w in weeks:
            # Only FUTURE weeks stream a bye-week fill-in - the current
            # week's optimal lineup stays real-roster-only, since it's
            # compared directly against your actual ESPN lineup just below
            # (changes_vs_espn) and a free-agent suggestion there isn't
            # necessarily actionable (waivers may already be locked/processed
            # for a week already underway).
            if w > current_week:
                # fill_zero: a starter projected at 0 for a non-bye reason (Out/IR) is replaced by the best
                # waiver-wire player too, not just a byed one - he will not score, so the sim/Schedule
                # should assume a manager covers the slot.
                total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
                    roster_ids, players_ctx, free_agents_ctx, w, settings.slots, settings.slot_eligibility, bye_week_by_player,
                    fill_zero=True,
                )
            elif w == current_week:
                # The real-roster optimum stays what "changes vs your ESPN lineup" is compared against (a streamed
                # free agent there isn't necessarily actionable); the sim/means use the filled version, limited to
                # free agents whose game hasn't kicked off so nobody already locked is "added".
                _, real_current_assignment[t.team_id] = optimal_lineup_for_week(
                    roster_ids, players_ctx, w, settings.slots, settings.slot_eligibility
                )
                total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
                    roster_ids, players_ctx, free_agents_ctx, w, settings.slots, settings.slot_eligibility, bye_week_by_player,
                    fill_zero=True,
                    fa_eligible=lambda fa, _w=w: _fa_not_yet_started(players_by_id.get(fa.id, {}).get("nfl_team"), _w, kickoff, game_final, now_iso),
                )
            else:
                total, assignment = optimal_lineup_for_week(roster_ids, players_ctx, w, settings.slots, settings.slot_eligibility)
                streamed = set()
            all_week_lineups[(t.team_id, w)] = (total, assignment)
            started = set(assignment.values())
            bench = sorted(
                (pid for pid in roster_ids if pid not in started),
                key=lambda pid: players_by_id[pid]["espn_projected_week"] or 0, reverse=True,
            )
            # sum of starters' weekly variance -> sqrt for the team's weekly
            # SD - also the exact team_week_sd value used below for playoff
            # sim/win% input, written here too so the live tier (engine/
            # live.py) can rebuild that table straight from lineups.json
            # without redoing any projection work.
            sd_sq = sum(
                (next((wp["sd"] for wp in players_by_id[pid]["weekly"] if wp["week"] == w), 0.0)) ** 2
                for pid in assignment.values()
            )
            week_sd = sd_sq ** 0.5
            weeks_out[str(w)] = {"total": total, "sd": week_sd, "slots": assignment, "bench": bench, "streamed": sorted(streamed)}

        # "Changes vs. your ESPN lineup" only makes sense for the current week
        # - ESPN's actual lineup submission is a live, current-state snapshot,
        # not something set for future weeks. Only true bench<->start swaps
        # count: which specific starting slot a player occupies (RB vs the
        # flex slot) is not a "change" by itself - engine.lineup's tie-break
        # picks a natural-looking slot among equally-valuable options, but
        # it's still just a display preference, not a real lineup difference.
        # Pair each newly-started player with a newly-benched
        # player of the SAME position where possible, so a swap always tells a
        # coherent single-position story; only fall back across positions if
        # there's no same-position counterpart.
        our_started = set(real_current_assignment[t.team_id].values())
        espn_started = {pid for pid in roster_ids if espn_lineup_slot.get(pid, "BE") not in ("BE", "IR")}
        espn_started_by_team[t.team_id] = espn_started
        added = sorted(our_started - espn_started, key=lambda pid: players_by_id[pid]["this_week"], reverse=True)
        removed = list(espn_started - our_started)

        changes = []
        for optimal_pid in added:
            pos = players_by_id[optimal_pid]["position"]
            same_pos = [pid for pid in removed if players_by_id[pid]["position"] == pos]
            pool = same_pos or removed
            if not pool:
                break
            espn_pid = min(pool, key=lambda pid: players_by_id[pid]["this_week"])
            removed.remove(espn_pid)
            changes.append(
                {
                    "optimal": optimal_pid, "espn": espn_pid,
                    "delta": players_by_id[optimal_pid]["this_week"] - players_by_id[espn_pid]["this_week"],
                }
            )

        # Already-played weeks get ESPN's own real, submitted lineup (via
        # box_scores) instead of our computed-optimal one, so the Schedule
        # page's per-week detail reflects what actually happened rather than
        # what would have been best in hindsight.
        for w in past_weeks:
            entries = past_lineups.get((t.team_id, w))
            if not entries:
                continue
            by_base: dict[str, list[str]] = {}
            bench_ids: list[str] = []
            points_by_pid: dict[str, float] = {}
            total = 0.0
            for e in entries:
                res = id_map.resolve(espn_id=e.espn_id, name=e.name, pos=e.position, team=e.nfl_team)
                if res.id not in players_by_id:
                    unrostered_stub_players[res.id] = {
                        "id": res.id, "name": e.name, "position": e.position, "nfl_team": e.nfl_team,
                    }
                points_by_pid[res.id] = e.points
                if e.lineup_slot in _PAST_LINEUP_BENCH_SLOTS:
                    bench_ids.append(res.id)
                    continue
                base = _PAST_LINEUP_SLOT_BASE.get(e.lineup_slot, e.lineup_slot)
                by_base.setdefault(base, []).append(res.id)
                total += e.points
            slots_assignment = {}
            for base, pids in by_base.items():
                if len(pids) == 1:
                    slots_assignment[base] = pids[0]
                else:
                    for i, pid in enumerate(pids, start=1):
                        slots_assignment[f"{base}{i}"] = pid
            weeks_out[str(w)] = {
                "total": total, "slots": sort_slot_instances(slots_assignment), "bench": bench_ids,
                "streamed": [], "actual": True, "points": points_by_pid,
            }

        lineups_out[str(t.team_id)] = {"weeks": weeks_out, "changes_vs_espn": changes}

    # Not a team - see unrostered_stub_players above. Every real key above is
    # a str(team_id), so this can't collide with one.
    lineups_out["_unrostered_players"] = unrostered_stub_players

    # --- matchups.json (points-allowed index table) ---
    matchups_out = {
        pos: {
            team: {
                "index": matchup_index.index[pos][team],
                "rank": matchup_index.rank[pos][team],
                "allowed_ppg": matchup_index.allowed_ppg[pos][team],
                "l5_allowed_ppg": matchup_index.l5_allowed_ppg[pos][team],
                "adjusted_allowed_ppg": matchup_index.adjusted_allowed_ppg.get(pos, {}).get(team, matchup_index.allowed_ppg[pos][team]),
                "pa_factor": matchup_index.pa_factor.get(pos, {}).get(team, 1.0),
            }
            for team in matchup_index.index[pos]
        }
        for pos in matchup_positions
    }
    # "_expected" (leading underscore - not a real position, same convention
    # as lineups_out's own "_unrostered_players" above): the Matchups page's
    # "Expected" selector reads this sibling structure instead when active,
    # same per-(pos,team) shape as the real one, just never populated for K
    # or DST (no ffopportunity model for either - see
    # expected_matchup_positions above) - docs/js/matchups.js hides the
    # selector entirely for a position missing here.
    matchups_out["_expected"] = {
        pos: {
            team: {
                "index": expected_matchup_index.index[pos][team],
                "rank": expected_matchup_index.rank[pos][team],
                "allowed_ppg": expected_matchup_index.allowed_ppg[pos][team],
                "l5_allowed_ppg": expected_matchup_index.l5_allowed_ppg[pos][team],
                "adjusted_allowed_ppg": expected_matchup_index.adjusted_allowed_ppg.get(pos, {}).get(team, expected_matchup_index.allowed_ppg[pos][team]),
                "pa_factor": expected_matchup_index.pa_factor.get(pos, {}).get(team, 1.0),
            }
            for team in expected_matchup_index.index[pos]
        }
        for pos in expected_matchup_positions
    }
    _log_checkpoint("lineups_and_matchups_json_done")

    # --- standings ---
    espn_matchups = client.get_matchups()

    # Per-team, per-week projected total mean/SD - used as the win-probability
    # input for every not-yet-current, not-yet-played matchup (the current
    # week gets a more precise LIVE version instead, see team_live_mean_sd
    # just below), and again as simulate_playoffs' own per-week input -
    # computed once, shared by both. SD is read straight back from
    # lineups.json's own per-week "sd" (computed above, in the lineups loop)
    # so the live tier can rebuild this exact table from that file alone,
    # without redoing any projection work.
    team_week_mean: dict[tuple[int, int], float] = {}
    team_week_sd: dict[tuple[int, int], float] = {}
    for t in espn_teams:
        for w in weeks:
            wtotal, _ = all_week_lineups[(t.team_id, w)]
            team_week_mean[(t.team_id, w)] = wtotal
            team_week_sd[(t.team_id, w)] = lineups_out[str(t.team_id)]["weeks"][str(w)]["sd"]
    _log_checkpoint("standings_prep_done")

    # --- live win probability (current week only) - see
    # engine.standings_stage.live_team_mean_sd's own docstring for the exact
    # blend derivation and its live-verification against a real in-game ESPN
    # projection. week_started gates the live blend on whether the current
    # week has actually kicked off (ingest.nfl_data.week_for_kickoff), so a
    # nightly run before kickoff doesn't show a spurious 0-0 "(live)" score
    # on the Schedule page (see standings_outputs' own docstring).
    _log_checkpoint("before_live_status_fetch")
    live_status_by_espn_id = client.get_live_week_player_status(current_week)
    _log_checkpoint("live_status_fetched")
    remaining_frac_by_team = fetch_remaining_game_fraction()
    _log_checkpoint("scoreboard_fetch_done")
    week_started = nd.week_for_kickoff(datetime.now(timezone.utc), schedules_current, season) == current_week
    team_live_mean_sd, live_points_by_team, _live_projected_by_team = standings_stage.live_team_mean_sd(
        players_by_id, espn_started_by_team, current_week, live_status_by_espn_id, remaining_frac_by_team,
        fa_pool=standings_stage.build_fa_pool(players_by_id),
    )
    _log_checkpoint("live_win_pct_inputs_built")

    sim_paths_out: dict = {}
    scenarios_out: dict = {}
    schedule_out, standings_out = standings_stage.standings_outputs(
        espn_teams, espn_matchups, settings, sim_cfg, current_week,
        team_week_mean, team_week_sd, team_live_mean_sd, live_points_by_team,
        week_started=week_started, paths_out=sim_paths_out, scenarios_out=scenarios_out,
    )
    division_count = len(set(settings.divisions.keys()) & {t.division_id for t in espn_teams})

    # --- meta ---
    for pid, entries in players_by_id.items():
        # ros_total is only ever computed over the PROJECTED weeks (see
        # project_player's weeks = range(current_week, final_week+1)) - a
        # played week's entry in "weekly" (see above) has projected=None by
        # design, nothing to include in this sum.
        weekly_sum = sum(w["projected"] for w in entries["weekly"] if w["projected"] is not None)
        if abs(weekly_sum - entries["ros_total"]) > 0.01:
            warnings.append(f"player {pid} weekly sum {weekly_sum:.2f} != ros_total {entries['ros_total']:.2f}")
    if unmapped:
        warnings.append(f"{len(unmapped)} players unmapped to nflverse ids")

    # Mean current-week projected SD per position, across every rostered/
    # free-agent player already in players_out - the fallback SD the live
    # tier (engine/live.py) uses for a starter it finds on an ESPN live
    # roster but that isn't in this build's own players.json (added/promoted
    # after this run), which has no per-player projection of its own to read
    # an SD from.
    _sd_by_pos: dict[str, list[float]] = {}
    for p in players_out:
        wp = next((w for w in p["weekly"] if w["week"] == current_week), None)
        if wp is not None and wp["sd"] is not None:
            _sd_by_pos.setdefault(p["position"], []).append(wp["sd"])
    position_week_sd = {pos: sum(vals) / len(vals) for pos, vals in _sd_by_pos.items()}

    generated_at = datetime.now(timezone.utc).isoformat()
    stage = "refresh" if "faab" in skip else "full"
    # Carry forward every stage NOT touched by this run (see run_league's own
    # docstring) - a refresh run must not erase the last real "full"/"faab"
    # timestamp just because it didn't touch either this time.
    last_updates = dict(prior_last_updates or {})
    last_updates[stage] = generated_at
    if stage == "full":
        last_updates["faab"] = generated_at

    meta = {
        "slug": slug,
        # The real ESPN league id behind this site league - lets client JS
        # pick "my league" out of cross-league pooled data (e.g. the FAAB
        # bid_distribution dot-plot's source_league_id per bid) without
        # hardcoding any one league, generalizing beyond just The O League.
        "league_id": cfg["league_id"],
        "season": season, "current_week": current_week, "weeks_played": weeks_played,
        "weeks_complete": weeks_complete, "final_week": final_week,
        # "full" writes every output (including faab_estimates.json); "refresh"
        # is run_league with faab skipped - see run_league's own docstring.
        # The gameday "live" stage never calls run_league at all (see
        # engine/live.py), so it's not a possible value here.
        "stage": stage,
        "last_updates": last_updates,
        "position_week_sd": position_week_sd,
        "reg_season_count": reg_season_count, "generated_at": generated_at,
        "rankings_source": rankings_source, "curve_seasons": val_cfg["curve_seasons"],
        "positions": settings.positions,
        "slots": settings.slots, "slot_eligibility": {k: sorted(v) for k, v in settings.slot_eligibility.items()},
        "playoff_team_count": settings.playoff_team_count,
        # Real total roster cap (starting slots + BE + IR) - read by the
        # Trade Calculator (docs/js/trade.js's applyRosterConstraints) to
        # know when a trade forces a cut.
        "roster_size": settings.roster_size,
        "division_count": division_count,
        "teams": [
            {"team_id": t.team_id, "name": t.team_name, "manager": t.manager, "abbrev": t.abbrev, "division": settings.divisions.get(t.division_id, str(t.division_id))}
            for t in espn_teams
        ],
        "warnings": warnings,
        "settings": {
            "matchup_dampening": val_cfg["matchup_dampening"],
            "pa_basis": val_cfg["pa_basis"],
            "pa_l5_weight": val_cfg["pa_l5_weight"],
            "pa_prior_season_weeks": val_cfg["pa_prior_season_weeks"],
            "division_winners_first": sim_cfg["division_winners_first"],
            "playoff_reseed": bool(sim_cfg.get("playoff_reseed", False)),
            "seeding_raw": sim_cfg.get("seeding_raw", {}),
            "projection_source": projection_source,
        },
        "settings_sheet_id": settings_sheet_id,
        "settings_overrides_applied": settings_overrides,
    }

    # Gated on the week's actual KICKOFF instant, not just whether today's
    # calendar date has reached that week's first game day (see
    # ingest/nfl_data.py's week_for_kickoff vs. week_for_date) - an earlier
    # date-only version compared UTC's "today" against nflverse's Eastern-
    # dated gameday, which rolled over up to ~5 hours early every evening
    # (UTC crosses midnight at 7-8pm Eastern) and could fire
    # _faab_week_override before that day's game had even kicked off, let
    # alone the calendar day it's on. See the conversation this was built
    # from (a real prod case: FAAB showed week 3 while it was still
    # Wednesday evening Central, a full day before week 2's Thursday
    # opener).
    # Players currently on waivers (not instant-add free agents) and when each
    # clears - still "available" (fantasy_team_id stays None), the site just
    # labels them "On Waivers (Thu)". None on every other player.
    try:
        waiver_clears = client.get_waiver_clear_times()
    except Exception as exc:
        logger.warning("failed to fetch waiver status/clear times: %s", exc)
        waiver_clears = None
    for p in players_out:
        p["on_waivers"] = bool(waiver_clears) and p["fantasy_team_id"] is None and p["espn_id"] in waiver_clears
        p["waiver_clears"] = waiver_clears[p["espn_id"]] if p["on_waivers"] else None
    # The league's regular waiver-run weekday(s) - lets Rankings split "On
    # Waivers" into clears-at-the-weekly-run vs. clears-early (off-cycle).
    try:
        meta["waiver_process_days"] = client.get_waiver_process_days()
    except Exception as exc:
        logger.warning("failed to fetch waiver process days: %s", exc)
        meta["waiver_process_days"] = []

    if "faab" not in skip:
        faab_week_started = nd.week_for_kickoff(datetime.now(timezone.utc), schedules_current, season)
        faab_current_week = _faab_week_override(current_week, faab_week_started)
        _log_checkpoint("before_faab_estimates")
        try:
            faab_estimates_out = _compute_faab_estimates(
                cfg, client, players_out, season, faab_current_week, team_rosters, team_specific_fa_gains,
                snap_pct_index, gsis_to_pfr, stats_index, team_rb_carries, gsis_by_pid,
                waiver_espn_ids=set(waiver_clears) if waiver_clears is not None else None,
            )
        except Exception as exc:
            logger.warning("faab_model: estimate computation failed, writing empty faab_estimates.json: %s", exc)
            faab_estimates_out = {}
        _log_checkpoint("faab_estimates_done")

    faab_league_out = None
    faab_estimate_log = None
    if "faab" not in skip:
        try:
            faab_league_out, faab_estimate_log = _compute_faab_league(
                cfg, client, players_out, season, current_week,
                faab_estimates=faab_estimates_out, prior_estimate_log=prior_faab_log, faab_week=faab_current_week,
            )
        except Exception as exc:
            logger.warning("faab_league: history build failed, skipping faab_league.json this run: %s", exc)

    result = {
        "meta.json": meta,
        "players.json": players_out,
        "teams.json": teams_out,
        "lineups.json": lineups_out,
        "matchups.json": matchups_out,
        "standings.json": standings_out,
        "sim_paths.json": sim_paths_out,
        # Exact clinch/elimination table - empty (so the file is just {}) until two or fewer regular-season weeks remain.
        "scenarios.json": scenarios_out,
        "recent_results.json": recent_results,
        "points_against.json": points_against,
        "schedule.json": schedule_out,
        "fa_values.json": fa_values_out,
        "fa_values_detail.json": fa_values_detail_out,
        "unmapped.json": unmapped,
    }
    # Static between data pulls (tools/history/*), cheap to rebuild, so every
    # stage that runs run_league just recomputes it; absent when the league
    # has no raw history yet.
    try:
        injury_by_week, _ = build_injury_indices(
            nd.injuries(season, current_season=season), nd.rosters_weekly(season, current_season=season)
        )
        annotate_missed_games(players_out, injury_by_week, weeks_complete)
    except Exception as exc:
        logger.warning("missed-game annotations skipped (injury history unavailable): %s", exc)
        annotate_missed_games(players_out, {}, weeks_complete)

    history_out = load_history(cfg["slug"], cfg.get("history"))
    if history_out is not None:
        result["history.json"] = history_out
    if "pbp" not in skip:
        result["game_log_plays.json"] = game_log_plays_out
    if "faab" not in skip:
        result["faab_estimates.json"] = faab_estimates_out
    if faab_league_out is not None:
        result["faab_league.json"] = faab_league_out
    if faab_estimate_log is not None:
        result["faab_estimate_log.json"] = faab_estimate_log
    return result


def _load_prior_players(out_dir: Path, season: int) -> list[dict] | None:
    """This league's own players.json from the LAST run, already sitting in
    out_dir before this run overwrites it (see update.yml's "Restore
    site-data baseline into docs/data" step) - or None if there isn't one
    yet, or it's from a different (older) season, whose ROS ranks are for a
    different player pool entirely and have nothing useful to carry
    forward. Feeds run_league's prior_players -> ros_pos_rank_snapshot."""
    try:
        prior_meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
        if prior_meta.get("season") != season:
            return None
        return json.loads((out_dir / "players.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, KeyError):
        return None


def _load_prior_faab_log(out_dir: Path) -> dict | None:
    """This league's faab_estimate_log.json from the last run (restored from the
    site-data baseline - see _load_prior_players), None if there isn't one."""
    try:
        return json.loads((out_dir / "faab_estimate_log.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _load_json_or_none(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _load_prior_last_updates(out_dir: Path) -> dict[str, str] | None:
    """Same "read off disk before this run overwrites it" pattern as
    _load_prior_players, for meta.json's own last_updates dict - unlike
    prior_players, a season rollover doesn't invalidate this (a timestamp is
    a timestamp regardless of which season it was for), so there's no
    season check here."""
    try:
        return json.loads((out_dir / "meta.json").read_text(encoding="utf-8")).get("last_updates")
    except (OSError, json.JSONDecodeError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--league", default=None, help="league slug; omit to run every configured league")
    parser.add_argument("--out", default="docs/data")
    parser.add_argument(
        "--skip", default="", help="comma-separated outputs to skip: faab,pbp (see run_league's docstring)"
    )
    args = parser.parse_args()

    out_root = Path(args.out)
    configs = load_all_league_configs()
    if args.league:
        configs = [c for c in configs if c["slug"] == args.league]
    skip = frozenset(s.strip() for s in args.skip.split(",") if s.strip())

    leagues_index = []
    any_failed = False
    for cfg in configs:
        try:
            prior_players = _load_prior_players(out_root / cfg["slug"], cfg["season"])
            prior_last_updates = _load_prior_last_updates(out_root / cfg["slug"])
            prior_faab_log = _load_prior_faab_log(out_root / cfg["slug"])
            files = run_league(cfg, skip=skip, prior_players=prior_players, prior_last_updates=prior_last_updates, prior_faab_log=prior_faab_log)
        except Exception:
            logger.exception("league %s failed", cfg["slug"])
            any_failed = True
            continue

        out_dir = out_root / cfg["slug"]
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            files["odds_history.json"] = odds_history.merge(
                cfg["season"],
                _load_json_or_none(out_dir / "odds_history.json"),
                _load_json_or_none(Path("data/history") / cfg["slug"] / "odds_history_seed.json"),
                odds_history.snapshot_from_build(files["meta.json"], files["standings.json"]),
            )
        except Exception:
            logger.exception("odds_history for %s skipped", cfg["slug"])
        for filename, data in files.items():
            with open(out_dir / filename, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        # A stale live.json (from a gameday live tick, see engine/live.py)
        # left over from a now-past week would otherwise still get read by
        # the frontend as if it were current - this full/refresh run just
        # wrote a fresh meta.json/schedule.json/standings.json for the REAL
        # current week, so any live.json for an earlier week is definitely
        # stale and gets removed rather than left to mislead the site.
        live_path = out_dir / "live.json"
        if live_path.exists():
            try:
                live_week = json.loads(live_path.read_text(encoding="utf-8")).get("week")
            except (json.JSONDecodeError, OSError):
                live_week = None
            if live_week is None or live_week < files["meta.json"]["current_week"]:
                live_path.unlink()
        leagues_index.append(
            {
                "slug": cfg["slug"], "name": cfg["name"], "season": cfg["season"],
                "scoring_format": cfg["scoring_format"], "positions": files["meta.json"]["positions"],
            }
        )
        logger.info("wrote %s", out_dir)

    out_root.mkdir(parents=True, exist_ok=True)
    with open(out_root / "leagues.json", "w", encoding="utf-8") as f:
        json.dump(leagues_index, f, ensure_ascii=False)

    # nflverse's own per-dataset release timestamps as of this run - lets a
    # later "refresh" stage's gate (tools/nflverse_freshness.py) tell whether
    # nflverse has actually published anything new since this build, rather
    # than firing on a fixed clock offset. Best-effort: a fetch failure here
    # just means fewer tags recorded, never worth failing the whole build.
    with open(out_root / "sources.json", "w", encoding="utf-8") as f:
        json.dump({"nflverse": nflverse_freshness.read_timestamps(), "ingested_at": datetime.now(timezone.utc).isoformat()}, f, ensure_ascii=False)

    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
