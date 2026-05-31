"""A small command-line tool that looks up movies via the TMDB REST API.

Usage:
    python movies.py "The Matrix"
    python movies.py "Blade Runner" --year 1982

Requires a free TMDB API Read Access Token
(https://www.themoviedb.org/settings/api),
set in the TMDB_TOKEN environment variable.
"""

import argparse
import os
import sys

import requests
from dotenv import load_dotenv

API_BASE = "https://api.themoviedb.org/3"


def search_movie(session: requests.Session, title: str, year: str | None = None) -> dict | None:
    """Find a movie by title, returning the top match (or None if none found)."""
    params = {"query": title}
    if year:
        params["year"] = year

    response = session.get(f"{API_BASE}/search/movie", params=params, timeout=10)
    response.raise_for_status()
    results = response.json()["results"]
    return results[0] if results else None


def fetch_details(session: requests.Session, movie_id: int) -> dict:
    """Fetch full movie details, including credits (for the director)."""
    params = {"append_to_response": "credits"}
    response = session.get(f"{API_BASE}/movie/{movie_id}", params=params, timeout=10)
    response.raise_for_status()
    return response.json()


def fetch_providers(session: requests.Session, movie_id: int, region: str = "US") -> dict:
    """Fetch where-to-watch info (streaming/rent/buy) for one region.

    TMDB returns provider *names* only -- no prices -- plus a 'link' to a
    JustWatch-powered page where live prices are shown.
    """
    response = session.get(f"{API_BASE}/movie/{movie_id}/watch/providers", timeout=10)
    response.raise_for_status()
    return response.json().get("results", {}).get(region, {})


def find_director(details: dict) -> str:
    """Pull the director's name out of the credits crew list."""
    crew = details.get("credits", {}).get("crew", [])
    directors = [person["name"] for person in crew if person.get("job") == "Director"]
    return ", ".join(directors) if directors else "N/A"


def print_movie(details: dict) -> None:
    """Pretty-print the fields we care about."""
    year = (details.get("release_date") or "????")[:4]
    genres = ", ".join(g["name"] for g in details.get("genres", [])) or "N/A"
    runtime = details.get("runtime")
    runtime_str = f"{runtime} min" if runtime else "N/A"
    rating = details.get("vote_average")
    rating_str = f"{rating:.1f}/10" if rating else "N/A"

    print(f"\n{details['title']} ({year})")
    print("-" * 40)
    print(f"Rating:   {rating_str}")
    print(f"Genre:    {genres}")
    print(f"Director: {find_director(details)}")
    print(f"Runtime:  {runtime_str}")
    print(f"\n{details.get('overview', '')}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Look up a movie via the TMDB API.")
    parser.add_argument("title", help="movie title to search for")
    parser.add_argument("--year", help="release year, to disambiguate")
    args = parser.parse_args()

    load_dotenv()  # read credentials from the .env file into the environment
    token = os.environ.get("TMDB_TOKEN")
    if not token:
        sys.exit("Error: set TMDB_TOKEN in your .env file first.")

    # A Session lets us set the auth header once and reuse it (and the
    # underlying TCP connection) across both API calls.
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"

    match = search_movie(session, args.title, args.year)
    if match is None:
        sys.exit(f"Not found: no movie matching {args.title!r}")

    details = fetch_details(session, match["id"])
    print_movie(details)


if __name__ == "__main__":
    main()
