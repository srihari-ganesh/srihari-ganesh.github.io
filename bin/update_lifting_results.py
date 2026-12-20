#!/usr/bin/env python3
"""
Regenerate the weightlifting results table in _pages/tmi.md from USA Weightlifting's
public Sport80 rankings site.

The table lives between these markers in the page:
    <!-- lifting-results:start -->
    <!-- lifting-results:end -->

Meet display names and Video cells already in the table are kept (matched by Sport80
meet id), so hand-edited names like "Hassle Free Last Chance" and video links survive.
New meets get Sport80's name and an empty Video cell.

Usage:
    SPORT80_ATHLETE_ID=<id> python bin/update_lifting_results.py [--page _pages/tmi.md]
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time

import requests

SITE = "https://usaweightlifting.sport80.com"
START = "<!-- lifting-results:start -->"
END = "<!-- lifting-results:end -->"
HEADERS = ["Date", "Meet", "Sn 1", "Sn 2", "Sn 3", "CJ 1", "CJ 2", "CJ 3", "Total", "BW (kg)", "Video"]


class Sport80:
    def __init__(self):
        self.s = requests.Session()
        page = self.s.get(f"{SITE}/public/rankings/", timeout=60)
        page.raise_for_status()
        m = re.search(r"window\.env\s*=\s*({.*?});", page.text, re.DOTALL)
        if not m:
            sys.exit("Could not find window.env on the Sport80 rankings page; the site layout may have changed.")
        env = json.loads(m.group(1))
        self.api = env["RANKINGS_DOMAIN_URL"].rstrip("/")
        self.headers = {"X-API-TOKEN": env["SERVICES_API_PUBLIC_KEY"], "accept": "application/json"}

    def post_paged(self, url, payload=None):
        rows = []
        while url:
            for attempt in range(4):
                r = self.s.post(url, headers=self.headers, json=payload, timeout=60)
                if r.status_code not in (429, 500, 502, 503, 504):
                    break
                time.sleep(10 * (attempt + 1))
            r.raise_for_status()
            j = r.json()
            rows.extend(j.get("data", []))
            url = j.get("next_page_url")
            time.sleep(0.25)
        return rows

    def athlete_history(self, athlete_id):
        return self.post_paged(f"{self.api}/api/athletes/{athlete_id}/table/data")

    def events_on(self, date):
        # A single-day range (start == end) returns nothing, so search a window and filter by date.
        d = dt.date.fromisoformat(date)
        payload = {"date_range_start": (d - dt.timedelta(days=3)).isoformat(),
                   "date_range_end": (d + dt.timedelta(days=3)).isoformat()}
        rows = self.post_paged(f"{self.api}/api/events/table/data?p=0&l=100", payload)
        return [e for e in rows if e.get("date") == date]


def route_id(row, kind):
    route = (row.get("action") or [{}])[0].get("route", "")
    m = re.search(rf"{kind}/(\d+)", route)
    return m.group(1) if m else None


def fmt_num(x):
    """69 -> '69', 85.5 -> '85.5', 90.0 -> '90', None -> ''."""
    if x is None or x == "":
        return ""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return str(x)
    return str(int(f)) if f.is_integer() else f"{f:g}"


def fmt_date(iso):
    d = dt.date.fromisoformat(iso)
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def existing_meet_names(table_text):
    """Map Sport80 meet id -> display name from the current table."""
    return {mid: name for name, mid in re.findall(r"\[([^\]]+)\]\(https://usaweightlifting\.sport80\.com/public/rankings/results/(\d+)\)", table_text)}


def existing_videos(table_text):
    """Map Sport80 meet id -> Video cell from the current table (empty cells are skipped)."""
    lines = [l for l in table_text.splitlines() if l.strip().startswith("|")]
    if not lines:
        return {}
    split = lambda l: [c.strip() for c in l.strip().strip("|").split("|")]
    header = split(lines[0])
    if "Video" not in header:
        return {}
    col = header.index("Video")
    videos = {}
    for line in lines[2:]:
        cells = split(line)
        m = re.search(r"/public/rankings/results/(\d+)\)", cells[1] if len(cells) > 1 else "")
        if m and col < len(cells) and cells[col]:
            videos[m.group(1)] = cells[col]
    return videos


def render_table(rows):
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(HEADERS)]
    line = lambda cells: "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"
    out = [line(HEADERS), "| " + " | ".join("-" * w for w in widths) + " |"]
    out += [line(r) for r in rows]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--page", default="_pages/tmi.md")
    args = ap.parse_args()

    athlete = os.environ.get("SPORT80_ATHLETE_ID", "").strip()
    if not athlete.isdigit():
        sys.exit("Set SPORT80_ATHLETE_ID to your numeric Sport80 athlete id.")

    with open(args.page, encoding="utf-8") as f:
        page = f.read()
    try:
        before, rest = page.split(START, 1)
        old_table, after = rest.split(END, 1)
    except ValueError:
        sys.exit(f"Could not find {START} ... {END} in {args.page}.")
    known = existing_meet_names(old_table)
    videos = existing_videos(old_table)

    api = Sport80()
    history = api.athlete_history(athlete)
    if not history:
        sys.exit("Sport80 returned no results; refusing to blank the table.")

    events_cache = {}
    rows, unresolved = [], []
    for h in sorted(history, key=lambda h: h.get("date") or "", reverse=True):
        date, meet = h.get("date"), h.get("meet") or ""
        if date not in events_cache:
            events_cache[date] = api.events_on(date)
        matches = [e for e in events_cache[date] if (e.get("meet") or "").strip().lower() == meet.strip().lower()]
        meet_id = route_id(matches[0], "results") if len(matches) == 1 else None
        if meet_id:
            meet_cell = f"[{known.get(meet_id, meet)}]({SITE}/public/rankings/results/{meet_id})"
        else:
            unresolved.append(f"{date} {meet!r} ({len(matches)} matching events)")
            continue
        total = fmt_num(h.get("total"))
        rows.append([
            fmt_date(date), meet_cell,
            fmt_num(h.get("snatch_lift_1")), fmt_num(h.get("snatch_lift_2")), fmt_num(h.get("snatch_lift_3")),
            fmt_num(h.get("c&j_lift_1")), fmt_num(h.get("c&j_lift_2")), fmt_num(h.get("c&j_lift_3")),
            f"**{total}**" if total else "", fmt_num(h.get("body_weight_(kg)")),
            videos.get(meet_id, ""),
        ])

    if unresolved:
        # Fail loudly rather than drop meet links from the table.
        sys.exit("Could not find a unique Sport80 meet id for: " + "; ".join(unresolved))

    new_page = before + START + "\n\n" + render_table(rows) + "\n\n" + END + after
    if new_page == page:
        print("Lifting results unchanged.")
        return
    with open(args.page, "w", encoding="utf-8") as f:
        f.write(new_page)
    print(f"Updated {args.page} with {len(rows)} results.")


if __name__ == "__main__":
    main()
