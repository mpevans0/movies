---
name: tmdb-app
description: Conventions for building new applications against The Movie Database (TMDB) REST API (both v3 and v4) in this repo. Use whenever a prompt asks to create, extend, or script anything that calls TMDB — movie/TV/person lookups, search, credits, watch providers, images, discover, account lists, etc. — so new code matches the existing auth, session, and error-handling patterns.
---

# Building TMDB applications

This repo talks to **The Movie Database (TMDB) REST API**, and new apps may use
**both the v3 and v4 APIs**. The same Bearer token authenticates both, so pick
whichever version exposes the endpoint you need. Follow these conventions so
every new app authenticates and behaves like the existing tools (`movies.py`,
`build_report.py`).

## Authentication — always the same

- The credential is a **v4 Read Access Token (Bearer)** stored in `.env` as
  `TMDB_TOKEN`. `.env` is gitignored; **never** hardcode the token, print it, or
  commit it.
- **When setting up a new app:** if `.env` is missing, or it exists but `TMDB_TOKEN`
  is absent or blank, create/update `.env` with an empty `TMDB_TOKEN=` line and prompt
  the user to paste in their token before continuing. Match the repo's format — no
  spaces or quotes around the value (`TMDB_TOKEN=your-token`).
- This single Bearer token authenticates **both v3 and v4** endpoints — send it as
  an `Authorization: Bearer` header in every request, regardless of version. Do
  **not** use the older `?api_key=` query-param style; this project standardizes on
  the Bearer token.
- In the app's own code, load it with `python-dotenv` and still fail fast with a clear
  message if it's missing at runtime (the setup step above should have populated it).

```python
import os, sys
import requests
from dotenv import load_dotenv

API_V3 = "https://api.themoviedb.org/3"  # bulk of read endpoints
API_V4 = "https://api.themoviedb.org/4"  # newer list / account endpoints

load_dotenv()
token = os.environ.get("TMDB_TOKEN")
if not token:
    sys.exit("Error: set TMDB_TOKEN in your .env file first.")

# One Session: set the auth header once, reuse the connection for every call.
session = requests.Session()
session.headers["Authorization"] = f"Bearer {token}"
```

## Calling the API

- Build URLs from `API_V3` or `API_V4` depending on the endpoint — never paste
  the bare host into a string. Choose the version per the guidance below.
- Pass query options via the `params=` dict, always set `timeout=10`, and call
  `response.raise_for_status()` before reading the body.
- Wrap each logical API operation in a small, single-purpose function that takes
  the `session` as its first argument (see `search_movie`, `fetch_details`,
  `fetch_providers` in `movies.py`). Reuse those functions by importing from
  `movies` rather than re-implementing them.

### Choosing v3 vs v4

- **v3 (`API_V3`)** — the default for almost everything: search, movie/TV/person
  details, credits, discover, watch providers, images, configuration. All existing
  code uses v3.
- **v4 (`API_V4`)** — reach for it for the features that only exist there, chiefly
  the redesigned **lists** API (create/update lists, add/remove items with richer
  payloads) and **account** endpoints. v4 tends to take JSON bodies and return
  paginated `results`. Note its responses are shaped differently from v3 — don't
  assume a v3 field exists on a v4 payload.
- When a capability exists in both, prefer v3 for consistency with the current code.

- Common v3 endpoints already in use:
  - `GET /search/movie?query=...&year=...` — find a film.
  - `GET /movie/{id}?append_to_response=credits` — details + crew/cast in one call.
    Prefer `append_to_response` over extra round-trips.
  - `GET /movie/{id}/watch/providers` — where-to-watch, keyed by region under
    `results.<REGION>` (e.g. `US`, `GB`). TMDB gives provider *names* and a
    JustWatch `link`, **not** prices.

```python
def search_movie(session, title, year=None):
    params = {"query": title}
    if year:
        params["year"] = year
    resp = session.get(f"{API_V3}/search/movie", params=params, timeout=10)
    resp.raise_for_status()
    results = resp.json()["results"]
    return results[0] if results else None


def get_list(session, list_id, page=1):
    """Fetch a list via the v4 API (richer than the v3 list endpoint)."""
    resp = session.get(f"{API_V4}/list/{list_id}", params={"page": page}, timeout=10)
    resp.raise_for_status()
    return resp.json()
```

## Patterns to keep

- **Errors:** let `raise_for_status()` raise `requests.RequestException`; catch it
  at the batch/loop level, log a readable warning, and continue rather than
  crashing the whole run.
- **Concurrency:** for bulk lookups use `ThreadPoolExecutor` (see `build_report.py`,
  `MAX_WORKERS = 8`). Keep it modest to respect TMDB rate limits.
- **Caching:** stable lookups (id/title/director resolution) belong in a JSON
  cache like `.tmdb_cache.json` (gitignored); only re-fetch volatile data (e.g.
  watch providers) on every run. Add new cache files to `.gitignore`.
- **CLI:** use `argparse` with a module docstring showing example invocations,
  matching the style of `movies.py` / `build_report.py`.
- **Dependencies:** stick to `requests` + `python-dotenv` (in `requirements.txt`).
  If a new app needs another package, add it there.

## Setup reminder (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Quick checklist for a new TMDB app

1. Ensure `.env` has a `TMDB_TOKEN=` line; if it's missing or blank, create it and
   prompt the user for their token before continuing.
2. `load_dotenv()` + read `TMDB_TOKEN`, exit cleanly if still absent at runtime.
3. Create a `requests.Session` with the Bearer header (works for v3 and v4).
4. Pick `API_V3` (default) or `API_V4` (lists/account) for each endpoint.
5. Write small `session`-first functions per endpoint (or import from `movies`).
6. `params=`, `timeout=10`, `raise_for_status()` on every request.
7. Cache stable data, fetch volatile data fresh, thread bulk work.
8. Don't log, commit, or hardcode the token.
