"""FADNA rolling three-month ERP sync.

Current month plus previous two calendar months. Dry-run by default;
--apply invokes the production promotion RPC and must only be used after
verifying the preview pipeline, staging logic, and SQL RPC support the same
three-month window. No credentials are printed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT / 'local_data' / 'api_preview'
load_dotenv(ROOT / '.env')
SOURCES = ('ERP_API_1', 'ERP_API_2')
BATCH_RE = re.compile(r'Batch ID:\s*([0-9a-f-]{36})', re.I)
SL_TZ = timezone(timedelta(hours=5, minutes=30))


def window():
    """Return (inclusive start, exclusive end, YYYY-MM periods) for 3 months."""
    today = datetime.now(SL_TZ).date()
    current = date(today.year, today.month, 1)

    prev_last = current - timedelta(days=1)
    previous_start = date(prev_last.year, prev_last.month, 1)

    two_months_last = previous_start - timedelta(days=1)
    start = date(two_months_last.year, two_months_last.month, 1)

    end = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    periods = [
        start.strftime('%Y-%m'),
        previous_start.strftime('%Y-%m'),
        current.strftime('%Y-%m'),
    ]
    return start, end, periods


def run_script(name, input_text=None):
    p = subprocess.run([sys.executable, '-u', str(ROOT / name)], cwd=ROOT,
                       input=input_text, text=True, capture_output=True)
    if p.returncode:
        raise RuntimeError(f'{name} failed with exit code {p.returncode}; inspect local logs')
    return p.stdout


def load_preview(start, end, periods):
    r = json.loads((PREVIEW / 'api_preview_report.json').read_text(encoding='utf-8'))
    if r.get('status') != 'PASS' or r.get('supabase_modified') is not False:
        raise RuntimeError('Preview report is not validated PASS/read-only')
    if r.get('periods') != periods:
        raise RuntimeError(f'Preview periods {r.get("periods")} differ from expected {periods}')
    counts = {s: int(r['sources'][s]['counts']['mapped']) for s in SOURCES}
    if any(x <= 0 for x in counts.values()):
        raise RuntimeError('One ERP source has no mapped rows; stopping to protect data')
    wb = load_workbook(PREVIEW / 'api_mapped.xlsx', read_only=True, data_only=True)
    try:
        it = wb.active.iter_rows(values_only=True)
        header = list(next(it))
        pos = {x: header.index(x) for x in ('Date', 'SourceSystem')}
        found = {s: 0 for s in SOURCES}
        month_counts = {p: 0 for p in periods}
        for row in it:
            if all(x is None for x in row):
                continue
            s = str(row[pos['SourceSystem']] or '').strip()
            if s not in found:
                raise RuntimeError('Unknown source in mapped Excel')
            value = row[pos['Date']]
            d = value.date() if isinstance(value, datetime) else value
            d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
            if not start <= d < end:
                raise RuntimeError(f'Out-of-window mapped record: {d}')
            found[s] += 1
            month_counts[d.strftime('%Y-%m')] += 1
        if found != counts:
            raise RuntimeError(f'Preview Excel counts {found} do not match report {counts}')
        # Earliest retained month must be represented in the preview.
        # A newly started current month can legitimately contain zero invoices.
        if month_counts[periods[0]] == 0:
            raise RuntimeError('Earliest retained month missing from preview')
    finally:
        wb.close()
    return counts, month_counts


def api_client():
    url = os.getenv('SUPABASE_URL', '').rstrip('/')
    key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '')
    if not (url.startswith('https://') and key):
        raise RuntimeError('SUPABASE_URL/SUPABASE_SERVICE_ROLE_KEY missing in backend/.env')
    return url, {'apikey': key, 'Authorization': 'Bearer ' + key,
                 'Content-Type': 'application/json'}


def production_counts(client, url, headers, start, end):
    result = {}
    for source in SOURCES:
        response = client.get(url + '/rest/v1/sales_transactions',
                              headers={**headers, 'Prefer': 'count=exact'},
                              params={'select': 'id', 'source_system': 'eq.' + source,
                                      'transaction_date': f'gte.{start.isoformat()}',
                                      'and': f'(transaction_date.lt.{end.isoformat()})',
                                      'limit': '0'})
        response.raise_for_status()
        content_range = response.headers.get('content-range', '')
        if '/' not in content_range or content_range.endswith('*'):
            raise RuntimeError('Production count unavailable')
        result[source] = int(content_range.rsplit('/', 1)[1])
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true', help='Apply guarded atomic replacement')
    args = parser.parse_args()
    start, end, periods = window()
    print('FADNA ERP ROLLING 3-MONTH SYNC:', 'APPLY' if args.apply else 'DRY RUN')
    print('Window:', start, 'to', end, '(end exclusive)')
    print('Periods:', periods)
    print('Refreshing ERP preview...')
    run_script('api_preview_pipeline.py')
    counts, month_counts = load_preview(start, end, periods)
    url, headers = api_client()
    with httpx.Client(timeout=120) as client:
        before = production_counts(client, url, headers, start, end)
        print('Current production counts:', before)
        print('Validated preview counts:', counts)
        print('Preview month counts:', month_counts)
        print('Row-count deltas:', {s: counts[s] - before[s] for s in SOURCES})
        if not args.apply:
            print('STATUS: DRY_RUN_COMPLETED; PRODUCTION MODIFIED: NO')
            return
        # The staging script performs its own count, quantity and financial-total checks.
        print('Staging validated preview...')
        output = run_script('stage_erp_sales.py', input_text='STAGE\n')
        if 'STATUS: STAGING_VERIFIED' not in output:
            raise RuntimeError('Staging verification missing')
        match = BATCH_RE.search(output)
        if not match:
            raise RuntimeError('Staging batch ID missing')
        batch = match.group(1)
        response = client.post(url + '/rest/v1/rpc/promote_erp_rolling_snapshot',
                               headers=headers, json={
            'p_batch': batch,
            'p_start': start.isoformat(), 'p_end': end.isoformat(),
            'p_expected_api1': counts[SOURCES[0]],
            'p_expected_api2': counts[SOURCES[1]],
            'p_expected_previous': sum(before.values())})
        if response.status_code >= 400:
            raise RuntimeError(
                f'Atomic promotion BLOCKED (HTTP {response.status_code}); '
                f'Supabase error: {response.text[:2000]}'
            )
        result = response.json()
        status = result.get('status')
        if status not in ('PROMOTED', 'NO_CHANGES'):
            raise RuntimeError('Unexpected RPC status')
        print('STATUS:', status)
        print('Rows:', result.get('rows'))
        print('Backup ID:', result.get('backup_id'))
        print('Batch ID:', batch)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('STATUS: BLOCKED', str(exc))
        sys.exit(1)
