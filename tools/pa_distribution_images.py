"""PNGs of the PA Compare > Distribution chart (points allowed by defense, every team), one per
position per league, for sharing.

    python tools/pa_distribution_images.py [OUT_DIR] [THROUGH_WEEK]

THROUGH_WEEK (default 15) drops every game after that week from the charts, so a half-played week
never leaks in.

Builds a throwaway copy of docs/ with the latest published data (origin/site-data), opens the real
app in headless Chromium, and for each league + position picks PA Compare > Distribution with all
teams selected. The chart, and separately the sorted table under it, are lifted into clean white
cards with a title (and a one-line key for the chart), then saved at 2x. Needs playwright (`pip install playwright && playwright install chromium`).

Labels: o-league is scored Standard and any-given-sunday Half PPR, which only matters where reception
points count. So RB / WR / TE get one image set per league; QB and K get a single, unlabeled set from
any-given-sunday (the more typical default scoring); D/ST (only any-given-sunday has it) is labeled
"ESPN scoring".
"""
from __future__ import annotations

import functools
import json
import http.server
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
LEAGUES = {"o-league": "Standard", "any-given-sunday": "Half PPR"}
POSITIONS = ["QB", "RB", "WR", "TE", "K", "DST"]
POS_NAME = {"DST": "D/ST"}
DEFAULT_LEAGUE = "any-given-sunday"


def variant(pos: str, slug: str) -> tuple[bool, str | None]:
    """(make an image for this league + position?, scoring label shown in the title or None)."""
    if pos in ("QB", "K"):
        return slug == DEFAULT_LEAGUE, None
    if pos == "DST":
        return slug == DEFAULT_LEAGUE, "ESPN scoring"
    return True, LEAGUES[slug]


def build_site(tmp: Path, through_week: int) -> Path:
    site = tmp / "site"
    shutil.copytree(ROOT / "docs", site, ignore=shutil.ignore_patterns("data"))
    (site / "data").mkdir()
    # leagues.json / sources.json come from site-data too: the checkout's own copy lists only o-league,
    # and the app silently falls back to the first listed league.
    tar_path = tmp / "data.tar"
    with open(tar_path, "wb") as fh:
        subprocess.run(["git", "archive", "origin/site-data", "leagues.json", "sources.json", *LEAGUES], cwd=ROOT, stdout=fh, check=True)
    with tarfile.open(tar_path) as tf:
        tf.extractall(site / "data")
    for slug in LEAGUES:
        path = site / "data" / slug / "points_against.json"
        pa = json.loads(path.read_text(encoding="utf-8"))
        for by_pos in pa.values():
            for side in ("current",):
                for weeks in by_pos.get(side, {}).values():
                    for wk, cell in weeks.items():
                        if int(wk) > through_week and isinstance(cell, dict):
                            cell["points"] = None
        path.write_text(json.dumps(pa), encoding="utf-8")
    return site


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "Pictures" / "pa-distribution"
    out.mkdir(parents=True, exist_ok=True)
    through_week = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    subprocess.run(["git", "fetch", "-q", "origin", "site-data"], cwd=ROOT, check=True)
    with tempfile.TemporaryDirectory() as t:
        site = build_site(Path(t), through_week)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
        handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1000, "height": 3400}, device_scale_factor=2, color_scheme="light")
            errors: list[str] = []
            for slug, label in LEAGUES.items():
                # A fresh page per league: switching leagues by hash in place leaves the old league's
                # controls on screen for a moment, which skipped D/ST for the second league.
                page = ctx.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(f"http://127.0.0.1:{port}/#league={slug}&view=matchups")
                page.wait_for_selector("#matchups-view-select")
                loaded = page.evaluate("new URLSearchParams(location.hash.slice(1)).get('league')")
                if loaded != slug:
                    raise SystemExit(f"expected league {slug} but the app loaded {loaded}")
                page.evaluate("document.documentElement.setAttribute('data-theme','light')")
                page.select_option("#matchups-view-select", "compare")
                page.wait_for_selector("#matchups-cstyle")
                page.select_option("#matchups-cstyle", "dist")
                page.select_option("#matchups-chart-mode", "defense")
                for pos in POSITIONS:
                    make, pos_label = variant(pos, slug)
                    if not make:
                        continue
                    if page.locator(f'#matchups-pos-select option[value="{pos}"]').count() == 0:
                        print(f"{slug}: no {pos}, skipped")
                        continue
                    page.evaluate("document.getElementById('shot')?.remove()")  # last card would block the chip clicks
                    page.select_option("#matchups-pos-select", pos)
                    page.wait_for_timeout(200)
                    # Select every team chip that is not on yet (each click re-renders the chips).
                    for _ in range(80):
                        off = page.locator("[data-compare-team]:not(.selected)")
                        if off.count() == 0:
                            break
                        off.first.click()
                    n_teams = page.locator("[data-compare-team].selected").count()
                    title = f"{POS_NAME.get(pos, pos)}: Fantasy points allowed by defense" + (f", {pos_label}" if pos_label else "")
                    prefix = (pos_label.lower().replace(" ", "-") + "_") if pos_label else ""
                    key = "Ordered by median. Each dot is a game, star = most recent game, logo on a dot = best and worst game (the opponent). Right: opponent in the starred game, and this week's opponent. Box = middle half of games, thick line = median, diamond = mean, dotted line = league average."
                    page.evaluate(
                        """([title, key]) => {
                          document.getElementById('shot')?.remove();
                          const svg = document.querySelector('#matchups-body svg, .player-picker ~ svg, svg.dist-svg') || [...document.querySelectorAll('svg')].find(s => s.querySelector('path[d*=" l6 7 "]'));
                          const card = document.createElement('div');
                          card.id = 'shot';
                          card.style.cssText = 'position:absolute;left:0;top:0;z-index:99999;width:900px;box-sizing:border-box;padding:18px 20px 14px;background:#ffffff;color:#1b1b18;font-family:system-ui,sans-serif';
                          card.innerHTML = '<div style="font:700 20px system-ui,sans-serif;margin-bottom:4px"></div><div style="font:13px system-ui,sans-serif;color:#55554f;margin-bottom:10px"></div>';
                          card.children[0].textContent = title; card.children[1].textContent = key;
                          const clone = svg.cloneNode(true); clone.style.width = '100%'; clone.style.height = 'auto';
                          card.appendChild(clone); document.body.appendChild(card);
                        }""",
                        [title, key],
                    )
                    dest = out / f"{prefix}{pos.lower()}.png"
                    page.mouse.move(0, 0)  # the last chip click leaves the pointer hovering something
                    # Team logos (best/worst game) are remote images: make sure they have loaded before the shot.
                    page.evaluate(
                        """() => Promise.all([...new Set([...document.querySelectorAll('#shot image')].map(i => i.getAttribute('href')))]
                          .map(src => new Promise(res => { const im = new Image(); im.onload = im.onerror = res; im.src = src; })))"""
                    )
                    page.wait_for_timeout(400)
                    page.locator("#shot").screenshot(path=str(dest))
                    print(f"{dest.name}: {n_teams} teams")
                    # The sorted table under the chart, as its own card. The matchup column is folded into the
                    # team cell as "PHI v BUF" / "PHI @ BUF" (this week's opponent, or BYE).
                    page.evaluate(
                        """(title) => {
                          document.getElementById('shot')?.remove();
                          const table = document.querySelector('.table-wrap table');
                          const card = document.createElement('div');
                          card.id = 'shot';
                          card.style.cssText = 'position:absolute;left:0;top:0;z-index:99999;width:max-content;min-width:760px;box-sizing:border-box;padding:18px 20px 16px;overflow:hidden;background:#ffffff;color:#1b1b18;font-family:system-ui,sans-serif';
                          card.innerHTML = '<div style="font:700 20px system-ui,sans-serif;margin-bottom:4px"></div><div style="font:13px system-ui,sans-serif;color:#55554f;margin-bottom:10px;max-width:760px"></div>';
                          card.children[0].textContent = title;
                          card.children[1].textContent = 'Ordered by median. Rank 1 = most points allowed. Opp Avg = what the offenses faced score in their other games. +/- = Avg minus Opp Avg. L3 = last 3 games.';
                          const clone = table.cloneNode(true);
                          clone.querySelectorAll('tbody tr').forEach(tr => {
                            const opp = tr.children[1].textContent.split(':')[0].trim().replace(/^vs /, 'v ');
                            const note = document.createElement('span');
                            note.style.cssText = 'font-weight:400;color:#55554f;margin-left:6px';
                            note.textContent = opp;
                            tr.children[0].appendChild(note);
                          });
                          clone.querySelectorAll('tr').forEach(tr => { const c = tr.children[1]; if (c) c.remove(); tr.removeAttribute('class'); tr.removeAttribute('style'); tr.querySelectorAll('td,th').forEach(c2 => c2.removeAttribute('style')); });
                          // Replace Factor / Adj / +/- with Opp Avg (the baseline +/- is measured against), +/-, and a
                          // +/- rank (1 = most points allowed above that baseline). Values come from the rows' data
                          // attributes so they are exact, not rebuilt from rounded cells.
                          const bodyRows = [...clone.querySelectorAll('tbody tr')];
                          const diffs = bodyRows.map(tr => parseFloat(tr.dataset.diff));
                          const order = diffs.map((v, i) => [v, i]).sort((a, b) => b[0] - a[0]);
                          const rank = new Array(diffs.length);
                          order.forEach(([, i], n) => { rank[i] = n + 1; });
                          const headRow = clone.querySelector('thead tr');
                          const cls = headRow.children[6].className;
                          [7, 8, 9].forEach(() => { headRow.children[7].remove(); bodyRows.forEach(tr => tr.children[7].remove()); });
                          ['Opp Avg', '+/-', '+/- Rk'].forEach(label => {
                            const th = document.createElement('th'); th.textContent = label; th.className = cls; headRow.appendChild(th);
                          });
                          bodyRows.forEach((tr, i) => {
                            const o = parseFloat(tr.dataset.oppAvg), d = diffs[i];
                            [Number.isNaN(o) ? '-' : o.toFixed(1), Number.isNaN(d) ? '-' : (d > 0 ? '+' : '') + d.toFixed(1), Number.isNaN(d) ? '-' : rank[i]].forEach(txt => {
                              const td = document.createElement('td'); td.textContent = txt; td.className = cls; tr.appendChild(td);
                            });
                          });
                          clone.style.width = '100%';
                          card.appendChild(clone); document.body.appendChild(card);
                        }""",
                        title,
                    )
                    dest_t = out / f"{prefix}{pos.lower()}_table.png"
                    page.mouse.move(0, 0)
                    card_box = page.locator("#shot").bounding_box()
                    table_box = page.locator("#shot table").bounding_box()
                    # Clip to the table plus padding so nothing below it can show.
                    page.screenshot(
                        path=str(dest_t),
                        clip={"x": card_box["x"], "y": card_box["y"], "width": card_box["width"],
                              "height": table_box["y"] + table_box["height"] + 16 - card_box["y"]},
                    )
                    print(f"{dest_t.name}")
                page.close()
            browser.close()
            if errors:
                print("page errors:", errors[:3])
        srv.shutdown()


if __name__ == "__main__":
    main()
