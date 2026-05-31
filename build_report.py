"""Build (or update) movies.html from Criterion_Collection.csv.

For every film in the CSV this:
  1. looks it up on TMDB (validating by year and director),
  2. fetches US streaming / rent / buy availability,
  3. writes a simple HTML table with a "Where to watch" link.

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

from movies import fetch_details, fetch_providers, find_director, search_movie

CSV_PATH = "Criterion_Collection.csv"
HTML_PATH = "movies.html"
CACHE_PATH = ".tmdb_cache.json"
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
        if not title or not director or not year:
            continue  # box-set header / anthology row -> skip
        films.append({"title": title, "director": director, "year": year})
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
    resp = session.get("https://api.themoviedb.org/3/search/movie", params=params, timeout=10)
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
# HTML rendering
# --------------------------------------------------------------------------- #
def providers_text(entries: list[dict]) -> str:
    return ", ".join(html.escape(p["provider_name"]) for p in entries) if entries else "—"


def render_html(rows: list[dict], region: str) -> str:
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
        body.append(
            "<tr>"
            f"<td>{html.escape(r['title'])}{flag}</td>"
            f"<td>{html.escape(r['director'])}</td>"
            f"<td>{html.escape(r['year'])}</td>"
            f"<td>{stream}</td>"
            f"<td>{rent}</td>"
            f"<td>{buy}</td>"
            f"<td>{link_cell}</td>"
            "</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Criterion Collection - Where to Watch</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #1a1a1a; }}
  h1 {{ margin-bottom: 0.25rem; }}
  .meta {{ color: #666; margin-bottom: 1.5rem; font-size: 0.9rem; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ border: 1px solid #ddd; padding: 6px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #1a1a1a; color: #fff; position: sticky; top: 0; }}
  tr:nth-child(even) {{ background: #f7f7f7; }}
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
  A <span class="warn">?</span> marks a film whose year/director didn't fully match.
</p>
<table>
<thead>
<tr><th>Title</th><th>Director</th><th>Year</th><th>Streaming</th><th>Rent</th><th>Buy</th><th>Watch</th></tr>
</thead>
<tbody>
{chr(10).join(body)}
</tbody>
</table>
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
    rows = [r for r in resolved if r]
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

    # --- Write the report ---
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(render_html(rows, args.region))
    print(f"Wrote {args.out} ({len(rows)} films).")


if __name__ == "__main__":
    main()
