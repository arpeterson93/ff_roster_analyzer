import { escapeHtml, getTheme, setTheme } from "./state.js";
import { teamLabel } from "./colors.js";
import { SETTINGS_WEBAPP_URL } from "./settingsConfig.js";

const FIELDS = [
  { key: "matchup_dampening", label: "Matchup dampening", type: "percent", help: "How much a matchup's difficulty shifts a player's weekly projection. 0% = ignore matchups entirely, 100% = full swing." },
  { key: "pa_basis", label: "Points-allowed basis", type: "select", options: ["season", "l5", "blend"], help: "Which window of opponent history feeds the matchup index." },
  { key: "pa_l5_weight", label: "Last-5-weeks weight (when basis = blend)", type: "percent", help: "How much of the blended points-allowed basis comes from the last 5 weeks vs. the full season." },
  { key: "pa_prior_season_weeks", label: "Weeks until matchup index fully trusts the current season", type: "number", min: 0, max: 17, help: "How many current-season weeks it takes for the matchup index to fully switch over from last season's points-allowed numbers to this season's. 0 = trust the current season immediately, even in week 1." },
  { key: "division_winners_first", label: "Seed division winners first", type: "bool", help: "If your league has divisions, guarantee division winners the top seeds ahead of wildcards." },
  { key: "playoff_reseed", label: "Reseed after the first playoff round", type: "bool", help: "Off = a fixed bracket (the 1 seed always plays the winner of 4 vs 5). On = after round 1 the best remaining seed plays the worst remaining seed, and so on. Drives the Title game % and Champ % columns on Standings." },
  { key: "projection_source", label: "Projection source", type: "select", options: ["espn", "sleeper"], help: "Which source feeds ROS/weekly player projections. Sleeper's own point totals aren't used directly - projected stats are run through this league's real scoring rules, same as a real game's stat line would be." },
];

function fieldControl(field, value) {
  if (field.type === "percent") {
    const pct = Math.round(Number(value) * 100);
    return `<input type="range" min="0" max="100" value="${pct}" data-key="${field.key}" data-type="percent" /> <span class="value-readout" data-readout="${field.key}">${pct}%</span>`;
  }
  if (field.type === "select") {
    return `<select data-key="${field.key}" data-type="select">${field.options.map((o) => `<option value="${o}" ${o === value ? "selected" : ""}>${o}</option>`).join("")}</select>`;
  }
  if (field.type === "bool") {
    return `<input type="checkbox" data-key="${field.key}" data-type="bool" ${value ? "checked" : ""} />`;
  }
  if (field.type === "number") {
    return `<input type="number" min="${field.min}" max="${field.max}" step="1" value="${Number(value)}" data-key="${field.key}" data-type="number" />`;
  }
  return "";
}

// Playoff seeding: a shared "division ranking" tiebreak chain (used both to
// pick each division's #1 team and to rank multiple division winners
// against each other for the top seeds) plus one row per playoff seed, each
// with a "fill from the division-winner queue" checkbox and its own 4-deep
// tiebreak chain (only consulted for a seed that isn't filled from that
// queue - see engine/standings.py's compute_current_seeds). Flat
// seed_<n>_tiebreak_<1-4> / seed_<n>_division_priority / division_tiebreak_
// <1-4> keys, same settings-sheet mechanism as every other field above.
const TIEBREAK_CRITERIA = [
  { value: "", label: "(unused)" },
  { value: "wins", label: "Wins" },
  { value: "points_for", label: "Points For" },
  { value: "points_against", label: "Points Against" },
  { value: "head_to_head", label: "Head-to-Head" },
];

function tiebreakSelect(prefix, index, chainValues, editable) {
  const key = `${prefix}_${index}`;
  const current = chainValues[index - 1] || "";
  const usedElsewhere = new Set(chainValues.filter((v, i) => i !== index - 1 && v));
  const options = TIEBREAK_CRITERIA.filter((c) => c.value === "" || c.value === current || !usedElsewhere.has(c.value))
    .map((c) => `<option value="${c.value}" ${c.value === current ? "selected" : ""}>${c.label}</option>`)
    .join("");
  return `<select data-key="${key}" data-type="select" data-group="seeding" ${editable ? "" : "disabled"}>${options}</select>`;
}

function tiebreakChainHtml(prefix, seeding, editable) {
  const chainValues = [1, 2, 3, 4].map((i) => seeding[`${prefix}_${i}`] || "");
  return `<span class="seeding-chain">${[1, 2, 3, 4].map((i) => tiebreakSelect(prefix, i, chainValues, editable)).join("")}</span>`;
}

function renderSeedingSection(seeding, playoffTeamCount, editable) {
  if (!playoffTeamCount) {
    return `<p class="muted small">Seeding needs this league's playoff team count, not available until the next pipeline run.</p>`;
  }
  const divisionRow = `
    <div class="bar-row settings-row">
      <div class="bar-label settings-label">Division ranking</div>
      ${tiebreakChainHtml("division_tiebreak", seeding, editable)}
    </div>
    <p class="muted small settings-help">Picks each division's #1 team, then ranks multiple division winners against each other for the top seeds.</p>`;
  const seedRows = Array.from({ length: playoffTeamCount }, (_, i) => i + 1)
    .map((n) => {
      const divKey = `seed_${n}_division_priority`;
      const checked = String(seeding[divKey] ?? "").toLowerCase() === "true";
      return `
        <div class="bar-row settings-row">
          <div class="bar-label settings-label">Seed ${n}</div>
          <label class="seeding-checkbox"><input type="checkbox" data-key="${divKey}" data-type="bool" data-group="seeding" ${checked ? "checked" : ""} ${editable ? "" : "disabled"} /> Next division winner</label>
          ${tiebreakChainHtml(`seed_${n}_tiebreak`, seeding, editable)}
        </div>`;
    })
    .join("");
  return `${divisionRow}${seedRows}<p class="muted small settings-help">Each seed's tiebreak chain (Wins/PF/PA/Head-to-Head) only applies when "Next division winner" is unchecked, or once the division-winner queue runs dry.</p>`;
}

// Every team's real ESPN name -> what the site actually shows for them
// everywhere else (teamLabel's own manager-first convention, see colors.js)
// - a lookup for whoever's looking at the real ESPN app/site and needs to
// match a name there back to this site's "Tim"/"chris"/etc labels. Sorted by
// the ESPN name itself, not the site label, since that's the name someone's
// starting from when they reach for this table. "Shown on site as" is
// editable (same team_<id>_display_name settings-sheet key engine/pipeline.py
// applies onto that team's own .manager - see ingest/settings_sheet.py's own
// comment) - so this doubles as both the reference table AND the one place
// to override it, rather than two separate UIs for the same underlying value.
function teamsSectionHtml(teams, editable) {
  if (!teams || !teams.length) return `<p class="muted small">No team data yet.</p>`;
  const rows = teams
    .slice()
    .sort((a, b) => (a.name || "").localeCompare(b.name || ""))
    .map(
      (t) => `<tr>
        <td>${escapeHtml(t.name || "")}</td>
        <td><input type="text" data-key="team_${t.team_id}_display_name" data-type="text" value="${escapeHtml(teamLabel(t))}" ${editable ? "" : "disabled"} /></td>
        <td class="muted small">${escapeHtml(t.abbrev || "")}</td>
      </tr>`
    )
    .join("");
  return `<div class="table-wrap"><table><thead><tr><th>ESPN team name</th><th>Shown on site as</th><th>Abbrev</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

// Every owner name ESPN has reported for this league's history, with a
// "Counts as" box - type the same name into two rows to merge them on the
// History tab (key history_alias:<ESPN name>, see ingest/settings_sheet.py).
function historyManagersHtml(history, editable) {
  const raw = history && history.meta && history.meta.raw_managers;
  if (!raw || !raw.length) return `<p class="muted small">No history imported yet.</p>`;
  const rows = raw
    .map(
      (m) => `<tr>
        <td>${escapeHtml(m.name)}</td>
        <td class="muted small">${m.first === m.last ? m.first : `${m.first}-${m.last}`} (${m.games} games)</td>
        <td><input type="text" data-key="history_alias:${escapeHtml(m.name)}" data-orig="${escapeHtml(m.name)}" value="${escapeHtml(m.maps_to)}" ${editable ? "" : "disabled"} /></td>
      </tr>`
    )
    .join("");
  return `<div class="table-wrap"><table><thead><tr><th>ESPN owner name</th><th>Seasons</th><th>Counts as</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

export function renderSettings(container, data) {
  const settings = data.meta.settings || {};
  const sheetConfigured = !!data.meta.settings_sheet_id;
  const writeConfigured = !!SETTINGS_WEBAPP_URL;
  const editable = writeConfigured && sheetConfigured;

  container.innerHTML = `
    <div class="card">
      <h2>Display</h2>
      <div class="select-row">
        <span class="filter-group"><label class="filter-label">Theme</label><select id="theme-select">
          <option value="system">Match system</option>
          <option value="light">Light</option>
          <option value="dark">Dark</option>
        </select></span>
      </div>
    </div>
    <div class="card">
      <h2>Teams</h2>
      <p class="muted small">This site shows each manager's first name (or their ESPN team name, if no manager is set) instead of their real ESPN team name - override "Shown on site as" to change it.${editable ? " Changes save with the settings below." : ""}</p>
      ${teamsSectionHtml(data.meta.teams, editable)}
    </div>
    <div class="card">
      <h2>History managers</h2>
      <p class="muted small">The History tab groups results by ESPN owner name. If one person appears under two names (or a team's new owner should continue the old one's record), set both rows to the same "Counts as" name.${editable ? " Changes save with the settings below and apply on the next pipeline run." : ""}</p>
      ${historyManagersHtml(data.history, editable)}
    </div>
    <div class="card">
      <h2>League settings</h2>
      ${!sheetConfigured
        ? `<p class="muted small">No settings sheet configured for this league - these values come from <code>config/leagues/*.yml</code> and can only be changed by editing that file. See the README's "Settings sheet" section to make them live-editable here.</p>`
        : !writeConfigured
        ? `<p class="muted small">Settings sheet is configured but this browser doesn't have a write URL set (<code>docs/js/settingsConfig.js</code>). Showing current values read-only.</p>`
        : `<p class="muted small">Changes save to the settings sheet and take effect on the next pipeline run (daily, or trigger it manually from GitHub Actions).</p>`}
      <div id="settings-fields"></div>
    </div>
    <div class="card">
      <h2>Playoff seeding</h2>
      ${!sheetConfigured
        ? `<p class="muted small">No settings sheet configured for this league - seeding falls back to <code>sim.division_winners_first</code> plus Wins/Points For from <code>config/leagues/*.yml</code>. See the README's "Settings sheet" section to make it live-editable here.</p>`
        : !writeConfigured
        ? `<p class="muted small">Settings sheet is configured but this browser doesn't have a write URL set. Showing current values read-only.</p>`
        : `<p class="muted small">Configure how each playoff seed is filled - either the next-best division winner, or the best remaining team by that seed's own Wins/PF/PA/Head-to-Head chain.</p>`}
      <div id="seeding-fields"></div>
      ${writeConfigured && sheetConfigured ? `<button id="settings-save">Save</button> <span id="settings-status" class="muted small"></span>` : ""}
      ${data.meta.settings_overrides_applied && data.meta.settings_overrides_applied.length
        ? `<h3>Applied on last build</h3><ul class="small">${data.meta.settings_overrides_applied.map((c) => `<li>${escapeHtml(c)}</li>`).join("")}</ul>`
        : ""}
    </div>
  `;

  const themeSelect = container.querySelector("#theme-select");
  themeSelect.value = getTheme();
  themeSelect.addEventListener("change", (e) => setTheme(e.target.value));

  const pending = {};

  // Teams table's own "Shown on site as" overrides feed the SAME pending/
  // save mechanism as every other settings field below, just wired directly
  // here since teamsSectionHtml already rendered its inputs as part of the
  // page's one big innerHTML above.
  container.querySelectorAll("input[data-key^='team_']").forEach((el) => {
    el.addEventListener("input", () => {
      pending[el.dataset.key] = el.value;
    });
  });

  container.querySelectorAll("input[data-key^='history_alias:']").forEach((el) => {
    el.addEventListener("input", () => {
      // Same as the owner's own name = no alias (saved as empty to clear any earlier one).
      pending[el.dataset.key] = el.value.trim() === el.dataset.orig ? "" : el.value.trim();
    });
  });

  const fieldsEl = container.querySelector("#settings-fields");
  fieldsEl.innerHTML = FIELDS.map(
    (f) => `<div class="bar-row settings-row"><div class="bar-label settings-label">${f.label}</div>${fieldControl(f, settings[f.key])}</div><p class="muted small settings-help">${f.help}</p>`
  ).join("");

  fieldsEl.querySelectorAll("[data-key]").forEach((el) => {
    el.disabled = !editable;
    el.addEventListener("input", () => {
      const key = el.dataset.key;
      let value;
      if (el.dataset.type === "percent") {
        value = (Number(el.value) / 100).toString();
        fieldsEl.querySelector(`[data-readout="${key}"]`).textContent = `${el.value}%`;
      } else if (el.dataset.type === "bool") {
        value = el.checked ? "true" : "false";
      } else {
        value = el.value;
      }
      pending[key] = value;
    });
  });

  // Re-rendered on every change (not just wired once like the FIELDS loop
  // above) so each tiebreak dropdown's options stay in sync as siblings in
  // the same chain get picked - a value already chosen elsewhere in its
  // chain shouldn't be selectable twice (see tiebreakSelect's usedElsewhere).
  const seedingEl = container.querySelector("#seeding-fields");
  function drawSeeding() {
    const seeding = { ...(settings.seeding_raw || {}), ...pending };
    seedingEl.innerHTML = renderSeedingSection(seeding, data.meta.playoff_team_count, editable);
    seedingEl.querySelectorAll("[data-key]").forEach((el) => {
      el.addEventListener("input", () => {
        pending[el.dataset.key] = el.dataset.type === "bool" ? (el.checked ? "true" : "false") : el.value;
        drawSeeding();
      });
    });
  }
  drawSeeding();

  const saveBtn = container.querySelector("#settings-save");
  if (saveBtn) {
    saveBtn.addEventListener("click", async () => {
      const status = container.querySelector("#settings-status");
      if (!Object.keys(pending).length) {
        status.textContent = "No changes to save.";
        return;
      }
      status.textContent = "Saving...";
      try {
        const updates = Object.entries(pending).map(([key, value]) => ({ league_slug: data.meta.slug || "", key, value }));
        // Apps Script Web Apps don't handle a CORS preflight (OPTIONS) request,
        // so this must avoid triggering one: text/plain keeps it a "simple
        // request" (the .gs handler still JSON.parses the body itself).
        await fetch(SETTINGS_WEBAPP_URL, { method: "POST", headers: { "Content-Type": "text/plain" }, body: JSON.stringify({ updates }) });
        status.textContent = "Saved - will take effect on the next pipeline run.";
      } catch (err) {
        status.textContent = `Failed to save: ${err.message}`;
      }
    });
  }
}
