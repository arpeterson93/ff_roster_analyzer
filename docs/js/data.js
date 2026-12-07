// Fetches data/leagues.json then a selected league's files, cached in memory
// for the lifetime of the page (no need to re-fetch on tab switches).

const cache = new Map();

export async function loadLeagues() {
  const res = await fetch("data/leagues.json");
  if (!res.ok) throw new Error(`failed to load leagues.json: ${res.status}`);
  return res.json();
}

async function fetchJson(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`failed to load ${path}: ${res.status}`);
  return res.json();
}

// fa_values_detail.json is a newer, opt-in-shaped output (see
// engine/pipeline.py) - a league whose data hasn't been rebuilt since it
// was added won't have the file at all yet. Missing entirely just means
// the NMD week-by-week breakdown has nothing to show; it shouldn't take
// the rest of the page down the way a real required file missing should.
async function fetchJsonOptional(path) {
  try {
    const res = await fetch(path);
    return res.ok ? await res.json() : {};
  } catch {
    return {};
  }
}

export async function loadLeagueData(slug) {
  if (cache.has(slug)) return cache.get(slug);
  const base = `data/${slug}`;
  const [meta, players, teams, lineups, matchups, standings, recentResults, pointsAgainst, faValues, schedule, faabEstimates, faValuesDetail, gameLogPlays, live, history, simPaths, faabLeague, oddsHistory, scenarios] = await Promise.all([
    fetchJson(`${base}/meta.json`),
    fetchJson(`${base}/players.json`),
    fetchJson(`${base}/teams.json`),
    fetchJson(`${base}/lineups.json`),
    fetchJson(`${base}/matchups.json`),
    fetchJson(`${base}/standings.json`),
    fetchJson(`${base}/recent_results.json`),
    fetchJson(`${base}/points_against.json`),
    fetchJson(`${base}/fa_values.json`),
    fetchJson(`${base}/schedule.json`),
    fetchJsonOptional(`${base}/faab_estimates.json`),
    fetchJsonOptional(`${base}/fa_values_detail.json`),
    fetchJsonOptional(`${base}/game_log_plays.json`),
    // Only written by a gameday live tick (engine/live.py) - {} the rest of
    // the time, which every consumer treats as "no live data this build"
    // (see docs/js/schedule.js).
    fetchJsonOptional(`${base}/live.json`),
    // History tab's data (engine/history.py) - absent for a league with no raw history yet.
    fetchJsonOptional(`${base}/history.json`),
    // Playoff sim's per-iteration game results + seeds (engine/standings.py's encode_paths) - Standings' Paths view.
    fetchJsonOptional(`${base}/sim_paths.json`),
    // This league's own FAAB transaction history (engine/faab_league.py) - the FAAB tab and the player modal's "in this league" strip.
    fetchJsonOptional(`${base}/faab_league.json`),
    // Per-week playoff-odds snapshots (engine/odds_history.py) - Standings' Retrospective view.
    fetchJsonOptional(`${base}/odds_history.json`),
    // Exact clinch/elimination table (engine/scenarios.py) - {} until two or fewer regular-season weeks remain.
    fetchJsonOptional(`${base}/scenarios.json`),
  ]);
  const playersById = new Map(players.map((p) => [p.id, p]));
  const teamsById = new Map(teams.map((t) => [t.team_id, t]));
  const data = {
    meta, players, playersById, teams, teamsById, lineups, matchups, standings,
    recentResults, pointsAgainst, faValues, schedule, faabEstimates, faValuesDetail, gameLogPlays, live, history, simPaths, faabLeague, oddsHistory, scenarios,
  };
  cache.set(slug, data);
  return data;
}
