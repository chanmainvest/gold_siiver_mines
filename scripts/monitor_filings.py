#!/usr/bin/env python3
"""Monitor SEC EDGAR for new periodic filings (10-K / 10-Q / 40-F / 20-F / 6-K)
from the miners in data/webapp/companies.json, and download new ones into
reports/<TICKER>/ (primary document as filed, plus a tag-stripped .txt that
scripts/extract_fundamentals.py can parse). Fully deterministic — no LLM.

How it works:
- Ticker -> CIK comes from EDGAR's own company_tickers.json (cached in
  data/edgar_company_tickers.json, refreshed when older than 7 days).
  Each company's Tickers list is tried in order; a match is accepted only if
  the EDGAR registrant name shares a distinctive token with our company name
  (guards against TSX/US ticker collisions). Unmatched and ambiguous
  companies are reported, never guessed.
- Filing state lives in data/filings_ledger.json (accession numbers seen per
  company). FIRST RUN SEEDS the ledger with each company's current filings
  and downloads nothing, so the monitor only ever fetches filings that are
  new relative to the seed. Pass --download-since YYYY-MM-DD at seed time to
  also pull filings made on/after that date.
- Downloads are the filing's primary document from EDGAR Archives, saved as
  filed (.htm) plus a tag-stripped .txt twin — the fundamentals extractor
  parses the .txt (it was built for plain text, and EDGAR's raw submission
  files embed HTML it cannot read).
- A machine-readable run summary is written to data/filings_last_run.json
  and printed to stdout.

SEC fair access: descriptive User-Agent, throttled to ~5 requests/sec max.
Usage:
  python3 scripts/monitor_filings.py                 # seed first run, then incremental
  python3 scripts/monitor_filings.py --dry-run       # report new filings, download nothing
  python3 scripts/monitor_filings.py --seed --download-since 2026-10-01
  python3 scripts/monitor_filings.py --refresh-map   # force-refresh the ticker->CIK map
"""
import argparse, json, os, re, sys, time
import urllib.request, urllib.error
from datetime import date, datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMPANIES = os.path.join(REPO, 'data', 'webapp', 'companies.json')
LEDGER = os.path.join(REPO, 'data', 'filings_ledger.json')
MAP_CACHE = os.path.join(REPO, 'data', 'edgar_company_tickers.json')
LAST_RUN = os.path.join(REPO, 'data', 'filings_last_run.json')
REPORTS = os.path.join(REPO, 'reports')

UA = 'ChanmaInvestment miners monitor/1.0'
THROTTLE = 0.2  # seconds between SEC requests (SEC allows 10/sec)
MAP_MAX_AGE_DAYS = 7
WATCH_FORMS = {'10-K', '10-K/A', '10-Q', '10-Q/A', '40-F', '40-F/A',
               '20-F', '20-F/A', '6-K', '6-K/A'}

STOPWORDS = {'the', 'and', 'of', 'inc', 'corp', 'corporation', 'ltd', 'limited',
             'plc', 'sa', 'ag', 'nv', 'co', 'company', 'group', 'holdings',
             'holding', 'mining', 'mines', 'minerals', 'gold', 'silver',
             'resources', 'international', 'global'}


def http_get(url, binary=False):
    req = urllib.request.Request(url, headers={'User-Agent': UA,
                                               'Accept-Encoding': 'gzip, deflate',
                                               'Host': urllib.parse.urlparse(url).netloc})
    time.sleep(THROTTLE)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
        if r.headers.get('Content-Encoding') == 'gzip':
            import gzip
            data = gzip.decompress(data)
    return data if binary else data.decode('utf-8', errors='replace')


def name_tokens(name):
    toks = re.findall(r'[a-z0-9]+', name.lower())
    return {t for t in toks
            if t not in STOPWORDS and (len(t) >= 3 or (len(t) >= 2 and any(c.isdigit() for c in t)))}


def squashed(name):
    return ''.join(t for t in re.findall(r'[a-z0-9]+', name.lower()) if t not in STOPWORDS)


def names_compatible(ours, theirs):
    """Accept a ticker->CIK match only if the registrant name shares a
    distinctive token with our company name (collision guard), or the
    squashed names (stopwords removed) are effectively identical."""
    a, b = name_tokens(ours), name_tokens(theirs)
    if a and b and (a & b):
        return True
    sa, sb = squashed(ours), squashed(theirs)
    if sa and sa == sb:
        return True
    if len(sa) >= 6 and len(sb) >= 6 and (sa in sb or sb in sa):
        return True
    return False


def load_ticker_map(refresh=False):
    if not refresh and os.path.exists(MAP_CACHE):
        age_days = (time.time() - os.path.getmtime(MAP_CACHE)) / 86400
        if age_days < MAP_MAX_AGE_DAYS:
            return json.load(open(MAP_CACHE))
    raw = http_get('https://www.sec.gov/files/company_tickers.json')
    entries = json.loads(raw)
    m = {}
    for e in entries.values():
        m[e['ticker'].upper()] = {'cik': int(e['cik_str']), 'title': e['title']}
    json.dump(m, open(MAP_CACHE, 'w'), indent=0)
    return m


def load_ledger():
    if os.path.exists(LEDGER):
        return json.load(open(LEDGER))
    return {'version': 1, 'seeded_at': None, 'companies': {}, 'unmatched': [], 'ambiguous': []}


def recent_filings(cik):
    url = 'https://data.sec.gov/submissions/CIK%010d.json' % cik
    d = json.loads(http_get(url))
    rec = d['filings']['recent']
    out = []
    for i, form in enumerate(rec['form']):
        if form in WATCH_FORMS:
            out.append({'accession': rec['accessionNumber'][i],
                        'form': form,
                        'filing_date': rec['filingDate'][i],
                        'report_date': rec['reportDate'][i],
                        'primary_document': rec['primaryDocument'][i]})
    return out


def strip_html_to_text(raw):
    import html as htmllib
    t = re.sub(r'(?is)<(script|style).*?</\1>', ' ', raw)
    t = re.sub(r'(?i)</(tr|div|p|table|h[1-6]|li)>', '\n', t)
    t = re.sub(r'(?i)<td[^>]*>', ' ', t)
    t = re.sub(r'(?s)<[^>]+>', '', t)
    t = htmllib.unescape(t)
    lines = [re.sub(r'\s+', ' ', ln).strip() for ln in t.split('\n')]
    return '\n'.join(ln for ln in lines if ln)


def download_filing(cik, filing, folder):
    """Download the filing's primary document into folder. HTML filings are
    saved as filed (.htm) plus a tag-stripped .txt the extractor can parse.
    Returns (main_path, total_bytes)."""
    acc = filing['accession']
    acc_nodash = acc.replace('-', '')
    doc = filing['primary_document']
    url = 'https://www.sec.gov/Archives/edgar/data/%d/%s/%s' % (cik, acc_nodash, doc)
    os.makedirs(folder, exist_ok=True)
    stem = '%s_%s_%s' % (filing['filing_date'], filing['form'].replace('/', '-'), acc)
    if doc.lower().endswith(('.htm', '.html')):
        raw = http_get(url)
        htm_path = os.path.join(folder, stem + '.htm')
        with open(htm_path, 'w', encoding='utf-8') as fh:
            fh.write(raw)
        txt_path = os.path.join(folder, stem + '.txt')
        with open(txt_path, 'w', encoding='utf-8') as fh:
            fh.write(strip_html_to_text(raw))
        return txt_path, len(raw)
    data = http_get(url, binary=True)
    path = os.path.join(folder, stem + os.path.splitext(doc)[1].lower())
    with open(path, 'wb') as fh:
        fh.write(data)
    return path, len(data)


def main():
    ap = argparse.ArgumentParser(description='Monitor EDGAR for new miner filings.')
    ap.add_argument('--dry-run', action='store_true', help='report new filings, download nothing')
    ap.add_argument('--seed', action='store_true', help='force a (re)seed of the ledger')
    ap.add_argument('--download-since', metavar='YYYY-MM-DD',
                    help='at seed time, also download filings on/after this date')
    ap.add_argument('--refresh-map', action='store_true', help='force-refresh the ticker->CIK map')
    args = ap.parse_args()

    rows = json.load(open(COMPANIES))['rows']
    tmap = load_ticker_map(refresh=args.refresh_map)
    ledger = load_ledger()
    seeding = args.seed or ledger.get('seeded_at') is None
    since = args.download_since if seeding else None

    summary = {'run_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
               'mode': 'seed' if seeding else 'incremental',
               'dry_run': args.dry_run,
               'matched': 0, 'unmatched': [], 'ambiguous': [],
               'new_filings': [], 'downloaded': [], 'errors': []}

    for r in rows:
        key = r['Tickers']
        company = r['Company']
        tickers = [t.strip().upper() for t in key.split(',') if t.strip()]
        match, tried = None, []
        for t in tickers:
            hit = tmap.get(t)
            if not hit:
                continue
            if names_compatible(company, hit['title']):
                match = {'ticker': t, 'cik': hit['cik'], 'title': hit['title']}
                break
            tried.append({'ticker': t, 'edgar_title': hit['title']})
        if match is None:
            (summary['ambiguous'] if tried else summary['unmatched']).append(
                {'company': company, 'tickers': key, 'candidates': tried})
            continue
        summary['matched'] += 1
        entry = ledger['companies'].setdefault(key, {'company': company, 'cik': match['cik'],
                                                      'ticker': match['ticker'], 'seen': {}})
        entry['company'], entry['cik'], entry['ticker'] = company, match['cik'], match['ticker']
        try:
            filings = recent_filings(match['cik'])
        except Exception as e:
            summary['errors'].append({'company': company, 'error': str(e)})
            continue
        for f in filings:
            acc = f['accession']
            if acc in entry['seen']:
                continue
            is_new = not seeding or (since and f['filing_date'] >= since)
            if not is_new:
                entry['seen'][acc] = {'form': f['form'], 'filing_date': f['filing_date'],
                                      'report_date': f['report_date'], 'downloaded': False}
                continue
            rec = {'company': company, 'tickers': key, 'form': f['form'],
                   'filing_date': f['filing_date'], 'report_date': f['report_date'],
                   'accession': acc}
            summary['new_filings'].append(rec)
            got = False
            if not args.dry_run:
                try:
                    folder = os.path.join(REPORTS, tickers[0])
                    path, nbytes = download_filing(match['cik'], f, folder)
                    summary['downloaded'].append({**rec, 'path': os.path.relpath(path, REPO),
                                                  'bytes': nbytes})
                    got = True
                except Exception as e:
                    summary['errors'].append({'company': company, 'accession': acc,
                                              'error': 'download failed: %s' % e})
            entry['seen'][acc] = {'form': f['form'], 'filing_date': f['filing_date'],
                                  'report_date': f['report_date'], 'downloaded': got}
        entry['last_checked'] = summary['run_at']

    if seeding:
        ledger['seeded_at'] = summary['run_at']
    ledger['unmatched'] = summary['unmatched']
    ledger['ambiguous'] = summary['ambiguous']
    if not args.dry_run:
        json.dump(ledger, open(LEDGER, 'w'), indent=1)
    json.dump(summary, open(LAST_RUN, 'w'), indent=1)

    print('mode=%s matched=%d unmatched=%d ambiguous=%d new=%d downloaded=%d errors=%d' % (
        summary['mode'], summary['matched'], len(summary['unmatched']),
        len(summary['ambiguous']), len(summary['new_filings']),
        len(summary['downloaded']), len(summary['errors'])))
    for nf in summary['new_filings']:
        print('NEW: %s %s filed %s (period %s) %s' % (
            nf['tickers'], nf['form'], nf['filing_date'], nf['report_date'], nf['company']))
    print('summary written to', os.path.relpath(LAST_RUN, REPO))
    return 0 if not summary['errors'] else 1


if __name__ == '__main__':
    sys.exit(main())
