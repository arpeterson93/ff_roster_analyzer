"""ESPN adapter implementing ingest.base.LeagueClient over espn_api."""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import time
from datetime import datetime, timezone

from espn_api.football import League as EspnLeague
from espn_api.football import Player as EspnPlayer

from ingest import nfl_data as nd
from ingest.base import FantasyTeam, LeagueSettings, Matchup, PastLineupEntry, RosterPlayer, sort_positions, sort_slots

logger = logging.getLogger(__name__)

# get_past_lineups/get_future_espn_projections can each fire dozens of
# requests in a tight loop (one-two per remaining/past week) - a short
# pause between them avoids looking like burst/bot traffic to whatever
# WAF sits in front of espn.com, which a 2026-09-10 live run showed can
# soft-block a request (HTTP 202, empty body) after enough of a burst.
_REQUEST_PACING_SEC = 0.4

# get_live_week_player_status's box_scores() call goes through espn_api's own
# requests.get() (see espn_api/requests/espn_requests.py), which passes no
# timeout at all - a WAF soft-block here (the same real risk documented in
# ingest/espn_scoreboard.py, hit live on this exact endpoint family) can hang
# the whole pipeline indefinitely instead of failing fast. Bounded via a
# throwaway thread since we can't pass a timeout into the library call
# itself. One attempt only, not a retry loop like espn_scoreboard.py's - that
# pattern fits a fast-failing 403, not a hang; retrying a hang just
# compounds the wait for the same likely outcome.
_LIVE_STATUS_TIMEOUT_SEC = 15

_NON_STARTING_SLOTS = {"BE", "IR", "", "IR", "Rookie"}

# Static per ESPN's own slot vocabulary (espn_api.football.constant.POSITION_MAP).
# Composite labels ("RB/WR", "RB/WR/TE") are eligible for exactly the positions
# named in the label; "OP" is a full superflex slot; "D/ST" is its own position.
_SLOT_ELIGIBILITY = {
    "QB": {"QB"},
    "TQB": {"QB"},
    "RB": {"RB"},
    "RB/WR": {"RB", "WR"},
    "WR": {"WR"},
    "WR/TE": {"WR", "TE"},
    "TE": {"TE"},
    "OP": {"QB", "RB", "WR", "TE"},
    "D/ST": {"DST"},
    "K": {"K"},
    "RB/WR/TE": {"RB", "WR", "TE"},
}

_ESPN_POS_TO_CANON = {"D/ST": "DST"}


def _canon_pos(pos: str) -> str:
    return _ESPN_POS_TO_CANON.get(pos, pos)


# No real per-position cap - ESPN just returns everyone it has at a position
# once the requested size exceeds the real count, so this only needs to
# safely exceed any position's true full player count (see the conversation
# this was built from - a small cap here used to hide legitimately-searched-
# for deep players, like a deep WR3, from Rankings/Team Strength entirely).
_FA_SIZE_BY_POS = {"QB": 1000, "RB": 1000, "WR": 1000, "TE": 1000, "K": 1000, "DST": 1000}

# Every-position free-agent pool for get_future_espn_projections - one call
# covering everyone (see that method), so this needs to be roughly as deep
# as the full multi-position pool _FA_SIZE_BY_POS now targets, not the old
# small per-position caps summed.
_FUTURE_PROJECTIONS_FA_SIZE = 3000


def _iso_utc(epoch_ms) -> str | None:
    if not epoch_ms:
        return None
    return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class EspnClient:
    def __init__(self, league_id: int, season: int, credentials: dict[str, str] | None = None):
        espn_s2 = swid = None
        if credentials:
            espn_s2 = os.environ.get(credentials["espn_s2"])
            swid = os.environ.get(credentials["swid"])
        self._league = EspnLeague(league_id=league_id, year=season, espn_s2=espn_s2, swid=swid)
        self._ownership_delta_cache: dict[int, float] | None = None

    def get_settings(self) -> LeagueSettings:
        s = self._league.settings
        slots = {
            label: count
            for label, count in s.position_slot_counts.items()
            if label not in _NON_STARTING_SLOTS and count > 0
        }
        slots = sort_slots(slots)  # canonical QB, RB, WR, TE, FLEX, DST, K - ESPN's own order is arbitrary
        slot_eligibility = {}
        for label in slots:
            if label not in _SLOT_ELIGIBILITY:
                raise ValueError(f"unknown ESPN roster slot {label!r}; add it to _SLOT_ELIGIBILITY")
            slot_eligibility[label] = _SLOT_ELIGIBILITY[label]
        positions = sort_positions({pos for elig in slot_eligibility.values() for pos in elig})

        # Unlike `slots` above, the raw dict includes BE/IR - the real total
        # roster cap (Trade Calculator needs this to know when a trade
        # forces a cut - see docs/js/trade.js's applyRosterConstraints).
        roster_size = sum(s.position_slot_counts.values())

        scoring_items = [
            {"id": item["id"], "abbr": item["abbr"], "points": item["points"]} for item in s.scoring_format
        ]

        return LeagueSettings(
            name=s.name,
            season=self._league.year,
            current_week=self._league.current_week,
            reg_season_count=s.reg_season_count,
            final_week=max(int(k) for k in s.matchup_periods),
            playoff_team_count=s.playoff_team_count,
            seed_tie_rule=s.playoff_seed_tie_rule,
            tie_rule=s.tie_rule,
            divisions=dict(s.division_map),
            slots=slots,
            slot_eligibility=slot_eligibility,
            roster_size=roster_size,
            scoring_items=scoring_items,
            positions=positions,
        )

    def _ownership_deltas(self) -> dict[int, float]:
        """ESPN's own {espn_id: percentChange} - the same "% change" number
        shown on their site, straight from the raw API (espn_api's Player/
        BoxPlayer wrappers don't expose it, so this bypasses them). Fetched
        once per client and cached; ~1000+ players in a single fast request."""
        if self._ownership_delta_cache is None:
            filters = {"players": {"limit": 3000, "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
            headers = {"x-fantasy-filter": json.dumps(filters)}
            data = self._league.espn_request.league_get(params={"view": "kona_player_info"}, headers=headers)
            self._ownership_delta_cache = {
                row["player"]["id"]: row["player"]["ownership"]["percentChange"]
                for row in data.get("players", [])
                if row.get("player", {}).get("ownership", {}).get("percentChange") is not None
            }
        return self._ownership_delta_cache

    def _week_projected_points(self, p, week: int) -> float | None:
        """The CURRENT WEEK's specific projection, or None if ESPN hasn't
        published one for this player - never projected_avg_points (a
        season-long average that doesn't reflect this week's injury status,
        bye, or matchup; e.g. an OUT player's avg stays nonzero even though
        their actual week-N projection correctly drops to ~0)."""
        week_stats = (getattr(p, "stats", None) or {}).get(week)
        if week_stats and week_stats.get("projected_points") is not None:
            return float(week_stats["projected_points"])
        # BoxPlayer (free agents, already queried for a specific week) carries
        # the value directly as a top-level attribute instead of via .stats.
        direct = getattr(p, "projected_points", None)
        return float(direct) if direct is not None else None

    def _roster_player(self, p, fantasy_team_id: int | None) -> RosterPlayer:
        pos = _canon_pos(p.position)
        return RosterPlayer(
            espn_id=p.playerId,
            name=p.name,
            position=pos,
            nfl_team=nd.normalize_team(p.proTeam),
            fantasy_team_id=fantasy_team_id,
            lineup_slot=getattr(p, "lineupSlot", None) or getattr(p, "slot_position", None),
            eligible_slots=list(getattr(p, "eligibleSlots", []) or []),
            injury_status=p.injuryStatus or "ACTIVE",
            injured=bool(p.injured),
            percent_owned=float(p.percent_owned or 0.0),
            percent_owned_delta=self._ownership_deltas().get(p.playerId),
            percent_started=float(p.percent_started or 0.0),
            espn_projected_total=float(p.projected_total_points or 0.0),
            espn_projected_week=self._week_projected_points(p, self._league.current_week),
        )

    def get_teams(self) -> list[FantasyTeam]:
        teams = []
        for t in self._league.teams:
            manager = t.owners[0].get("firstName", t.team_name) if t.owners else t.team_name
            teams.append(
                FantasyTeam(
                    team_id=t.team_id,
                    team_name=t.team_name,
                    manager=manager,
                    abbrev=t.team_abbrev,
                    division_id=t.division_id,
                    wins=t.wins,
                    losses=t.losses,
                    ties=t.ties,
                    points_for=t.points_for,
                    points_against=t.points_against,
                    roster=[self._roster_player(p, t.team_id) for p in t.roster],
                )
            )
        return teams

    def get_matchups(self) -> list[Matchup]:
        settings = self.get_settings()
        matchups: list[Matchup] = []
        for week in range(1, settings.final_week + 1):
            time.sleep(_REQUEST_PACING_SEC)
            for m in self._league.scoreboard(week=week):
                # espn_api's Matchup has NO away_team attribute at all for a
                # playoff bye (only home_team is set), so a plain m.away_team
                # raised AttributeError the moment ESPN rolled to week 15 -
                # which stalled every run and left the site on the old week.
                home, away = getattr(m, "home_team", None), getattr(m, "away_team", None)
                if not hasattr(home, "team_id") or not hasattr(away, "team_id"):
                    continue  # bye (or an unresolved slot) in a playoff bracket
                played = week < self._league.current_week
                matchups.append(
                    Matchup(
                        week=week,
                        home_team_id=home.team_id,
                        away_team_id=away.team_id,
                        home_score=m.home_score if played else None,
                        away_score=m.away_score if played else None,
                        played=played,
                    )
                )
        return matchups

    def get_free_agents(self, position: str, size: int | None = None) -> list[RosterPlayer]:
        espn_pos = "D/ST" if position == "DST" else position
        size = size or _FA_SIZE_BY_POS.get(position, 50)
        players = self._league.free_agents(size=size, position=espn_pos)
        return [self._roster_player(p, None) for p in players]

    def get_past_lineups(self, weeks: list[int]) -> dict[tuple[int, int], list[PastLineupEntry]]:
        """Real, ESPN-set lineup + actual points for each already-played week,
        via box_scores - a historical per-week snapshot, unlike get_teams()'s
        live current-roster lineupSlot (which only reflects right now).
        box_scores only covers week <= current_week, so later weeks are
        silently skipped rather than erroring."""
        result: dict[tuple[int, int], list[PastLineupEntry]] = {}
        player_team_cache: dict[int, int] = {}
        for week in weeks:
            if week >= self._league.current_week:
                continue
            time.sleep(_REQUEST_PACING_SEC)
            for box in self._league.box_scores(week=week, player_team_cache=player_team_cache):
                # box.home_team/away_team are Team OBJECTS by the time box_scores
                # returns them (League.box_scores replaces the raw teamId int with
                # the real Team instance from self.teams before returning) - None
                # only for an actual bye. Team has no __eq__/__hash__ override, so
                # keying the result dict by the object itself (as this used to do)
                # produced a dict this method's own caller could never look anything
                # up in: pipeline.py looks up by the plain int team_id everywhere
                # else, and `Team_instance == some_int` is always False. Confirmed
                # live - this silently made "actual past-week lineup" data
                # unavailable for every team/week, not just early ones.
                for team, lineup in ((box.home_team, box.home_lineup), (box.away_team, box.away_lineup)):
                    if team is None:
                        continue
                    result[(team.team_id, week)] = [
                        PastLineupEntry(
                            espn_id=bp.playerId,
                            name=bp.name,
                            position=_canon_pos(bp.position),
                            nfl_team=nd.normalize_team(bp.proTeam),
                            lineup_slot=bp.slot_position,
                            points=float(bp.points or 0.0),
                        )
                        for bp in lineup
                    ]
        return result

    def get_live_week_player_status(self, week: int) -> dict[int, tuple[float, bool]]:
        """{espn_id: (points_so_far, game_completed)} for the given week's
        live box scores. game_completed is espn_api's own ~3-hours-past-
        kickoff heuristic (BoxPlayer.game_played == 100) - lets a live
        matchup win-probability read collapse a finished player's remaining
        uncertainty to 0 without needing minute-by-minute polling; an
        in-progress or not-yet-started player keeps their full projected SD.

        Empty dict on any failure, including a timeout (see
        _LIVE_STATUS_TIMEOUT_SEC above) - the caller (engine/pipeline.py)
        already treats that identically to fetch_remaining_game_fraction's
        own empty-dict failure case: every player falls back to their full
        pregame projection for this build, the existing safe default,
        rather than the whole pipeline run stalling on a WAF hang."""
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            boxes = executor.submit(self._league.box_scores, week=week).result(timeout=_LIVE_STATUS_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - covers concurrent.futures.TimeoutError too
            logger.warning("get_live_week_player_status: failed (%s) - live in-game blending disabled for this build", exc)
            return {}
        finally:
            # wait=False: if this timed out, the submitted call is still
            # running in that thread (Python can't force-kill it) - don't
            # block pipeline shutdown waiting for a hang that may never
            # resolve. The orphaned thread dies on its own once the
            # underlying request eventually returns, errors, or the process exits.
            executor.shutdown(wait=False)

        result: dict[int, tuple[float, bool]] = {}
        for box in boxes:
            for lineup in (box.home_lineup, box.away_lineup):
                for bp in lineup:
                    result[bp.playerId] = (float(bp.points or 0.0), bp.game_played == 100)
        return result

    def get_future_espn_projections(self, weeks: list[int]) -> dict[int, dict[int, float]]:
        """ESPN's own per-week projection (not our proprietary one) for
        every given week, covering both rostered and free-agent players -
        {espn_id: {week: projected_points}}. Two requests per week rather
        than one per roster slot/position:
        - Rostered: one mRoster?scoringPeriodId=<week> request covers every
          team's whole roster at once. Built from the raw response by hand
          (bypassing League.load_roster_week, which mutates
          league.teams[*].roster in place) so this can never leave shared
          state pointing at some other week for whichever call happens to
          run after this one (get_teams() in particular).
        - Free agents: one free_agents(week=<week>) call with no position
          filter, same filterSlotIds:[] trick get_waiver_status_espn_ids
          already relies on to get every position back in a single request
          instead of one call per position."""
        result: dict[int, dict[int, float]] = {}
        for week in weeks:
            found_this_week = 0
            try:
                data = self._league.espn_request.league_get(params={"view": "mRoster", "scoringPeriodId": week})
                sample_entry = None
                for team_data in data.get("teams", []):
                    for entry in team_data.get("roster", {}).get("entries", []):
                        if sample_entry is None:
                            sample_entry = entry
                        p = EspnPlayer(entry, self._league.year)
                        proj = self._week_projected_points(p, week)
                        if proj is not None:
                            result.setdefault(p.playerId, {})[week] = proj
                            found_this_week += 1
                if found_this_week == 0 and sample_entry is not None:
                    # Nothing usable this week even though rosters came back -
                    # log one raw entry's stats array so a live run pinpoints
                    # exactly which key/shape assumption is wrong (e.g. no
                    # statSourceId==1 row for this scoringPeriodId at all,
                    # meaning ESPN just hasn't published that far out yet,
                    # vs. a shape this parsing doesn't expect).
                    raw_player = sample_entry.get("playerPoolEntry", {}).get("player") or sample_entry.get("player", {})
                    logger.warning(
                        "get_future_espn_projections: week %s - 0 rostered players had a usable projection; "
                        "sample player %r stats=%r",
                        week, raw_player.get("fullName"), raw_player.get("stats"),
                    )
            except Exception:
                logger.warning("get_future_espn_projections: week %s rostered-roster fetch failed", week, exc_info=True)

            time.sleep(_REQUEST_PACING_SEC)
            try:
                fa_found = 0
                for p in self._league.free_agents(week=week, size=_FUTURE_PROJECTIONS_FA_SIZE):
                    proj = self._week_projected_points(p, week)
                    if proj is not None:
                        result.setdefault(p.playerId, {})[week] = proj
                        fa_found += 1
                found_this_week += fa_found
            except Exception:
                logger.warning("get_future_espn_projections: week %s free-agent fetch failed", week, exc_info=True)

            logger.info("get_future_espn_projections: week %s - %s players with a projection", week, found_this_week)
            time.sleep(_REQUEST_PACING_SEC)
        return result

    def get_faab_season_transactions(self, season: int, weeks: list[int], *, cents_scale: bool) -> list[dict]:
        """Every waiver/free-agent transaction for `weeks` of `season`, raw
        (pre-collapse/classify) - reuses tools.faab_history.pull_o_league_bids's
        own per-week fetch so live rows are shaped exactly like the frozen
        history's. One ESPN request per week; a week that fails is skipped."""
        from tools.faab_history.pull_o_league_bids import fetch_week

        rows: list[dict] = []
        for week in weeks:
            rows.extend(fetch_week(self._league, season, week, cents_scale=cents_scale))
        return rows

    def get_acquisition_budget(self) -> float | None:
        """This season's real FAAB budget (acquisitionSettings.acquisitionBudget), None if unavailable."""
        data = self._league.espn_request.league_get(params={"view": "mSettings"})
        budget = (data.get("settings", {}).get("acquisitionSettings", {}) or {}).get("acquisitionBudget")
        return float(budget) if budget else None

    def get_waiver_process_days(self) -> list[str]:
        """Weekdays the league's regular waiver run processes, e.g. ["THURSDAY"]
        (acquisitionSettings.waiverProcessDays, verified live 2026-12-04). A
        player whose waiverProcessDate falls on any other day clears off-cycle
        (a mid-week drop's own waiverHours window), before the next regular run."""
        data = self._league.espn_request.league_get(params={"view": "mSettings"})
        days = (data.get("settings", {}).get("acquisitionSettings", {}) or {}).get("waiverProcessDays") or []
        return [str(d).upper() for d in days]

    def get_waiver_status_espn_ids(self) -> set[int]:
        """ESPN ids of players currently on waivers - see get_waiver_clear_times."""
        return set(self.get_waiver_clear_times())

    def get_waiver_clear_times(self) -> dict[int, str | None]:
        """ESPN ids of players currently on waivers (need a FAAB claim to
        add) rather than true free agents (instant, no-bid add). The status
        this actually needs lives on the raw player-list ROW returned by
        kona_player_info, not on the nested "player" object (espn_api's own
        wrappers don't expose it at all) - verified live 2026-09-10: 280
        FREEAGENT / 20 WAIVERS out of the first 300 by %owned."""
        filters = {
            "players": {
                "filterStatus": {"value": ["FREEAGENT", "WAIVERS"]},
                "filterSlotIds": {"value": []},
                "limit": 3000,
                "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
                "sortDraftRanks": {"sortPriority": 100, "sortAsc": True, "value": "STANDARD"},
            }
        }
        headers = {"x-fantasy-filter": json.dumps(filters)}
        data = self._league.espn_request.league_get(
            params={"view": "kona_player_info", "scoringPeriodId": self._league.current_week}, headers=headers
        )
        # waiverProcessDate (epoch ms, verified live 2026-10-23) is when this
        # player clears waivers; returned as an ISO-8601 UTC string.
        return {
            row["player"]["id"]: _iso_utc(row.get("waiverProcessDate"))
            for row in data.get("players", [])
            if row.get("status") == "WAIVERS"
        }
