"""Build (or update) movies.html from Criterion_Collection.csv.

For every film in the CSV this:
  1. looks it up on TMDB (validating by year and director),
  2. fetches US streaming / rent / buy availability,
  3. writes a sortable/filterable HTML table with a "Where to watch" link.

The report includes the Criterion Spine # and an "On my services" column that
flags films available on the subscriptions you mark in services.json. Every
subscription service seen across the films is added to services.json (as false)
on each run; edit that file to record what you pay for, then re-run. Columns are
click-to-sort and a checkbox filters down to films on your services.

TMDB does not expose rental/purchase *prices*, so the report shows which
services offer each option plus a link to the page where prices are listed.

Run:
    python build_report.py
    python build_report.py --limit 20      # quick test on the first 20 films
    python build_report.py --region GB     # a different country's availability
"""

import argparse
import csv
import html
import json
import os
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

from movies import API_V3, fetch_details, fetch_providers, find_director, search_movie

CSV_PATH = "Criterion_Collection.csv"
HTML_PATH = "movies.html"
CACHE_PATH = ".tmdb_cache.json"
SERVICES_PATH = "services.json"
MAX_WORKERS = 8


# --------------------------------------------------------------------------- #
# CSV reading
# --------------------------------------------------------------------------- #
def read_films(csv_path: str) -> list[dict]:
    """Read the CSV, skipping box-set header rows (blank director or year).

    The file isn't UTF-8, so we fall back to cp1252 to recover accented names.
    """
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            with open(csv_path, encoding=encoding, newline="") as handle:
                rows = list(csv.DictReader(handle))
            break
        except UnicodeDecodeError:
            continue
    else:
        sys.exit(f"Could not decode {csv_path} with any known encoding.")

    films = []
    for row in rows:
        title = (row.get("Title") or "").strip()
        director = (row.get("Director") or "").strip()
        year = (row.get("Year") or "").strip()
        spine = (row.get("Spine #") or "").strip()
        if not title or not director or not year:
            continue  # box-set header / anthology row -> skip
        films.append({"title": title, "director": director, "year": year, "spine": spine})
    return films


# --------------------------------------------------------------------------- #
# Matching helpers
# --------------------------------------------------------------------------- #
_STOPWORDS = {"and", "the"}


def _normalize(text: str) -> set[str]:
    """Lowercase, strip accents, split into word tokens (drop tiny/stop words)."""
    stripped = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z ]", " ", stripped.lower()).split()
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def director_matches(csv_director: str, tmdb_director: str) -> bool:
    """True if the two director strings share a meaningful name token."""
    return bool(_normalize(csv_director) & _normalize(tmdb_director))


def year_matches(csv_year: str, release_date: str) -> bool:
    """True if release year is within a year of the CSV year (re-releases drift)."""
    if not release_date or not csv_year.isdigit():
        return False
    return abs(int(release_date[:4]) - int(csv_year)) <= 1


# --------------------------------------------------------------------------- #
# TMDB resolution
# --------------------------------------------------------------------------- #
def resolve_film(session: requests.Session, film: dict) -> dict | None:
    """Find the best TMDB match for one film, validating year + director.

    Returns a dict with id/title/director/year/validated, or None if nothing found.
    """
    # First try: search scoped by year, validate the top hit.
    top = search_movie(session, film["title"], film["year"])
    candidates = [top] if top else []

    # If the top hit doesn't validate, widen the search (no year) and look deeper.
    def is_good(details: dict) -> bool:
        return year_matches(film["year"], details.get("release_date", "")) and \
            director_matches(film["director"], find_director(details))

    best = None
    for cand in candidates:
        details = fetch_details(session, cand["id"])
        if is_good(details):
            return _record(details, validated=True)
        best = best or details

    # Fallback: broaden search and score the top few candidates.
    params = {"query": film["title"]}
    resp = session.get(f"{API_V3}/search/movie", params=params, timeout=10)
    resp.raise_for_status()
    for cand in resp.json().get("results", [])[:3]:
        details = fetch_details(session, cand["id"])
        if is_good(details):
            return _record(details, validated=True)
        best = best or details

    return _record(best, validated=False) if best else None


def _record(details: dict, validated: bool) -> dict:
    return {
        "id": details["id"],
        "title": details["title"],
        "director": find_director(details),
        "year": (details.get("release_date") or "????")[:4],
        "validated": validated,
    }


# --------------------------------------------------------------------------- #
# Caching (lookups are stable; only providers are re-fetched each run)
# --------------------------------------------------------------------------- #
def load_cache() -> dict:
    if os.path.exists(CACHE_PATH):
        with open(CACHE_PATH, encoding="utf-8") as handle:
            return json.load(handle)
    return {}


def save_cache(cache: dict) -> None:
    with open(CACHE_PATH, "w", encoding="utf-8") as handle:
        json.dump(cache, handle, indent=2)


# --------------------------------------------------------------------------- #
# Streaming services the user subscribes to (services.json)
# --------------------------------------------------------------------------- #
_SERVICES_COMMENT = (
    "Set a service to true for each subscription you pay for, then re-run "
    "`python build_report.py`. This list auto-expands: every subscription "
    "(flatrate) service found across the films in your region is added here "
    "(as false) on each run, while your existing choices are kept. Names must "
    "match TMDB exactly, so letting the script fill in the list is most reliable."
)


def load_services() -> dict:
    if os.path.exists(SERVICES_PATH):
        with open(SERVICES_PATH, encoding="utf-8") as handle:
            return json.load(handle)
    return {"_comment": _SERVICES_COMMENT, "services": {}}


def update_services(doc: dict, seen_names: list[str]) -> dict:
    """Add any newly seen services as false; preserve existing selections."""
    doc.setdefault("_comment", _SERVICES_COMMENT)
    services = doc.setdefault("services", {})
    for name in seen_names:
        services.setdefault(name, False)
    # Keep the map alphabetised so the file is easy to scan/edit.
    doc["services"] = {name: services[name] for name in sorted(services)}
    return doc


def save_services(doc: dict) -> None:
    with open(SERVICES_PATH, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, indent=2)
        handle.write("\n")


# --------------------------------------------------------------------------- #
# HTML rendering
# --------------------------------------------------------------------------- #
def providers_text(entries: list[dict]) -> str:
    return ", ".join(html.escape(p["provider_name"]) for p in entries) if entries else "—"


def render_html(rows: list[dict], region: str, subscribed: set) -> str:
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = []
    for r in rows:
        watch = r["providers"]
        stream = providers_text(watch.get("flatrate", []))
        rent = providers_text(watch.get("rent", []))
        buy = providers_text(watch.get("buy", []))
        link = watch.get("link")
        link_cell = (
            f'<a href="{html.escape(link)}" target="_blank">Where to watch</a>'
            if link else "—"
        )
        flag = "" if r["validated"] else ' <span class="warn" title="Year/director did not fully match">?</span>'

        # "On my services": the subscription (flatrate) services I pay for that carry this film.
        mine = [p["provider_name"] for p in watch.get("flatrate", []) if p["provider_name"] in subscribed]
        mine_cell = ", ".join(html.escape(n) for n in mine) if mine else "—"

        spine = r.get("spine", "")
        spine_sort = spine if spine.isdigit() else ""  # numeric sort key (blank sorts last)

        body.append(
            f'<tr data-mine="{1 if mine else 0}">'
            f'<td data-sort="{spine_sort}">{html.escape(spine)}</td>'
            f"<td>{html.escape(r['title'])}{flag}</td>"
            f"<td>{html.escape(r['director'])}</td>"
            f"<td>{html.escape(r['year'])}</td>"
            f"<td>{stream}</td>"
            f"<td>{rent}</td>"
            f"<td>{buy}</td>"
            f'<td class="mine" data-sort="{len(mine)}">{mine_cell}</td>'
            f"<td>{link_cell}</td>"
            "</tr>"
        )

    subscribed_note = (
        "Matching against: <strong>" + html.escape(", ".join(sorted(subscribed))) + "</strong>."
        if subscribed
        else "No services selected yet &mdash; set some to <code>true</code> in "
        "<code>services.json</code> and re-run to populate <em>On my services</em>."
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Criterion Collection - Where to Watch</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #1a1a1a; }}
  h1 {{ margin-bottom: 0.25rem; }}
  .meta {{ color: #666; margin-bottom: 1rem; font-size: 0.9rem; }}
  .controls {{ margin-bottom: 1rem; font-size: 0.9rem; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ border: 1px solid #ddd; padding: 6px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #1a1a1a; color: #fff; position: sticky; top: 0; cursor: pointer; user-select: none; }}
  th:hover {{ background: #333; }}
  th.asc::after {{ content: " \\25B2"; }}
  th.desc::after {{ content: " \\25BC"; }}
  tr:nth-child(even) {{ background: #f7f7f7; }}
  td.mine:not(:empty) {{ color: #0a7d23; }}
  a {{ color: #0066cc; }}
  .warn {{ color: #c00; font-weight: bold; cursor: help; }}
</style>
</head>
<body>
<h1>Criterion Collection &mdash; Where to Watch</h1>
<p class="meta">
  Region: <strong>{region}</strong> &middot; {len(rows)} films &middot;
  generated {generated}.<br>
  Prices aren't provided by TMDB &mdash; click <em>Where to watch</em> for live rent/buy prices.
  A <span class="warn">?</span> marks a film whose year/director didn't fully match.<br>
  {subscribed_note}
</p>
<p class="controls">
  <label><input type="checkbox" id="onlyMine" onclick="applyFilter()"> Only show films on my services</label>
  &middot; click any column header to sort.
</p>
<table>
<thead>
<tr>
  <th onclick="sortTable(0)">Spine #</th>
  <th onclick="sortTable(1)">Title</th>
  <th onclick="sortTable(2)">Director</th>
  <th onclick="sortTable(3)">Year</th>
  <th onclick="sortTable(4)">Streaming</th>
  <th onclick="sortTable(5)">Rent</th>
  <th onclick="sortTable(6)">Buy</th>
  <th onclick="sortTable(7)">On my services</th>
  <th onclick="sortTable(8)">Watch</th>
</tr>
</thead>
<tbody>
{chr(10).join(body)}
</tbody>
</table>
<script>
function applyFilter() {{
  var only = document.getElementById('onlyMine').checked;
  document.querySelectorAll('tbody tr').forEach(function (tr) {{
    tr.style.display = (only && tr.dataset.mine !== '1') ? 'none' : '';
  }});
}}
function cellKey(tr, col) {{
  var cell = tr.children[col];
  var d = cell.getAttribute('data-sort');
  return (d !== null) ? d : cell.textContent.trim();
}}
function sortTable(col) {{
  var tbody = document.querySelector('tbody');
  var rows = Array.prototype.slice.call(tbody.querySelectorAll('tr'));
  var headers = document.querySelectorAll('thead th');
  var th = headers[col];
  var asc = th.dataset.asc !== 'true';
  headers.forEach(function (h) {{ h.removeAttribute('data-asc'); h.classList.remove('asc', 'desc'); }});
  th.dataset.asc = asc;
  th.classList.add(asc ? 'asc' : 'desc');
  var numeric = rows.every(function (tr) {{ var k = cellKey(tr, col); return k === '' || !isNaN(parseFloat(k)); }});
  rows.sort(function (a, b) {{
    var ka = cellKey(a, col), kb = cellKey(b, col);
    if (numeric) {{
      var na = (ka === '' ? Infinity : parseFloat(ka));
      var nb = (kb === '' ? Infinity : parseFloat(kb));
      return asc ? na - nb : nb - na;
    }}
    return asc ? ka.localeCompare(kb) : kb.localeCompare(ka);
  }});
  rows.forEach(function (tr) {{ tbody.appendChild(tr); }});
}}
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser(description="Build movies.html from the Criterion CSV.")
    parser.add_argument("--limit", type=int, help="only process the first N films (for testing)")
    parser.add_argument("--region", default="US", help="provider region, e.g. US, GB, CA")
    parser.add_argument("--csv", default=CSV_PATH, help="path to the input CSV")
    parser.add_argument("--out", default=HTML_PATH, help="path to the output HTML")
    parser.add_argument("--refresh", action="store_true", help="ignore cached TMDB lookups")
    args = parser.parse_args()

    load_dotenv()
    token = os.environ.get("TMDB_TOKEN")
    if not token:
        sys.exit("Error: set TMDB_TOKEN in your .env file first.")

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"

    films = read_films(args.csv)
    if args.limit:
        films = films[: args.limit]
    print(f"Read {len(films)} films from {args.csv}.")

    cache = {} if args.refresh else load_cache()

    # --- Phase 1: resolve each film to a TMDB id (cached, so reruns are cheap) ---
    def resolve_one(film: dict) -> dict | None:
        key = f"{film['title']}|{film['year']}"
        if key in cache:
            return cache[key]
        try:
            record = resolve_film(session, film)
        except requests.RequestException as exc:
            print(f"  ! lookup failed for {film['title']!r}: {exc}")
            return None
        if record:
            cache[key] = record
        return record

    print("Resolving films on TMDB...")
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        resolved = list(pool.map(resolve_one, films))

    save_cache(cache)
    # Re-attach the Spine # from the CSV (it's not part of the cached TMDB record).
    rows = [{**record, "spine": film.get("spine", "")}
            for film, record in zip(films, resolved) if record]
    print(f"Resolved {len(rows)}/{len(films)} films "
          f"({sum(1 for r in rows if not r['validated'])} with weak matches).")

    # --- Phase 2: fetch current where-to-watch info (always fresh) ---
    def add_providers(record: dict) -> dict:
        try:
            record["providers"] = fetch_providers(session, record["id"], args.region)
        except requests.RequestException:
            record["providers"] = {}
        return record

    print(f"Fetching {args.region} streaming/rent/buy availability...")
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        rows = list(pool.map(add_providers, rows))

    # --- Update the list of selectable services from what we actually saw ---
    services_doc = load_services()
    seen = sorted({p["provider_name"]
                   for r in rows for p in r["providers"].get("flatrate", [])})
    update_services(services_doc, seen)
    save_services(services_doc)
    subscribed = {name for name, on in services_doc.get("services", {}).items() if on}
    if subscribed:
        print(f"Matching against {len(subscribed)} subscribed service(s): "
              f"{', '.join(sorted(subscribed))}.")
    else:
        print(f"No services selected yet -- set some to true in {SERVICES_PATH} and re-run.")

    # --- Write the report ---
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(render_html(rows, args.region, subscribed))
    print(f"Wrote {args.out} ({len(rows)} films).")


if __name__ == "__main__":
    main()
