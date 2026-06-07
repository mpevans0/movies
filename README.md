# movies

Tools for exploring films via the [TMDB](https://www.themoviedb.org/) REST API:

- **`movies.py`** — a command-line tool to look up a single movie's details.
- **`build_report.py`** — reads `Criterion_Collection.csv` and builds `movies.html`,
  a where-to-watch report (streaming / rent / buy availability) for every film. The
  table is click-to-sort (including by Spine #) and can filter to films on the
  services you subscribe to, configured in `services.json`.

## Setup

1. **Create and activate a virtual environment** (keeps this project's packages isolated):

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install dependencies:**

   ```powershell
   pip install -r requirements.txt
   ```

3. **Get free TMDB credentials**: create an account at <https://www.themoviedb.org/>,
   then copy the **API Read Access Token** (and, if you want v3 calls, the **API Key**)
   from <https://www.themoviedb.org/settings/api>. Create a `.env` file in the project root:

   ```
   TMDB_TOKEN=your-read-access-token
   TMDB_API_KEY=your-v3-api-key
   ```

   `.env` is gitignored, so your credentials stay out of version control.

## Usage

Look up a single movie:

```powershell
python movies.py "The Matrix"
python movies.py "Blade Runner" --year 1982
```

Build the Criterion where-to-watch report (writes `movies.html`):

```powershell
python build_report.py                # all films, US availability
python build_report.py --limit 20     # quick test on the first 20 films
python build_report.py --region GB     # a different country's availability
python build_report.py --refresh       # ignore the cached TMDB lookups
```

The first run resolves every film against TMDB and caches the matches in
`.tmdb_cache.json`; later runs reuse those and only re-fetch the (frequently
changing) streaming/rent/buy availability.

### Marking the services you pay for

`build_report.py` writes/updates **`services.json`**, a list of every subscription
(flatrate) streaming service it finds across the films. Open it and set the ones
you subscribe to from `false` to `true`:

```json
"services": {
  "Max": true,
  "The Criterion Channel": true,
  "Netflix": false
}
```

Re-run `python build_report.py` and the report's **On my services** column will
list, per film, which of your services carry it. In `movies.html` you can sort by
any column (click its header) and tick **Only show films on my services** to filter.
New services are appended to `services.json` (as `false`) on every run, so your
selections are preserved. Unlike `.env` and the cache, `services.json` is meant to
be kept (and committed) — it holds your choices.

### A note on prices

TMDB reports *which* services let you stream, rent, or buy a film, but not the
actual prices. Each row in the report links to the film's TMDB "Where to watch"
page, where current rent/buy prices are shown.
