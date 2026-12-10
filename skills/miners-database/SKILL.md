---
name: miners-database
description: Rebuild the gold/silver miners mine-level database (spreadsheet + website) from company annual reports. Use when asked to update, rebuild, or extend the miners database, add a company or ETF, refresh financials, or regenerate the website.
---

# Miners Database — rebuild skill

This repo holds a mine-level database of gold & silver miners (and royalty/streaming
companies) held by precious-metals ETFs: per-mine ownership, grades, reserves,
production, cost structure, royalty/stream interests, ETF holdings, and company
financials. Everything is derived from published annual reports — no estimates.

## Repo layout

- `index.html` — the website (served by GitHub Pages). Fully self-contained,
  data embedded, no backend.
- `miners-mine-data.xlsx` — the built spreadsheet (10 sheets).
- `scripts/` — build & data-fetch scripts (run with `python3`).
- `data/companies/` — one `<TICKER>.json` per company: mine-level extraction.
- `data/portfolio/` — one `<TICKER>.json` per royalty/streaming company:
  full royalty/stream portfolio.
- `data/webapp/` — flattened `{"columns","rows"}` JSON per sheet; this is what
  `index.html` embeds.
- `data/etf/` — ETF holdings CSVs, methodology JSON, price snapshots
  (work-in-progress area for the ETF-expansion pass).
- `reports/` — **not committed**. Download annual reports yourself here,
  one folder per ticker (see `reports/README.md`).
- `docs/BUILD_NOTES.md` — sheet schemas, join keys, UI wiring notes.

## Full rebuild pipeline

1. **ETF holdings.** Download the current holdings list for each covered ETF
   (GDX, GDXJ, SIL, SILJ, GBUG, RING, AUAU, SGDM, SGDJ, GOAU, SLVP) from the
   issuer site (vaneck.com, ishares.com, globalxetfs.com, amplifyetfs.com,
   sprottetfs.com, usglobaletfs.com) or stockanalysis.com/etf as fallback.
   Save to `data/etf/holdings/<ETF>.csv`. Record source URL + as-of date.
2. **Diff tickers** against `data/companies/` to find new companies.
3. **Download annual reports** into `reports/<TICKER>/` (latest 10-K / 40-F /
   AIF; FY2025 preferred). See `reports/README.md` for sources.
4. **Extract** each report into `data/companies/<TICKER>.json` following the
   existing schema (copy the closest existing file as a template). Fields per
   mine: name, country, ownership %, type, status, annual gold/silver oz, head
   grades (g/t), reserve tonnes & oz, cash cost $/oz, AISC $/oz, capex, notes,
   report URL, fiscal year. **Never fabricate** — blank + note when undisclosed.
   For royalty/streamers also write `data/portfolio/<TICKER>.json` with every
   material interest: asset, operator, country, commodity, interest type
   (e.g. `2% NSR`, `25% silver stream`), attributable production, revenue.
5. **Financials.** `scripts/fetch_prices.py` pulls price/market-cap/shares-out
   (Yahoo Finance); `scripts/extract_fundamentals.py` reads revenue/EBITDA/debt/
   cash from the reports in `reports/`; `scripts/qa_fundamentals.py` sanity-checks.
6. **Build the spreadsheet:** `python3 scripts/build_spreadsheet.py`
   → writes `miners-mine-data.xlsx` (needs `pip install openpyxl`).
   `data/mine_coordinates.csv` is left-joined into the Mines sheet as
   `latitude`/`longitude` columns (blank where no confident match — never
   fabricated).
6b. **Geocode new mines** (only needed when mines were added/renamed):
   `python3 scripts/geocode_mines.py` queries OpenStreetMap Nominatim for each
   unique (mine, country) pair from the Mines sheet and caches results in
   `data/geocode_cache.json` (confidence: high/medium/low/none). It is
   resumable — re-runs skip cached pairs. Then
   `python3 scripts/write_coords_csv.py` regenerates
   `data/mine_coordinates.csv` from the cache, and re-run step 6 to bake the
   coordinates into the spreadsheet. Respect Nominatim's usage policy
   (~1 req/sec; the script throttles itself).
7. **Flatten for the web:** convert each sheet to `data/webapp/<sheet>.json`
   as `{"columns": [...], "rows": [...]}` (see `docs/BUILD_NOTES.md`).
8. **Rebuild the site:** `python3 scripts/build_website.py` regenerates
   `index.html` from `data/webapp/*.json` plus the DuckDB price cache — it
   surgically replaces the embedded `DATA`, `PRICE_HISTORY` and `YAHOO_TICKER`
   blobs, leaving app code untouched. (Keep the page a single self-contained
   file so GitHub Pages serves it with no backend.) Then `git add -A && git commit`.

## Price history (charts)

- `scripts/fetch_price_history.py` pulls ~5y of daily bars from Yahoo Finance
  into the local cache `data/prices.duckdb` (tables: `tickers`, `prices`;
  universe = all miners + 12 ETFs + gold/silver via COMEX futures `GC=F`/`SI=F`).
  Re-runs are incremental with `--incremental`; already-fetched tickers are
  never re-pulled. Also writes `data/ticker_map.json` (company → Yahoo symbol).
- `scripts/prices_db.py` holds the schema and read/write helpers.
- Nightly automation: `.github/workflows/nightly-prices.yml` and `Jenkinsfile`
  both run the incremental fetch + `build_website.py` and push, so Pages
  redeploys with fresh charts.

## Filing monitor (quarterly / annual updates, no LLM)

- `scripts/monitor_filings.py` polls SEC EDGAR's submissions API for the
  companies in `data/webapp/companies.json` (ticker → CIK from EDGAR's
  `company_tickers.json`, cached in `data/edgar_company_tickers.json`; a match
  is accepted only when the EDGAR registrant name shares a distinctive token
  with our company name — TSX/ASX ticker collisions are reported as
  "ambiguous", never guessed). Watched forms: 10-K, 10-Q, 40-F, 20-F, 6-K
  (+ amendments). State: `data/filings_ledger.json` (accession numbers seen
  per company); run summary: `data/filings_last_run.json`.
- The first run **seeds** the ledger with current filings and downloads
  nothing; later runs download only genuinely new filings into
  `reports/<TICKER>/` — the primary document as filed (.htm) plus a
  tag-stripped .txt (the extractor reads plain text; EDGAR's raw submission
  files embed HTML it cannot parse). `--download-since YYYY-MM-DD` at seed
  time also pulls recent filings; `--dry-run` reports without downloading.
- Deterministic financials chain (all repo-relative paths; working files in
  `data/`): `fetch_prices.py` → `fix_prices.py` (splits FX into
  `data/fx_raw.json`) → `extract_fundamentals.py` (regex extraction from
  `reports/` → `data/fundamentals_raw.json`) → `build_financials_csv.py`
  (→ `data/company_financials_partial.csv`) → spreadsheet/site rebuild.
- Guardrails: the extractor was tuned on annual reports — on quarterly
  statements it gets most core fields but can miss or mis-pick some (QA with
  `scripts/qa_fundamentals.py`); never overwrite an existing non-null value
  with a null or an implausible jump without flagging it. Mine-level
  quarterly data (per-mine production, AISC from MD&A) is NOT covered by the
  deterministic chain — reserves/resources only update from annual reports.

## Sheet join keys (for the ETF → miner → mine → royalty chain)

- `ETF Holdings.company_ticker` → `Companies` / `Mines` (by company)
- `Mines`: mine name + country → `Mine Links` → `Royalties & Streams`
- `Mine Links.mine_in_database` = No → royalty asset on a non-ETF operator's mine

## Conventions

- Units: oz (troy), g/t, USD. Flag any conversion (e.g. AUD costs, ZAR→USD).
- `null`/blank = not disclosed by the company. Note the basis of every cost
  figure (per Au oz / per Ag oz / per GEO).
- Every sheet row carries its source: report URL + fiscal year + extraction date.
