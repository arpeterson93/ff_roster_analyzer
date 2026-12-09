"""engine/scenarios.py (exact end-of-season outcomes) and docs/js/scenarios.js on the same tiny league (JS part skipped without node)."""
import base64
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from engine.scenarios import build_scenarios
from engine.standings import RemainingMatchup, SeedConfig, TeamState

NODE = shutil.which("node")
JS = Path(__file__).resolve().parent.parent / "docs" / "js" / "scenarios.js"

# Two playoff spots, plain wins -> points for. Wins A=6 C=5 B=4 D=4; week 14: A v C, B v D.
A, B, C, D = 1, 2, 3, 4


def _payload(week_sd=1.0, d_pf=700.0):
    teams = [
        TeamState(A, 0, 6, 0, 0, 1000.0), TeamState(B, 0, 4, 0, 0, 700.0),
        TeamState(C, 1, 5, 0, 0, 900.0), TeamState(D, 1, 4, 0, 0, d_pf),
    ]
    remaining = [RemainingMatchup(14, A, C), RemainingMatchup(14, B, D)]
    mean = {(t, 14): 100.0 for t in (A, B, C, D)}
    sd = {(t, 14): week_sd for t in (A, B, C, D)}
    cfg = {n: SeedConfig(division_priority=False, tiebreak_order=["wins", "points_for"]) for n in (1, 2)}
    return build_scenarios(
        teams, remaining, mean, sd, {(14, A, C): 0.5, (14, B, D): 0.5},
        playoff_team_count=2, bye_seeds=1, seed_configs=cfg, division_tiebreak_order=["wins", "points_for"],
    )


def _table(payload, key):
    n = len(payload["team_ids"])
    return np.frombuffer(base64.b64decode(payload[key]), dtype=np.uint8).reshape(payload["n_outcomes"], n)


def test_exact_outcomes_clinch_and_elimination():
    p = _payload()
    assert p["n_outcomes"] == 4 and [g["week"] for g in p["games"]] == [14, 14]
    made = _table(p, "in")
    assert (made[:, 0] == 100).all()          # A: 6 wins already clear of everyone but C, tied at worst, ahead on points for
    assert (made[:, 1] == 0).all() and (made[:, 3] == 0).all()   # B and D top out at 5 wins and trail on points for / wins
    assert (made[:, 2] == 100).all()          # C always makes it: ahead of B and D on points for when tied


def test_points_for_dependent_spot_gets_a_probability():
    # C and D finish level on wins in one outcome with equal points for and a real spread -> a coin-flip, not 0/100
    p = _payload(week_sd=10.0, d_pf=900.0)
    made = _table(p, "in")
    mid = made[(made > 0) & (made < 100)]
    assert mid.size and mid.min() >= 1 and mid.max() <= 99


def test_none_when_too_many_weeks_or_nothing_left():
    teams = [TeamState(i, 0, 0, 0, 0, 0.0) for i in range(2)]
    cfg = {1: SeedConfig(division_priority=False, tiebreak_order=["wins"])}
    three_weeks = [RemainingMatchup(w, 0, 1) for w in (1, 2, 3)]
    assert build_scenarios(teams, three_weeks, {}, {}, {}, playoff_team_count=1, bye_seeds=0, seed_configs=cfg, division_tiebreak_order=["wins"]) is None
    assert build_scenarios(teams, [], {}, {}, {}, playoff_team_count=1, bye_seeds=0, seed_configs=cfg, division_tiebreak_order=["wins"]) is None


def _copy_js(tmp_path):
    """scenarios.js + scenariocards.js next to stubs for their DOM-side imports."""
    (tmp_path / "package.json").write_text('{"type":"module"}')
    for name in ("scenarios.js", "scenariocards.js"):
        (tmp_path / name).write_text(
            (JS.parent / name).read_text(encoding="utf-8").replace('from "./state.js"', 'from "./state_stub.js"').replace('from "./colors.js"', 'from "./colors_stub.js"'),
            encoding="utf-8")
    (tmp_path / "state_stub.js").write_text("export const fmt=(n,d)=>Number(n).toFixed(d), escapeHtml=(s)=>String(s), getYourTeam=()=>null;")
    (tmp_path / "colors_stub.js").write_text("export const teamLabel=(t)=>t.name;")


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_js_status_and_game_impact(tmp_path):
    (tmp_path / "package.json").write_text('{"type":"module"}')
    _copy_js(tmp_path)
    (tmp_path / "raw.json").write_text(json.dumps(_payload(week_sd=10.0, d_pf=900.0)))
    (tmp_path / "run.mjs").write_text("""
import fs from "fs";
const m = await import("./scenarios.js");
const sc = m.decodeScenarios(JSON.parse(fs.readFileSync("raw.json")), []);
const status = Object.fromEntries([1,2,3,4].map((t) => [t, m.teamStatus(sc, t, 0.9).key]));
const impact = m.gameImpact(sc, 0);   // A v C
console.log(JSON.stringify({ status, branches: m.ownBranches(sc, 3).length, homeChips: impact.home.length }));
""")
    out = json.loads(subprocess.run([NODE, "run.mjs"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout)
    assert out["status"]["1"] == "clinched"
    assert out["branches"] == 2


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_js_routes_cover_exactly_the_clinching_outcomes(tmp_path):
    """The card routes, before and after folding, match the outcome table: no outcome added or lost."""
    _copy_js(tmp_path)
    (tmp_path / "run.mjs").write_text("""
import { findRoutes, compressRoutes } from "./scenariocards.js";
// Random monotone-ish tables over 6 games, 4 teams: a team is in when enough of "its" results land.
let seed = 7;
const rnd = (n) => (seed = (seed * 48271) % 2147483647) % n;
let bad = 0, folded = 0;
for (let trial = 0; trial < 40; trial++) {
  const G = 6, T = 1, N = 1 << G;
  const wanted = Array.from({ length: G }, () => rnd(2)), k = 1 + rnd(4), mine = rnd(G);
  const A = new Uint8Array(N);
  for (let o = 0; o < N; o++) {
    let hits = 0;
    for (let g = 0; g < G; g++) hits += ((o >> g) & 1) === wanted[g] ? 1 : 0;
    A[o] = hits >= k + 1 || (hits >= k && ((o >> mine) & 1) === wanted[mine]) ? 100 : trial % 2 && rnd(9) === 0 ? 100 : 0;
  }
  const sc = { T, G, N, games: Array.from({ length: G }, () => ({ p: 0.5 })), tIdx: new Map([[1, 0]]), A: { in: A } };
  for (const goal of ["clinch", "elim"]) {
    const routes = findRoutes(sc, "in", 1, goal, 90);
    const entries = compressRoutes(routes);
    folded += entries.filter((e) => e.any).length;
    for (let o = 0; o < N; o++) {
      const holds = (l) => ((o >> l.g) & 1) === l.bit;
      const want = goal === "clinch" ? A[o] >= 90 : A[o] === 0;
      const raw = routes.some((r) => r.lits.every(holds));
      const compact = entries.some((e) => e.all.every(holds) && (!e.any || e.any.pool.filter(holds).length >= e.any.k));
      if (raw !== want || compact !== want) bad++;
    }
  }
}
console.log(JSON.stringify({ bad, folded }));
""")
    out = json.loads(subprocess.run([NODE, "run.mjs"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout)
    assert out["bad"] == 0
    assert out["folded"] > 0


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
def test_js_routes_drop_a_margin_that_a_result_already_covers(tmp_path):
    """Opponent outscoring you by 30 implies a loss, so it must not be listed next to "loss"."""
    _copy_js(tmp_path)
    (tmp_path / "run.mjs").write_text("""
import { findRoutes } from "./scenariocards.js";
// Bit 0: the team (home) wins. Bit 1: it stays ahead of the opponent on points. Out when it loses.
// Winning while the opponent passes it on points can't happen (255).
const sc = { T: 1, G: 2, N: 4, tIdx: new Map([[1, 0]]), games: [{ p: 0.5 }, { rival: 2, gap: -30, p: 0.8 }],
  A: { in: Uint8Array.from([0, 255, 0, 100]) } };
console.log(JSON.stringify({ out: findRoutes(sc, "in", 1, "elim").map((r) => r.lits), in: findRoutes(sc, "in", 1, "clinch").map((r) => r.lits) }));
""")
    out = json.loads(subprocess.run([NODE, "run.mjs"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout)
    assert out["out"] == [[{"g": 0, "bit": 0}]]
    assert out["in"] == [[{"g": 0, "bit": 1}]]
