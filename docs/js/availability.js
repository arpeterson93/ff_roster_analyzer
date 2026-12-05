// Shared availability helpers: waiver status (players.json's on_waivers /
// waiver_clears, from ESPN's waiverProcessDate) and IR eligibility.

// Injury statuses that make a player IR-eligible: ruled Out, or on IR/PUP
// (ESPN reports PUP as INJURY_RESERVE).
const IR_ELIGIBLE_STATUSES = new Set(["OUT", "INJURY_RESERVE"]);

export function isIrEligible(p) {
  return IR_ELIGIBLE_STATUSES.has(p.injury_status);
}

// "On Waivers (Thu)" - the weekday the player clears, in Eastern time (ESPN
// processes in the small hours, so the Eastern date is the league's day).
export function waiverLabel(p) {
  if (!p.on_waivers) return null;
  if (!p.waiver_clears) return "On Waivers";
  const day = new Date(p.waiver_clears).toLocaleDateString("en-US", { weekday: "short", timeZone: "America/New_York" });
  return `On Waivers (${day})`;
}

// Eastern weekday a waiver player clears, upper-case ("THURSDAY"), or null.
function clearWeekday(p) {
  if (!p.waiver_clears) return null;
  return new Date(p.waiver_clears).toLocaleDateString("en-US", { weekday: "long", timeZone: "America/New_York" }).toUpperCase();
}

// The league's regular waiver-run weekday(s) as a Set ("THURSDAY"): meta's
// waiver_process_days (ESPN's acquisitionSettings), falling back to the most
// common clear weekday among current waiver players for an older build.
export function regularWaiverDays(players, meta) {
  const days = meta && meta.waiver_process_days;
  if (days && days.length) return new Set(days.map((d) => String(d).toUpperCase()));
  const counts = new Map();
  players.forEach((p) => {
    const d = p.on_waivers && clearWeekday(p);
    if (d) counts.set(d, (counts.get(d) || 0) + 1);
  });
  const top = [...counts.entries()].sort((a, b) => b[1] - a[1])[0];
  return new Set(top ? [top[0]] : []);
}

// "regular" = clears at the league's weekly waiver run; "early" = clears on
// any other day (a mid-week drop's own waiver window), i.e. before the next
// regular run. A waiver player with no clear time counts as regular.
export function waiverTiming(p, regularDays) {
  if (!p.on_waivers) return null;
  const d = clearWeekday(p);
  return !d || regularDays.size === 0 || regularDays.has(d) ? "regular" : "early";
}

// "Thu" for a Set like {"THURSDAY"} - for the Status dropdown labels.
export function shortWeekdays(days) {
  return [...days].map((d) => d.charAt(0) + d.slice(1, 3).toLowerCase()).join("/");
}
