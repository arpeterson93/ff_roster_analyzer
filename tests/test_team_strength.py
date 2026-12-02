import pytest

from engine.team_strength import (
    PlayerCtx,
    _apply_roster_constraints,
    fa_pool_value,
    lineup_total,
    lineup_total_with_streaming,
    optimal_lineup_for_week_with_bye_fill,
    pickups,
    position_strength,
    position_value_by_player,
    position_value_matrix,
    position_value_team_total,
    rank_and_compare,
    slot_strength,
    trade_targets,
)

SLOTS = {"RB": 2}
ELIGIBILITY = {"RB": {"RB"}}
WEEKS = [1, 2]


def _player(pid, pos, ppw):
    return PlayerCtx(id=pid, position=pos, ros_total=ppw * len(WEEKS), weekly={w: ppw for w in WEEKS})


def test_lineup_total_sums_over_weeks():
    players = {"rb1": _player("rb1", "RB", 20.0), "rb2": _player("rb2", "RB", 10.0)}
    total = lineup_total(["rb1", "rb2"], players, WEEKS, SLOTS, ELIGIBILITY)
    assert total == pytest.approx(60.0)  # (20+10) * 2 weeks


def test_position_value_by_player_starter_scored_against_best_available_fa():
    # rb1 starts (the only RB slot); rb2 is bench. Both scored against the
    # single available free agent - rb1 as a STARTER (starting_value),
    # rb2 as DEPTH (depth_value, floored at 0 if he'd lose to the FA too).
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=40.0, weekly={1: 20.0, 2: 20.0}),
        "rb2": PlayerCtx(id="rb2", position="RB", ros_total=13.0, weekly={1: 5.0, 2: 8.0}),
    }
    free_agents = {"RB": [PlayerCtx(id="fa1", position="RB", ros_total=12.0, weekly={1: 6.0, 2: 6.0})]}
    result = position_value_by_player(["rb1", "rb2"], players, free_agents, weeks, slots, eligibility)
    # rb1 starts every week, scored against fa1 (6 pts both weeks).
    assert result["rb1"]["starting_value"] == pytest.approx((20 - 6) + (20 - 6))
    assert result["rb1"]["depth_value"] == pytest.approx(0.0)
    assert [w["replacement_id"] for w in result["rb1"]["weekly"]] == ["fa1", "fa1"]
    # rb2 never starts (rb1 always wins the lone slot) - depth-scored against
    # fa1 too, floored at 0 since he's below fa1 both weeks (5<6, but 8>6).
    assert result["rb2"]["starting_value"] == pytest.approx(0.0)
    assert result["rb2"]["depth_value"] == pytest.approx(0.0 + (8 - 6))


def test_position_value_by_player_replacement_is_always_a_free_agent_never_a_teammate():
    # Unlike the old lineup-delta engine, a starter's replacement level is
    # ALWAYS the best free agent for his slot - even when a real bench
    # teammate exists and outscores that free agent every week.
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1]
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={1: 20.0}),
        "rb2": PlayerCtx(id="rb2", position="RB", ros_total=15.0, weekly={1: 15.0}),  # strong bench teammate
    }
    free_agents = {"RB": [PlayerCtx(id="fa_weak", position="RB", ros_total=2.0, weekly={1: 2.0})]}
    result = position_value_by_player(["rb1", "rb2"], players, free_agents, weeks, slots, eligibility)
    assert result["rb1"]["weekly"][0]["replacement_id"] == "fa_weak"
    assert result["rb1"]["starting_value"] == pytest.approx(18.0)  # 20 - fa_weak's 2, not 20 - rb2's 15


def test_position_value_by_player_true_bye_excluded_entirely():
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {"rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={1: 20.0, 2: 0.0})}
    result = position_value_by_player(["rb1"], players, {}, weeks, slots, eligibility)
    assert result["rb1"]["weekly"][1] == {"week": 2, "starting_value": 0.0, "depth_value": 0.0, "replacement_id": None}


def test_position_value_by_player_sums_match_position_value_matrix():
    # Direct invariant: position_value_matrix is now a thin wrapper that
    # sums this per-player breakdown by position - the two must agree.
    slots = {"RB": 1, "WR": 1, "FLEX": 1}
    eligibility = {"RB": {"RB"}, "WR": {"WR"}, "FLEX": {"RB", "WR"}}
    weeks = [1, 2, 3]
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=60.0, weekly={1: 20.0, 2: 22.0, 3: 18.0}),
        "rb2": PlayerCtx(id="rb2", position="RB", ros_total=30.0, weekly={1: 10.0, 2: 11.0, 3: 9.0}),
        "wr1": PlayerCtx(id="wr1", position="WR", ros_total=45.0, weekly={1: 15.0, 2: 16.0, 3: 14.0}),
        "wr2": PlayerCtx(id="wr2", position="WR", ros_total=15.0, weekly={1: 5.0, 2: 4.0, 3: 6.0}),
    }
    free_agents = {
        "RB": [PlayerCtx(id="fa_rb", position="RB", ros_total=24.0, weekly={1: 8.0, 2: 8.0, 3: 8.0})],
        "WR": [PlayerCtx(id="fa_wr", position="WR", ros_total=21.0, weekly={1: 7.0, 2: 7.0, 3: 7.0})],
    }
    team = ["rb1", "rb2", "wr1", "wr2"]
    by_player = position_value_by_player(team, players, free_agents, weeks, slots, eligibility)
    by_position = position_value_matrix(team, players, free_agents, weeks, slots, eligibility)
    for pos in ("RB", "WR"):
        starting_sum = sum(v["starting_value"] for pid, v in by_player.items() if players[pid].position == pos)
        depth_sum = sum(v["depth_value"] for pid, v in by_player.items() if players[pid].position == pos)
        assert starting_sum == pytest.approx(by_position[pos]["starting_value"])
        assert depth_sum == pytest.approx(by_position[pos]["depth_value"])


def test_position_strength_attributes_flex_to_real_position():
    slots = {"RB": 1, "FLEX": 1}
    eligibility = {"RB": {"RB"}, "FLEX": {"RB", "WR"}}
    players = {
        "rb1": _player("rb1", "RB", 20.0),
        "rb2": _player("rb2", "RB", 15.0),  # fills the FLEX slot
        "wr1": _player("wr1", "WR", 5.0),
    }
    ppw = position_strength(["rb1", "rb2", "wr1"], players, WEEKS, slots, eligibility, ["RB", "WR"], {}, {})
    assert ppw["RB"] == pytest.approx(35.0)  # both RBs start (one via FLEX), attributed to RB
    assert ppw["WR"] == pytest.approx(0.0)


def test_slot_strength_reranks_by_that_weeks_points_not_optimizer_column():
    slots = {"WR": 2}
    eligibility = {"WR": {"WR"}}
    weeks = [1, 2]
    players = {
        "wr_a": PlayerCtx(id="wr_a", position="WR", ros_total=25.0, weekly={1: 20.0, 2: 5.0}),
        "wr_b": PlayerCtx(id="wr_b", position="WR", ros_total=25.0, weekly={1: 10.0, 2: 15.0}),
    }
    result, labels = slot_strength(["wr_a", "wr_b"], players, weeks, slots, eligibility, {}, {})
    assert labels == ["WR1", "WR2"]
    # WR1 = the stronger performer each week (20, then 15) -> avg 17.5
    assert result["WR1"] == pytest.approx(17.5)
    # WR2 = the weaker performer each week (10, then 5) -> avg 7.5
    assert result["WR2"] == pytest.approx(7.5)


def test_slot_strength_unfilled_instance_contributes_zero():
    slots = {"WR": 2}
    eligibility = {"WR": {"WR"}}
    weeks = [1]
    players = {"wr_a": PlayerCtx(id="wr_a", position="WR", ros_total=10.0, weekly={1: 10.0})}
    result, labels = slot_strength(["wr_a"], players, weeks, slots, eligibility, {}, {})
    assert result["WR1"] == pytest.approx(10.0)
    assert result["WR2"] == pytest.approx(0.0)


def test_bye_fill_replaces_only_the_byed_slot():
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    week = 3
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={3: 0.0}),  # on bye
        "fa1": PlayerCtx(id="fa1", position="RB", ros_total=8.0, weekly={3: 6.0}),
    }
    free_agents = {"RB": [players["fa1"]]}
    total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
        ["rb1"], players, free_agents, week, slots, eligibility, {"rb1": 3}
    )
    assert assignment["RB"] == "fa1"
    assert streamed == {"fa1"}
    assert total == pytest.approx(6.0)


def test_bye_fill_never_displaces_a_non_bye_starter():
    # fa1 projects HIGHER than rb1, but rb1 isn't on bye - streaming is only
    # a fill-in for a confirmed bye gap, never a "take the best player"
    # optimizer that would bench a real, healthy starter.
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    week = 3
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={3: 10.0}),
        "fa1": PlayerCtx(id="fa1", position="RB", ros_total=25.0, weekly={3: 15.0}),
    }
    free_agents = {"RB": [players["fa1"]]}
    total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
        ["rb1"], players, free_agents, week, slots, eligibility, {}
    )
    assert assignment["RB"] == "rb1"
    assert streamed == set()
    assert total == pytest.approx(10.0)


def test_bye_fill_does_not_double_book_the_same_free_agent():
    slots = {"RB": 2}
    eligibility = {"RB": {"RB"}}
    week = 3
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={3: 0.0}),
        "rb2": PlayerCtx(id="rb2", position="RB", ros_total=18.0, weekly={3: 0.0}),
        "fa1": PlayerCtx(id="fa1", position="RB", ros_total=10.0, weekly={3: 8.0}),
        "fa2": PlayerCtx(id="fa2", position="RB", ros_total=6.0, weekly={3: 4.0}),
    }
    free_agents = {"RB": [players["fa1"], players["fa2"]]}
    total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
        ["rb1", "rb2"], players, free_agents, week, slots, eligibility, {"rb1": 3, "rb2": 3}
    )
    assert streamed == {"fa1", "fa2"}
    assert set(assignment.values()) == {"fa1", "fa2"}
    assert total == pytest.approx(12.0)


def test_fill_zero_replaces_a_non_bye_zero_projection_but_only_when_asked():
    # rb1 projects 0 this week but is NOT on bye (an injury designation): off by default, replaced with fill_zero.
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={3: 0.0}),
        "fa1": PlayerCtx(id="fa1", position="RB", ros_total=8.0, weekly={3: 6.0}),
    }
    free_agents = {"RB": [players["fa1"]]}
    total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(["rb1"], players, free_agents, 3, slots, eligibility, {})
    assert assignment["RB"] == "rb1" and streamed == set() and total == pytest.approx(0.0)
    replaced: dict[str, str] = {}
    total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
        ["rb1"], players, free_agents, 3, slots, eligibility, {}, fill_zero=True, replaced_out=replaced
    )
    assert assignment["RB"] == "fa1" and streamed == {"fa1"} and total == pytest.approx(6.0)
    assert replaced == {"rb1": "fa1"}


def test_fill_zero_skips_ineligible_free_agents_and_healthy_starters():
    slots = {"RB": 2}
    eligibility = {"RB": {"RB"}}
    players = {
        "rb1": PlayerCtx(id="rb1", position="RB", ros_total=20.0, weekly={3: 0.0}),
        "rb2": PlayerCtx(id="rb2", position="RB", ros_total=18.0, weekly={3: 9.0}),
        "fa1": PlayerCtx(id="fa1", position="RB", ros_total=10.0, weekly={3: 8.0}),  # game already started
        "fa2": PlayerCtx(id="fa2", position="RB", ros_total=6.0, weekly={3: 4.0}),
    }
    free_agents = {"RB": [players["fa1"], players["fa2"]]}
    total, assignment, streamed = optimal_lineup_for_week_with_bye_fill(
        ["rb1", "rb2"], players, free_agents, 3, slots, eligibility, {}, fill_zero=True, fa_eligible=lambda fa: fa.id != "fa1"
    )
    assert set(assignment.values()) == {"rb2", "fa2"}
    assert streamed == {"fa2"}
    assert total == pytest.approx(13.0)


def test_rank_and_compare():
    team_ppw = {1: {"RB": 30.0}, 2: {"RB": 10.0}, 3: {"RB": 20.0}}
    result = rank_and_compare(team_ppw, ["RB"])
    assert result[1]["RB"]["rank"] == 1
    assert result[2]["RB"]["rank"] == 3
    assert result[3]["RB"]["vs_avg"] == pytest.approx(0.0)  # league avg is 20


def test_streaming_backfills_a_lone_kickers_bye_week():
    k_slots = {"K": 1}
    k_eligibility = {"K": {"K"}}
    weeks = [1, 2]
    # The only rostered kicker is on bye in week 2 (0 projected).
    players = {"k1": PlayerCtx(id="k1", position="K", ros_total=10.0, weekly={1: 10.0, 2: 0.0})}
    backup_fa = PlayerCtx(id="k_fa", position="K", ros_total=16.0, weekly={1: 8.0, 2: 8.0})
    free_agents = {"K": [backup_fa]}

    plain = lineup_total(["k1"], players, weeks, k_slots, k_eligibility)
    streamed = lineup_total_with_streaming(["k1"], players, free_agents, weeks, k_slots, k_eligibility)
    assert plain == pytest.approx(10.0)  # week 2 scores 0, nothing fills the bye
    assert streamed == pytest.approx(18.0)  # week1 k1(10) + week2 streamed FA(8)


def test_fa_pool_value_leave_one_out_credits_the_best_fa_against_the_second_best():
    # The single best FA at a position must be compared against someone
    # ELSE, not himself - otherwise he'd always score exactly 0.
    free_agents = {
        "RB": [
            PlayerCtx(id="fa_best", position="RB", ros_total=20.0, weekly={1: 20.0}),
            PlayerCtx(id="fa_second", position="RB", ros_total=12.0, weekly={1: 12.0}),
        ]
    }
    result = fa_pool_value(free_agents, [1])
    assert result["fa_best"]["depth_value"] == pytest.approx(8.0)  # 20 - fa_second's 12
    assert result["fa_best"]["weekly"][0]["replacement_id"] == "fa_second"
    # fa_second is compared against fa_best (the only OTHER RB) - he's worse, floored at 0.
    assert result["fa_second"]["depth_value"] == pytest.approx(0.0)
    assert result["fa_second"]["starting_value"] == pytest.approx(0.0)  # never a starter, by definition


def test_fa_pool_value_scales_by_depth_weight():
    free_agents = {
        "RB": [
            PlayerCtx(id="fa_a", position="RB", ros_total=20.0, weekly={1: 20.0}),
            PlayerCtx(id="fa_b", position="RB", ros_total=10.0, weekly={1: 10.0}),
        ]
    }
    result = fa_pool_value(free_agents, [1], depth_weight=0.5)
    assert result["fa_a"]["value_delta"] == pytest.approx(0.5 * 10.0)  # 0.5 * (20 - 10)


def test_fa_pool_value_never_widens_to_flex_stays_position_only():
    # A separate WR pool never enters an RB's comparison - fa_pool_value only
    # ever takes a free_agents_by_pos dict, no slots/eligibility, so there's
    # no FLEX concept for it to widen into in the first place.
    free_agents = {
        "RB": [PlayerCtx(id="fa_rb", position="RB", ros_total=10.0, weekly={1: 10.0})],
        "WR": [PlayerCtx(id="fa_wr", position="WR", ros_total=50.0, weekly={1: 50.0})],
    }
    result = fa_pool_value(free_agents, [1])
    # fa_rb is the ONLY RB - no other RB to compare against (best_other
    # defaults to 0), so his full raw value counts regardless of the much
    # higher-scoring WR sitting in a different position bucket.
    assert result["fa_rb"]["depth_value"] == pytest.approx(10.0)


def test_pickups_prefers_same_position_drop_over_unrelated_bench_player():
    # A weak kicker plus an unrelated, even-weaker bench WR: a strong FA
    # kicker should suggest dropping the weak KICKER, not the bench WR
    # (keeping two kickers while cutting an unrelated skill player).
    slots = {"K": 1, "WR": 1}
    eligibility = {"K": {"K"}, "WR": {"WR"}}
    weeks = [1, 2]
    players = {
        "k_weak": _player("k_weak", "K", 5.0),
        "wr_bench": _player("wr_bench", "WR", 1.0),
    }
    strong_fa_k = _player("k_strong", "K", 15.0)
    free_agents = {"K": [strong_fa_k]}
    team_values = position_value_by_player(["k_weak", "wr_bench"], players, free_agents, weeks, slots, eligibility)
    result = pickups(["k_weak", "wr_bench"], players, team_values, free_agents, weeks, slots, eligibility, max_pickups=5)
    assert len(result) == 1
    assert result[0]["add"] == "k_strong"
    assert result[0]["drop"] == "k_weak"


def test_pickups_excludes_fa_that_does_not_beat_the_weakest_droppable():
    players = {"rb1": _player("rb1", "RB", 20.0), "rb2": _player("rb2", "RB", 15.0)}
    weak_fa = _player("fa_weak", "RB", 1.0)
    free_agents = {"RB": [weak_fa]}
    team_values = position_value_by_player(["rb1", "rb2"], players, free_agents, WEEKS, SLOTS, ELIGIBILITY)
    result = pickups(["rb1", "rb2"], players, team_values, free_agents, WEEKS, SLOTS, ELIGIBILITY, max_pickups=5)
    assert result == []


def test_pickups_excludes_ir_players_from_the_droppable_pool():
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {
        "rb1": _player("rb1", "RB", 20.0),  # the starter
        "rb2": _player("rb2", "RB", 3.0),  # the obvious drop, but on IR
    }
    strong_fa = _player("fa_strong", "RB", 30.0)
    free_agents = {"RB": [strong_fa]}
    team_values = position_value_by_player(["rb1", "rb2"], players, free_agents, weeks, slots, eligibility)
    result = pickups(
        ["rb1", "rb2"], players, team_values, free_agents, weeks, slots, eligibility,
        max_pickups=5, ir_player_ids=frozenset(["rb2"]),
    )
    # rb2 (the real drop candidate) is unavailable - rb1 must be named instead.
    assert len(result) == 1
    assert result[0]["drop"] == "rb1"


def test_pickups_does_not_recommend_dropping_a_negative_value_starter_for_a_worse_fa():
    # A thin-replacement position (QB) can push a real starter's cumulative
    # starting_value negative even though he's clearly the best full-season
    # option - here a different streamer edges him out by 1 point each week
    # (best_available is re-picked fresh per week), leaving qb1's summed
    # starting_value negative despite him crushing every single free agent
    # on every OTHER week. The old direct value_delta compare would have
    # recommended swapping qb1 for one of these streamers (fa_pool_value's
    # leave-one-out depth_value credits a streamer's one spike week as full
    # value_delta >= 0, beating qb1's negative number) even though actually
    # starting that streamer full-time is a huge net loss. The before/after
    # whole-roster total must reject every one of them.
    slots = {"QB": 1}
    eligibility = {"QB": {"QB"}}
    weeks = [1, 2, 3]
    qb1 = PlayerCtx(id="qb1", position="QB", ros_total=66.0, weekly={1: 22.0, 2: 24.0, 3: 20.0})
    fa_x = PlayerCtx(id="fa_x", position="QB", ros_total=33.0, weekly={1: 23.0, 2: 5.0, 3: 5.0})
    fa_y = PlayerCtx(id="fa_y", position="QB", ros_total=35.0, weekly={1: 5.0, 2: 25.0, 3: 5.0})
    fa_z = PlayerCtx(id="fa_z", position="QB", ros_total=31.0, weekly={1: 5.0, 2: 5.0, 3: 21.0})
    players = {"qb1": qb1}
    free_agents = {"QB": [fa_x, fa_y, fa_z]}
    team_values = position_value_by_player(["qb1"], players, free_agents, weeks, slots, eligibility)
    assert team_values["qb1"]["value_delta"] < 0  # the exact bug scenario this test guards against
    result = pickups(["qb1"], players, team_values, free_agents, weeks, slots, eligibility, max_pickups=5)
    assert result == []


def test_pickups_excludes_free_agents_with_zero_ros_total():
    # A free agent projected for exactly 0 points every remaining week (off
    # an NFL roster, practice squad, retired, etc. - the free-agent pool
    # isn't capped to a handful of relevant names anymore, so plenty of
    # these turn up) must never be suggested, whatever the before/after math
    # says - see pickups()'s own comment for the exact live bug this guards:
    # a real kicker's cumulative value going negative (same thin-replacement
    # dynamic as the QB test above) let a completely dead kicker "win" by
    # doing nothing, since doing nothing nets out to 0 rather than a penalty.
    slots = {"K": 1}
    eligibility = {"K": {"K"}}
    weeks = [1, 2, 3]
    k1 = PlayerCtx(id="k1", position="K", ros_total=24.0, weekly={1: 8.0, 2: 8.0, 3: 8.0})
    hot_fa = PlayerCtx(id="hot_fa", position="K", ros_total=27.0, weekly={1: 9.0, 2: 9.0, 3: 9.0})
    dead_fa = PlayerCtx(id="dead_fa", position="K", ros_total=0.0, weekly={1: 0.0, 2: 0.0, 3: 0.0})
    players = {"k1": k1}
    free_agents = {"K": [hot_fa, dead_fa]}
    team_values = position_value_by_player(["k1"], players, free_agents, weeks, slots, eligibility)
    assert team_values["k1"]["value_delta"] < 0  # the exact bug scenario this test guards against
    result = pickups(["k1"], players, team_values, free_agents, weeks, slots, eligibility, max_pickups=5)
    assert all(c["add"] != "dead_fa" for c in result)


def test_pickups_does_not_credit_a_bystander_for_a_candidate_leaving_the_wire():
    # Regression test for a real live bug: a FLEX slot's replacement bar
    # (best_available, see position_value_by_player) is the single best
    # free agent across every flex-eligible position COMBINED, shared by
    # whichever teammate actually claims FLEX that week - regardless of
    # that teammate's own position. Computing `before` against the
    # original pool and `after` against the pool with the candidate
    # removed used to lower that SHARED bar for every OTHER flex-eligible
    # teammate too, crediting them for "the candidate left the wire" even
    # though they're not involved in the swap at all and their own score
    # never changed. rb2 here claims FLEX in both snapshots (12 always
    # beats x's 8) and wr1 claims WR1 in both (18 always beats x's 8) -
    # neither one's role or score ever changes, so neither one's own
    # starting_value should either, regardless of whether x is added.
    #
    # rb1=20 (clear RB1), wr1=18 (clear WR1), rb2=12 (claims FLEX), y=1
    # (bench WR, the weakest droppable - about to be cut). One free agent,
    # x=8 (WR) - never outscores rb2 or wr1, so he can never actually
    # displace either of them from their slot; he can only ever affect the
    # BAR, not who's claimed, isolating the bug from any real reshuffling.
    #
    # Hand-computed expected gain (shared pool = {WR: [y]}, x removed, y
    # added, used for BOTH before and after - see pickups()'s own
    # docstring): rb1 (20-0=20), wr1 (18-1=17, y sets the bar), rb2
    # (12-1=11, y sets the bar) are IDENTICAL in both snapshots. The only
    # real difference is x's own depth_value once rostered (8 - 1 = 7,
    # value_delta = 0.5*7 = 3.5) replacing y's (now washed out to 0 via
    # his own self-comparison in the shared pool). gain = 3.5 exactly - not
    # the ~17.5-20 a shared/shifting bar would produce.
    slots = {"RB": 1, "WR": 1, "RB/WR/TE": 1}
    eligibility = {"RB": {"RB"}, "WR": {"WR"}, "RB/WR/TE": {"RB", "WR", "TE"}}
    weeks = [1]
    players = {
        "rb1": _wk("rb1", "RB", {1: 20.0}),
        "rb2": _wk("rb2", "RB", {1: 12.0}),
        "wr1": _wk("wr1", "WR", {1: 18.0}),
        "y": _wk("y", "WR", {1: 1.0}),
    }
    free_agents = {"WR": [PlayerCtx(id="x", position="WR", ros_total=8.0, weekly={1: 8.0})]}
    team_values = position_value_by_player(["rb1", "rb2", "wr1", "y"], players, free_agents, weeks, slots, eligibility)
    result = pickups(["rb1", "rb2", "wr1", "y"], players, team_values, free_agents, weeks, slots, eligibility, max_pickups=5)
    matches = [c for c in result if c["add"] == "x"]
    assert len(matches) == 1
    assert matches[0]["drop"] == "y"
    assert matches[0]["gain"] == pytest.approx(3.5)


# --- trade_targets fairness ratio: both sides > 0 alone lets through wildly
# lopsided "trades" - see the conversation this was built from. Now scored
# by position_value_team_total (points above replacement), not a lineup-
# total delta - a "change of scenery" shape: a_te2 is genuinely good but
# buried on the bench behind a_te1 (discounted 50% as depth), while B has NO
# tight end at all, so receiving a_te2 makes him B's full-value STARTER;
# symmetrically, b_rb2 is a real RB but buried behind a dominant b_rb1
# (discounted depth), becoming pure discounted depth on A's side too (A's
# own a_rb1 is even bigger, so it never displaces him as starter either).
# Uses TE rather than K/DST so these candidates survive trade_targets' own
# K/DST auto-exclusion (see _AUTO_TRADE_EXCLUDED_POSITIONS) - the dynamic
# under test (a bench piece becoming a full-value starter elsewhere) is
# unaffected by which non-excluded position it's tested with.
_TRADE_SLOTS = {"RB": 1, "TE": 1}
_TRADE_ELIGIBILITY = {"RB": {"RB"}, "TE": {"TE"}}
_TRADE_WEEKS = [1, 2]
_TRADE_FA = {
    "RB": [PlayerCtx(id="fa_rb", position="RB", ros_total=10.0, weekly={1: 5.0, 2: 5.0})],
    "TE": [PlayerCtx(id="fa_te", position="TE", ros_total=2.0, weekly={1: 1.0, 2: 1.0})],
}


def _wk(pid, pos, weekly: dict) -> PlayerCtx:
    return PlayerCtx(id=pid, position=pos, ros_total=sum(weekly.values()), weekly=weekly)


def _trade_setup(a_te2_ppw: float, b_rb2_ppw: float):
    """My team (A): a dominant RB1 (a_rb1=20, never displaced) and a
    dominant starting TE (a_te1=10, never displaced by a_te2), plus a_te2 -
    a real bench TE (tunable ppw) I'd give away, discounted 50% as
    depth behind a_te1. Partner (B): a dominant RB1 (b_rb1=15, never
    displaced by b_rb2) plus b_rb2 - a real bench RB (tunable ppw),
    discounted 50% as depth behind b_rb1 - and NO rostered TE at all,
    so a_te2 would become B's own full-value STARTER if traded there."""
    players = {
        "a_rb1": _wk("a_rb1", "RB", {1: 20.0, 2: 20.0}),
        "a_te1": _wk("a_te1", "TE", {1: 10.0, 2: 10.0}),
        "a_te2": _wk("a_te2", "TE", {1: a_te2_ppw, 2: a_te2_ppw}),
        "b_rb1": _wk("b_rb1", "RB", {1: 15.0, 2: 15.0}),
        "b_rb2": _wk("b_rb2", "RB", {1: b_rb2_ppw, 2: b_rb2_ppw}),
    }
    team_a = ["a_rb1", "a_te1", "a_te2"]
    team_b = ["b_rb1", "b_rb2"]
    return players, team_a, team_b


def test_trade_targets_mutual_benefit_rewards_balance_over_raw_gain_self():
    # Same a_te2 given away either way; b_rb2_ppw controls how BALANCED the
    # trade is. ppw=8.9: my gain (1.9) dwarfs the partner's (0.1) - lopsided
    # despite a healthy gain_self. ppw=8.0: the two gains are comparable.
    # mutual_benefit (the Nash product gain_self * gain_partner - see
    # _mutual_benefit) must reward the more balanced version even though
    # its gain_self is nearly identical.
    lopsided_players, team_a, team_b = _trade_setup(a_te2_ppw=3.0, b_rb2_ppw=8.9)
    lopsided = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=lopsided_players,
        free_agents_by_pos=_TRADE_FA, weeks=_TRADE_WEEKS, slots=_TRADE_SLOTS,
        eligibility=_TRADE_ELIGIBILITY, max_trade_targets=20,
    )
    balanced_players, team_a, team_b = _trade_setup(a_te2_ppw=3.0, b_rb2_ppw=8.0)
    balanced = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=balanced_players,
        free_agents_by_pos=_TRADE_FA, weeks=_TRADE_WEEKS, slots=_TRADE_SLOTS,
        eligibility=_TRADE_ELIGIBILITY, max_trade_targets=20,
    )
    match = lambda results: [r for r in results if r["give"] == ["a_te2"] and r["get"] == ["b_rb2"]][0]
    lopsided_match, balanced_match = match(lopsided), match(balanced)
    assert balanced_match["mutual_benefit"] > lopsided_match["mutual_benefit"]
    # Never excluded outright despite being lopsided - and here it's
    # actually the TOP-ranked candidate anyway, since every other raw
    # combo in this tiny fixture nets out worse for at least one side.
    assert lopsided_match == lopsided[0]


def test_trade_targets_ranks_a_balanced_trade_above_the_lopsided_one():
    # Same a_te2, but b_rb2=8.0 (+3 over the RB bar, discounted to +1.5 as
    # depth) - now my gain and the partner's gain from a_te2's full-value
    # promotion are comparable, so mutual_benefit is much higher than the
    # lopsided b_rb2=8.9 version above.
    players, team_a, team_b = _trade_setup(a_te2_ppw=3.0, b_rb2_ppw=8.0)
    results = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=players,
        free_agents_by_pos=_TRADE_FA, weeks=_TRADE_WEEKS, slots=_TRADE_SLOTS,
        eligibility=_TRADE_ELIGIBILITY, max_trade_targets=20,
    )
    matches = [r for r in results if r["give"] == ["a_te2"] and r["get"] == ["b_rb2"]]
    assert len(matches) == 1
    assert matches[0]["gain_self"] > 0
    assert matches[0]["gain_partner"] > 0
    # A real win-win scores by the Nash product (gain_self * gain_partner),
    # not min() - see _mutual_benefit's own docstring. This fixture happens
    # to land on a perfectly even 1.0/1.0 split, where the two formulas
    # coincide (1.0 either way) - test_trade_targets_mutual_benefit_rewards_
    # balance_over_raw_gain_self (above) is the one that actually exercises
    # a case where they'd diverge.
    assert matches[0]["mutual_benefit"] == pytest.approx(matches[0]["gain_self"] * matches[0]["gain_partner"])


def test_trade_targets_never_returns_an_empty_list_when_candidates_exist():
    # The old hard filter (both gains positive AND within a fixed fairness
    # ratio) could legitimately exclude every single candidate, leaving a
    # team with no recommendation at all even though trades existed. Ranking
    # instead of filtering means a team always gets its best available
    # options - same lopsided-only setup as the ranking test above, but
    # asserting the LIST ITSELF isn't empty, not just that one entry ranks
    # low.
    players, team_a, team_b = _trade_setup(a_te2_ppw=3.0, b_rb2_ppw=8.9)
    results = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=players,
        free_agents_by_pos=_TRADE_FA, weeks=_TRADE_WEEKS, slots=_TRADE_SLOTS,
        eligibility=_TRADE_ELIGIBILITY, max_trade_targets=20,
    )
    assert results != []
    # Sorted descending by mutual_benefit, highest-value trade first.
    assert all(a["mutual_benefit"] >= b["mutual_benefit"] for a, b in zip(results, results[1:]))


def test_trade_targets_does_not_crash_on_a_zero_gain_candidate():
    # Regression test: a candidate whose gain is exactly 0 for one or both
    # sides must not crash (this used to divide by max(gain_self,
    # gain_partner) in a fairness ratio, a real live ZeroDivisionError) -
    # mutual_benefit = min(...) has no division at all, so this is now
    # structurally impossible, but the candidate should still come back
    # (not silently dropped) with mutual_benefit == 0. Identical-value
    # 1-for-1 swap: both rosters' points-above-replacement total is
    # unchanged by the trade, so gain_self == gain_partner == 0 exactly.
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {
        "a1": _wk("a1", "RB", {1: 10.0, 2: 10.0}),
        "b1": _wk("b1", "RB", {1: 10.0, 2: 10.0}),
    }
    team_a = ["a1"]
    team_b = ["b1"]
    results = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=players,
        free_agents_by_pos={}, weeks=weeks, slots=slots,
        eligibility=eligibility, max_trade_targets=20,
    )
    assert len(results) == 1
    assert results[0]["mutual_benefit"] == 0


# --- position_value_matrix: points-above-replacement PER POSITION (not per
# slot, not per player) - see the conversation this was built from. An
# earlier version bucketed by lineup slot instance (QB/RB/WR1/WR2/TE/K/
# FLEX1/FLEX2) with a greedy fill order, which meant a single bench RB could
# get "depth" credit counted separately under RB AND FLEX1 AND FLEX2 - the
# same asset valued three times over (see the now-removed
# test_slot_value_matrix_montgomery_style_double_counts_by_design). This
# fixture reproduces the real Week-4 "Balls Deep" (O-League) worked example
# from that conversation, using the league's real slot config (QB/RB/WR x2/
# TE/K/FLEX x2) and real (rounded) projections, so these numbers are a
# direct check against that derivation, not just internally-consistent
# arithmetic.
_SVM_SLOTS = {"QB": 1, "RB": 1, "WR": 2, "TE": 1, "K": 1, "RB/WR/TE": 2}
_SVM_ELIGIBILITY = {"QB": {"QB"}, "RB": {"RB"}, "WR": {"WR"}, "TE": {"TE"}, "K": {"K"}, "RB/WR/TE": {"RB", "WR", "TE"}}
_SVM_WEEKS = [4]


def _svm_team():
    players = {
        "williams": _wk("williams", "QB", {4: 26.26}),
        "jones": _wk("jones", "QB", {4: 17.45}),
        "walker": _wk("walker", "RB", {4: 16.28}),
        "montgomery": _wk("montgomery", "RB", {4: 11.59}),
        "stevenson": _wk("stevenson", "RB", {4: 10.29}),
        "monangai": _wk("monangai", "RB", {4: 8.38}),
        "allen": _wk("allen", "RB", {4: 4.27}),
        "stbrown": _wk("stbrown", "WR", {4: 12.27}),
        "adams": _wk("adams", "WR", {4: 7.65}),
        "johnston": _wk("johnston", "WR", {4: 7.08}),
        "stribling": _wk("stribling", "WR", {4: 5.47}),
        "ridley": _wk("ridley", "WR", {4: 4.84}),
        "pitts": _wk("pitts", "TE", {4: 6.01}),
        "ferguson": _wk("ferguson", "TE", {4: 5.03}),
        "pineiro": _wk("pineiro", "K", {4: 8.80}),
    }
    team = list(players.keys())
    free_agents = {
        "QB": [_wk("willis", "QB", {4: 17.24})],
        "RB": [_wk("harris", "RB", {4: 4.80})],
        "WR": [_wk("reed", "WR", {4: 6.52})],
        "TE": [_wk("schultz", "TE", {4: 5.01})],
        "K": [_wk("santos", "K", {4: 10.02})],
    }
    return players, team, free_agents


def test_position_value_matrix_matches_the_real_worked_example():
    players, team, free_agents = _svm_team()
    result = position_value_matrix(team, players, free_agents, _SVM_WEEKS, _SVM_SLOTS, _SVM_ELIGIBILITY)

    expected = {
        "QB": (9.02, 0.21),
        "RB": (20.32, 3.58),
        "WR": (6.88, 0.56),
        "TE": (1.00, 0.02),
        "K": (-1.22, 0.0),
    }
    for pos, (starting, depth) in expected.items():
        assert result[pos]["starting_value"] == pytest.approx(starting, abs=1e-2), pos
        assert result[pos]["depth_value"] == pytest.approx(depth, abs=1e-2), pos
        assert result[pos]["total"] == pytest.approx(starting + 0.5 * depth, abs=1e-2), pos


def test_position_value_matrix_starter_can_go_negative():
    # This team's only kicker projects below the best available kicker -
    # a real, informative signal, not something to hide behind a floor.
    players, team, free_agents = _svm_team()
    result = position_value_matrix(team, players, free_agents, _SVM_WEEKS, _SVM_SLOTS, _SVM_ELIGIBILITY)
    assert result["K"]["starting_value"] < 0


def test_position_value_matrix_true_bye_contributes_zero_not_negative():
    # A single-RB team whose only RB is on bye in week 1 (0.0 that week, same
    # sentinel engine/valuation.py already uses) has no real asset to devalue
    # that week - 0, not "0 minus a positive replacement value" (which would
    # be negative). He plays (and equals the wire) in week 2, so he is not a
    # dead player (see the test below).
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {"only_rb": _wk("only_rb", "RB", {1: 0.0, 2: 12.0})}
    free_agents = {"RB": [_wk("fa_rb", "RB", {1: 12.0, 2: 12.0})]}
    result = position_value_matrix(["only_rb"], players, free_agents, weeks, slots, eligibility)
    assert result["RB"]["starting_value"] == 0.0
    assert result["RB"]["depth_value"] == 0.0


def test_position_value_dead_starter_is_charged_the_replacement_he_fails_to_provide():
    # A lone QB projected 0.0 every remaining week (a backup who isn't
    # playing) is not a bye: the QB slot is really empty, so he carries a
    # negative starting value (0 minus the best free agent), not a neutral 0.
    slots = {"QB": 1}
    eligibility = {"QB": {"QB"}}
    weeks = [1, 2]
    players = {"dead_qb": _wk("dead_qb", "QB", {1: 0.0, 2: 0.0})}
    free_agents = {"QB": [_wk("fa_qb", "QB", {1: 15.0, 2: 16.0})]}
    result = position_value_by_player(["dead_qb"], players, free_agents, weeks, slots, eligibility)
    assert result["dead_qb"]["starting_value"] == pytest.approx(-31.0)


def test_position_value_dead_player_not_charged_when_a_real_starter_fills_the_slot():
    slots = {"QB": 1}
    eligibility = {"QB": {"QB"}}
    weeks = [1, 2]
    players = {"qb": _wk("qb", "QB", {1: 20.0, 2: 20.0}), "dead_qb": _wk("dead_qb", "QB", {1: 0.0, 2: 0.0})}
    free_agents = {"QB": [_wk("fa_qb", "QB", {1: 15.0, 2: 16.0})]}
    result = position_value_by_player(["qb", "dead_qb"], players, free_agents, weeks, slots, eligibility)
    assert result["dead_qb"]["starting_value"] == 0.0
    assert result["qb"]["starting_value"] == pytest.approx(9.0)


def test_pickups_suggest_the_best_free_agent_when_the_only_starter_is_dead():
    slots = {"QB": 1}
    eligibility = {"QB": {"QB"}}
    weeks = [1, 2]
    players = {"dead_qb": _wk("dead_qb", "QB", {1: 0.0, 2: 0.0})}
    fa = _wk("fa_qb", "QB", {1: 15.0, 2: 16.0})
    players["fa_qb"] = fa
    free_agents = {"QB": [fa, _wk("fa_qb2", "QB", {1: 10.0, 2: 10.0})]}
    values = position_value_by_player(["dead_qb"], players, free_agents, weeks, slots, eligibility)
    gains = {}
    result = pickups(["dead_qb"], players, values, free_agents, weeks, slots, eligibility, 5, all_gains=gains)
    assert result[0]["add"] == "fa_qb" and result[0]["drop"] == "dead_qb"
    assert gains["fa_qb"] == pytest.approx(31.0)


def test_position_value_matrix_below_replacement_starter_is_negative_not_zeroed():
    # Contrast with the bye case above - a REAL rostered player who's worse
    # than the best free agent is a genuine negative-value asset.
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1]
    players = {"weak_rb": _wk("weak_rb", "RB", {1: 3.0})}
    free_agents = {"RB": [_wk("fa_rb", "RB", {1: 12.0})]}
    result = position_value_matrix(["weak_rb"], players, free_agents, weeks, slots, eligibility)
    assert result["RB"]["starting_value"] == pytest.approx(-9.0)


def test_position_value_matrix_montgomery_counted_exactly_once():
    # Montgomery (11.59) is the best-projected RB left after Walker claims
    # the dedicated RB slot, so the real optimizer starts him at FLEX1 - his
    # value belongs to RB's starting_value (his own position), not RB's
    # depth chain and not a separate FLEX bucket. The old slot-instance
    # version counted him three times over (RB depth + FLEX1 starting +
    # FLEX2 depth, see test_slot_value_matrix_montgomery_style_double_counts
    # _by_design in this file's prior revision) - RB's depth_value here
    # (3.58) is far smaller than that version's (15.86) because Montgomery
    # moved out of the depth chain entirely once he's the one actually
    # starting.
    players, team, free_agents = _svm_team()
    result = position_value_matrix(team, players, free_agents, _SVM_WEEKS, _SVM_SLOTS, _SVM_ELIGIBILITY)
    assert result["RB"]["depth_value"] == pytest.approx(3.58, abs=1e-2)
    assert result["RB"]["starting_value"] == pytest.approx(20.32, abs=1e-2)


def test_position_value_matrix_team_total_is_lower_than_old_slot_instance_scheme():
    # Regression guard for the fix itself: summing every position's total
    # must come out lower than the old per-slot-instance scheme's sum for
    # this same worked example (49.475, from the now-removed slot_value_
    # matrix version) precisely because multi-slot-eligible bench players
    # no longer get valued more than once.
    players, team, free_agents = _svm_team()
    result = position_value_matrix(team, players, free_agents, _SVM_WEEKS, _SVM_SLOTS, _SVM_ELIGIBILITY)
    team_total = sum(v["total"] for v in result.values())
    assert team_total == pytest.approx(38.19, abs=1e-2)
    assert team_total < 49.475


# --- _apply_roster_constraints / position_value_team_total's roster_size -
# Python twin of docs/js/trade.js's applyRosterConstraints; see that
# function's own docstring and the conversation this was built from for the
# full derivation and the live ping-pong bug its "never cut the last player
# at a position" rule fixes.


def test_apply_roster_constraints_backfills_a_missing_position():
    slots = {"RB": 1, "TE": 1}
    eligibility = {"RB": {"RB"}, "TE": {"TE"}}
    weeks = [1, 2]
    players = {"rb1": _player("rb1", "RB", 20.0)}
    free_agents = {
        "TE": [
            _player("te_best", "TE", 8.0),
            _player("te_worse", "TE", 3.0),
        ]
    }
    result = _apply_roster_constraints(["rb1"], players, free_agents, weeks, slots, eligibility, roster_size=5)
    assert "te_best" in result
    assert "te_worse" not in result


def test_apply_roster_constraints_cuts_the_worst_value_player_when_over_cap():
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {
        "rb1": _player("rb1", "RB", 20.0),
        "rb2": _player("rb2", "RB", 15.0),  # decent bench
        "rb3": _player("rb3", "RB", 1.0),  # worthless bench
    }
    free_agents = {"RB": [_player("fa_rb", "RB", 5.0)]}
    result = _apply_roster_constraints(
        ["rb1", "rb2", "rb3"], players, free_agents, weeks, slots, eligibility, roster_size=2
    )
    assert len(result) == 2
    assert "rb3" not in result
    assert "rb1" in result and "rb2" in result


def test_apply_roster_constraints_never_ping_pongs_when_the_backfill_is_the_worst_player():
    # Regression: a freshly-backfilled replacement-level player is often the
    # roster's own lowest-value_delta player, so a naive cut-the-worst step
    # would immediately re-cut him, re-creating the gap the backfill just
    # filled - forever. Roster starts with NO kicker and already at the cap.
    slots = {"RB": 1, "K": 1}
    eligibility = {"RB": {"RB"}, "K": {"K"}}
    weeks = [1, 2]
    players = {
        "rb1": _player("rb1", "RB", 20.0),
        "rb2": _player("rb2", "RB", 15.0),
        "rb3": _player("rb3", "RB", 12.0),
    }
    free_agents = {
        "RB": [_player("fa_rb", "RB", 5.0)],
        "K": [_player("fa_k", "K", 1.0)],  # the only K - inevitably "worst value" once added
    }
    result = _apply_roster_constraints(
        ["rb1", "rb2", "rb3"], players, free_agents, weeks, slots, eligibility, roster_size=3
    )
    assert len(result) == 3
    assert "fa_k" in result  # the backfilled kicker survives - never the last player at his position


def test_position_value_team_total_roster_size_none_skips_constraints():
    # Backward compatible - the default (unconstrained) behavior existing
    # callers (and existing tests) already rely on must be unchanged.
    slots = {"RB": 1, "TE": 1}
    eligibility = {"RB": {"RB"}, "TE": {"TE"}}
    weeks = [1, 2]
    players = {"rb1": _player("rb1", "RB", 20.0)}
    free_agents = {"TE": [_player("te_best", "TE", 8.0)]}
    total = position_value_team_total(["rb1"], players, free_agents, weeks, slots, eligibility)
    # No TE backfill applied - only rb1's own starting_value counts.
    assert total == pytest.approx(20.0 * len(weeks))


def test_trade_targets_roster_size_changes_the_candidates_gain():
    # Direct wiring check (see _apply_roster_constraints' own tests for the
    # underlying mechanism): giving away a_te2 leaves team A with only ONE
    # TE (a_te1) - no gap yet, so this isn't the "position dump" case by
    # itself, but the roster is already AT the cap, so a_te2 leaving and
    # b_rb3 arriving keeps count unchanged... until b_rb3 (RB depth, since
    # a_rb1 already starts) and the still-thin bench interact with the cap
    # differently than the unconstrained model assumes. Empirically: this
    # exact candidate is a real loser (at least one side's gain <= 0)
    # unconstrained, but a real win for both sides once roster_size is
    # applied - confirming roster_size actually changes trade_targets' real
    # output, not just a cosmetic pass-through.
    # Uses TE rather than K/DST so a_te2 survives trade_targets' own K/DST
    # auto-exclusion (see _AUTO_TRADE_EXCLUDED_POSITIONS).
    slots = {"RB": 1, "TE": 1}
    eligibility = {"RB": {"RB"}, "TE": {"TE"}}
    weeks = [1, 2]
    free_agents = {
        "RB": [PlayerCtx(id="fa_rb", position="RB", ros_total=10.0, weekly={1: 5.0, 2: 5.0})],
        "TE": [PlayerCtx(id="fa_te", position="TE", ros_total=2.0, weekly={1: 1.0, 2: 1.0})],
    }
    players = {
        "a_rb1": _wk("a_rb1", "RB", {1: 20.0, 2: 20.0}),
        "a_te1": _wk("a_te1", "TE", {1: 10.0, 2: 10.0}),
        "a_te2": _wk("a_te2", "TE", {1: 3.0, 2: 3.0}),
        "b_rb1": _wk("b_rb1", "RB", {1: 15.0, 2: 15.0}),
        "b_rb2": _wk("b_rb2", "RB", {1: 12.0, 2: 12.0}),
        "b_rb3": _wk("b_rb3", "RB", {1: 9.0, 2: 9.0}),
    }
    team_a = ["a_rb1", "a_te1", "a_te2"]
    team_b = ["b_rb1", "b_rb2", "b_rb3"]

    unconstrained = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=dict(players),
        free_agents_by_pos=free_agents, weeks=weeks, slots=slots, eligibility=eligibility,
        max_trade_targets=20, two_for_one_pool_size=3,
    )
    constrained = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=dict(players),
        free_agents_by_pos=free_agents, weeks=weeks, slots=slots, eligibility=eligibility,
        max_trade_targets=20, roster_size=3, two_for_one_pool_size=3,
    )
    match = lambda results: [r for r in results if r["give"] == ["a_te2"] and r["get"] == ["b_rb3"]]
    unconstrained_match = match(unconstrained)
    assert len(unconstrained_match) == 1
    # sanity check: this candidate is a real loser for at least one side
    # unconstrained (the old fairness filter would have excluded it)
    assert unconstrained_match[0]["gain_self"] <= 0 or unconstrained_match[0]["gain_partner"] <= 0
    assert match(constrained) == [
        {"partner_team_id": 2, "give": ["a_te2"], "get": ["b_rb3"], "gain_self": 2.0, "gain_partner": 4.0, "mutual_benefit": 8.0}
    ]


def test_trade_targets_excludes_k_and_dst_from_automated_suggestions():
    # a_k1/b_dst1 would be a huge mutual win if swapped (each side goes
    # from a true zero at a whole position to a strong starter there) - a
    # trade a team would genuinely want recommended by the raw numbers
    # alone. It must never appear as a give or a get: K/DST are almost
    # never actually traded in practice, so the auto-generator excludes
    # them from its candidate pool entirely (see
    # _AUTO_TRADE_EXCLUDED_POSITIONS), however good the number looks. The
    # RB-for-RB combo is a true no-op (identical ppw) and is only here to
    # prove the K/DST exclusion isn't just coincidentally emptying the
    # whole list - something still comes back.
    slots = {"RB": 1, "K": 1, "DST": 1}
    eligibility = {"RB": {"RB"}, "K": {"K"}, "DST": {"DST"}}
    weeks = [1, 2]
    players = {
        "a_rb1": _wk("a_rb1", "RB", {1: 5.0, 2: 5.0}),
        "a_k1": _wk("a_k1", "K", {1: 10.0, 2: 10.0}),
        "b_rb1": _wk("b_rb1", "RB", {1: 5.0, 2: 5.0}),
        "b_dst1": _wk("b_dst1", "DST", {1: 10.0, 2: 10.0}),
    }
    team_a = ["a_rb1", "a_k1"]
    team_b = ["b_rb1", "b_dst1"]
    results = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=players,
        free_agents_by_pos={}, weeks=weeks, slots=slots, eligibility=eligibility,
        max_trade_targets=20,
    )
    assert results != []
    excluded = {"a_k1", "b_dst1"}
    for r in results:
        assert not excluded.intersection(r["give"])
        assert not excluded.intersection(r["get"])


def test_trade_targets_diversity_cap_limits_repeat_receive_side_players():
    # b_star is the ONLY player on the partner roster, so every single raw
    # candidate (1-for-1 and 2-for-1 alike) necessarily "get"s him - without
    # a cap, one standout player could flood the whole suggestion list with
    # minor variations of the same offer for him.
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1]
    players = {
        "a1": _wk("a1", "RB", {1: 5.0}),
        "a2": _wk("a2", "RB", {1: 8.0}),
        "a3": _wk("a3", "RB", {1: 11.0}),
        "a4": _wk("a4", "RB", {1: 14.0}),
        "a5": _wk("a5", "RB", {1: 17.0}),
        "b_star": _wk("b_star", "RB", {1: 30.0}),
    }
    team_a = ["a1", "a2", "a3", "a4", "a5"]
    team_b = ["b_star"]

    uncapped = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=players,
        free_agents_by_pos={}, weeks=weeks, slots=slots, eligibility=eligibility,
        max_trade_targets=20, diversity_cap=20,
    )
    # Sanity check: there really are more than 2 raw candidates here for a
    # cap of 2 to actually have something to trim.
    assert len(uncapped) > 2

    capped = trade_targets(
        team_id=1, team_player_ids=team_a, other_teams={2: team_b}, players=players,
        free_agents_by_pos={}, weeks=weeks, slots=slots, eligibility=eligibility,
        max_trade_targets=20, diversity_cap=2,
    )
    assert len(capped) == 2
    assert all(r["get"] == ["b_star"] for r in capped)
    # The two survivors are the two BEST (by mutual_benefit) of the
    # uncapped list - diversity_cap trims the ranked list, it doesn't
    # re-rank it.
    assert capped == sorted(uncapped, key=lambda r: r["mutual_benefit"], reverse=True)[:2]


def test_trade_targets_guarantees_at_least_one_candidate_per_partner():
    # A deliberately tiny max_trade_targets (1) means a flat global top
    # list would only ever surface whichever partner happens to have the
    # single best trade - any OTHER partner would never appear at all,
    # even though "what can I get from this specific team" is exactly what
    # browsing trade targets per-partner is for. Every partner with at
    # least one surviving (post-diversity-cap) candidate must get its own
    # best one included, regardless of how low that candidate ranks
    # globally.
    slots = {"RB": 1, "TE": 1}
    eligibility = {"RB": {"RB"}, "TE": {"TE"}}
    weeks = [1, 2]
    players = {
        "m_rb1": _wk("m_rb1", "RB", {1: 20.0, 2: 20.0}),
        "m_te1": _wk("m_te1", "TE", {1: 10.0, 2: 10.0}),
        "m_te2": _wk("m_te2", "TE", {1: 3.0, 2: 3.0}),
        "p2_rb1": _wk("p2_rb1", "RB", {1: 15.0, 2: 15.0}),
        "p2_rb2": _wk("p2_rb2", "RB", {1: 8.0, 2: 8.0}),
        "p3_rb1": _wk("p3_rb1", "RB", {1: 15.0, 2: 15.0}),
        "p3_rb2": _wk("p3_rb2", "RB", {1: 4.0, 2: 4.0}),
    }
    mine = ["m_rb1", "m_te1", "m_te2"]
    partner2 = ["p2_rb1", "p2_rb2"]
    partner3 = ["p3_rb1", "p3_rb2"]

    full = trade_targets(
        team_id=1, team_player_ids=mine, other_teams={2: partner2, 3: partner3}, players=players,
        free_agents_by_pos={}, weeks=weeks, slots=slots, eligibility=eligibility, max_trade_targets=20,
    )
    best_by_partner = {}
    for r in full:
        best_by_partner.setdefault(r["partner_team_id"], r)
    assert set(best_by_partner) == {2, 3}
    # The two partners' best trades must actually differ in rank, or a
    # max_trade_targets=1 slice could coincidentally include both anyway
    # and this test would pass without exercising the guarantee at all.
    assert best_by_partner[2]["mutual_benefit"] != best_by_partner[3]["mutual_benefit"]

    capped = trade_targets(
        team_id=1, team_player_ids=mine, other_teams={2: partner2, 3: partner3}, players=players,
        free_agents_by_pos={}, weeks=weeks, slots=slots, eligibility=eligibility, max_trade_targets=1,
    )
    assert {r["partner_team_id"] for r in capped} == {2, 3}
    # The global #1 (the higher-mutual_benefit of the two partner bests) is
    # still in the list - the guarantee adds the left-out partner, it
    # doesn't bump the genuine top pick.
    top = max(best_by_partner.values(), key=lambda r: r["mutual_benefit"])
    assert top in capped


def test_pickups_all_gains_records_every_positive_candidate_before_the_max_pickups_cut():
    slots = {"RB": 1}
    eligibility = {"RB": {"RB"}}
    weeks = [1, 2]
    players = {"rb1": _player("rb1", "RB", 5.0)}
    free_agents = {"RB": [_player("fa_a", "RB", 30.0), _player("fa_b", "RB", 20.0), _player("fa_c", "RB", 10.0)]}
    team_values = position_value_by_player(["rb1"], players, free_agents, weeks, slots, eligibility)
    gains: dict[str, float] = {}
    result = pickups(["rb1"], players, team_values, free_agents, weeks, slots, eligibility, max_pickups=1, all_gains=gains)
    assert len(result) == 1  # shortlist is cut to max_pickups...
    assert set(gains) == {"fa_a", "fa_b", "fa_c"}  # ...but every helpful free agent has a gain recorded
    assert gains["fa_a"] > gains["fa_b"] > gains["fa_c"] > 0


def test_pickups_all_gains_gives_no_credit_to_a_free_agent_that_only_fills_a_negative_value_hole():
    # Same scenario as the negative-value-starter test: the starter's own value_delta is
    # below zero, but none of the streamers would actually help. A naive "free agent's
    # value minus the weakest player's value" comparison would credit every one of them;
    # the whole-roster before/after gain must record none.
    slots = {"QB": 1}
    eligibility = {"QB": {"QB"}}
    weeks = [1, 2, 3]
    qb1 = PlayerCtx(id="qb1", position="QB", ros_total=66.0, weekly={1: 22.0, 2: 24.0, 3: 20.0})
    fa_x = PlayerCtx(id="fa_x", position="QB", ros_total=33.0, weekly={1: 23.0, 2: 5.0, 3: 5.0})
    fa_y = PlayerCtx(id="fa_y", position="QB", ros_total=35.0, weekly={1: 5.0, 2: 25.0, 3: 5.0})
    free_agents = {"QB": [fa_x, fa_y]}
    players = {"qb1": qb1}
    team_values = position_value_by_player(["qb1"], players, free_agents, weeks, slots, eligibility)
    gains: dict[str, float] = {}
    pickups(["qb1"], players, team_values, free_agents, weeks, slots, eligibility, max_pickups=5, all_gains=gains)
    assert gains == {}
