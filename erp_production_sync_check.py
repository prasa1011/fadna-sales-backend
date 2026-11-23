"""FADNA ERP production sync preflight (READ ONLY).

Compares the current mapped ERP preview to production ERP records for exactly
its covered month(s), preserving repeated invoice/product lines. No writes.
Requires backend/.env with SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.
Run from backend: .\.venv\Scripts\python.exe -u erp_production_sync_check.py
"""
import json
import os
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
PREVIEW = ROOT / 'local_data' / 'api_preview'
MAPPED = PREVIEW / 'api_mapped.xlsx'
REPORT = PREVIEW / 'api_preview_report.json'
RESULT = PREVIEW / 'erp_production_sync_check_report.json'
SOURCES = ('ERP_API_1', 'ERP_API_2')
FIELDS = ('source_system','transaction_date','document_no','product_code','product',
          'category','customer','rep','region','route','invoice_category',
          'channel','sales_unit','nett_qty','nett_amount')
EXCEL_FIELDS = {
    'source_system':'SourceSystem','transaction_date':'Date',
    'document_no':'DocumentNo','product_code':'Code','product':'Product',
    'category':'Category','customer':'Customer','rep':'Rep','region':'Region',
    'route':'Route','invoice_category':'InvoiceCategory','channel':'Channel',
    'sales_unit':'SalesUnit','nett_qty':'NettQty','nett_amount':'NettAmount'
}


def amount(value, digits):
    try:
        return str(Decimal(str(value if value is not None else 0)).quantize(
            Decimal('1').scaleb(-digits)))
    except (InvalidOperation, ValueError) as exc:
        raise RuntimeError('Invalid numeric value in snapshot') from exc


def normalized(field, val):
    if field == 'nett_amount':
        return amount(val, 4)
    if field == 'nett_qty':
        return amount(val, 4)
    if field == 'transaction_date':
        if isinstance(val, (datetime, date)):
            return val.date().isoformat() if isinstance(val, datetime) else val.isoformat()
        return str(val or '').strip()[:10]
    return str(val if val is not None else '').strip()


def fingerprint(item):
    return tuple(normalized(field, item.get(field)) for field in FIELDS)


def load_preview():
    report = json.loads(REPORT.read_text(encoding='utf-8'))
    if report.get('status') != 'PASS' or report.get('supabase_modified') is not False:
        raise RuntimeError('Preview validation report is not PASS/read-only')
    months = report.get('periods')
    if not isinstance(months, list) or len(months) != 2:
        raise RuntimeError('Expected exactly two month periods in preview report')
    try:
        month_ids = {tuple(map(int, m.split('-'))) for m in months}
    except Exception as exc:
        raise RuntimeError('Invalid preview period format') from exc
    expected = {s: int(report['sources'][s]['counts'].get('mapped', 0)) for s in SOURCES}
    wb = load_workbook(MAPPED, read_only=True, data_only=True)
    try:
        iterator = wb.active.iter_rows(values_only=True)
        header = list(next(iterator))
        if len(set(header)) != len(header) or not set(EXCEL_FIELDS.values()).issubset(header):
            raise RuntimeError('Mapped workbook headers missing or duplicated')
        snapshots = {s: Counter() for s in SOURCES}
        counts = Counter()
        for vals in iterator:
            if all(v is None for v in vals):
                continue
            record = dict(zip(header, vals))
            item = {db: record.get(xl) for db, xl in EXCEL_FIELDS.items()}
            source = normalized('source_system', item['source_system'])
            if source not in SOURCES:
                raise RuntimeError('Unexpected API source in mapped workbook')
            d = date.fromisoformat(normalized('transaction_date', item['transaction_date']))
            if (d.year, d.month) not in month_ids:
                raise RuntimeError('Workbook contains rows outside validated periods')
            if not normalized('channel', item['channel']) or normalized('channel', item['channel']) == 'REVIEW':
                raise RuntimeError('Unmapped record in preview')
            snapshots[source][fingerprint(item)] += 1
            counts[source] += 1
        if any(counts[s] != expected[s] for s in SOURCES):
            raise RuntimeError('Workbook row counts differ from validated JSON report')
        return snapshots, sorted(month_ids), counts
    finally:
        wb.close()


def production_rows(client, url, key, start, end):
    headers = {'apikey': key, 'Authorization': 'Bearer ' + key,
               'Accept': 'application/json'}
    offset = 0
    page_size = 1000
    while True:
        response = client.get(url + '/rest/v1/sales_transactions', headers=headers,
            params={'select': ','.join(FIELDS), 'source_system': 'in.(ERP_API_1,ERP_API_2)',
                    'transaction_date': 'gte.' + start,
                    'and': f'(transaction_date.lte.{end})',
                    'order': 'id.asc', 'limit': page_size, 'offset': offset})
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise RuntimeError('Unexpected Supabase API response')
        yield from rows
        if len(rows) < page_size:
            break
        offset += page_size


def main():
    print('FADNA ERP PRODUCTION SYNC CHECK — READ ONLY')
    if not MAPPED.exists() or not REPORT.exists():
        raise RuntimeError('Run api_preview_pipeline.py successfully first')
    url = os.getenv('SUPABASE_URL', '').rstrip('/')
    key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '')
    if not url or not key:
        raise RuntimeError('Missing Supabase configuration in .env')
    incoming, months, expected = load_preview()
    beginning = f'{months[0][0]}-{months[0][1]:02d}-01'
    last_y, last_m = months[-1]
    if last_m == 12:
        next_month = date(last_y+1, 1, 1)
    else:
        next_month = date(last_y, last_m+1, 1)
    from datetime import timedelta
    end = (next_month - timedelta(days=1)).isoformat()
    existing = {s: Counter() for s in SOURCES}
    with httpx.Client(timeout=120) as client:
        for item in production_rows(client, url, key, beginning, end):
            source = item['source_system']
            if source not in SOURCES:
                raise RuntimeError('Unexpected production source')
            existing[source][fingerprint(item)] += 1
    summaries = {}
    missing_total = 0
    new_total = 0
    for s in SOURCES:
        added = incoming[s] - existing[s]
        missing = existing[s] - incoming[s]
        added_count = sum(added.values())
        missing_count = sum(missing.values())
        new_total += added_count
        missing_total += missing_count
        summaries[s] = {
            'production_rows': sum(existing[s].values()),
            'preview_rows': sum(incoming[s].values()),
            'new_or_changed_row_versions': added_count,
            'missing_or_changed_row_versions': missing_count,
            'unchanged_rows': sum((incoming[s] & existing[s]).values()),
        }
        print(s, summaries[s])
    output = {
        'status': 'DIFFERENCES_FOUND' if new_total or missing_total else 'NO_DIFFERENCES',
        'period_start': beginning, 'period_end': end,
        'sources': summaries, 'production_modified': False,
        'safe_to_promote': False,
        'reason': 'Read-only comparison only; snapshot completeness and delete safeguards are not yet verified',
    }
    RESULT.write_text(json.dumps(output, indent=2), encoding='utf-8')
    print('STATUS:', output['status'])
    print('New/changed row versions:', new_total)
    print('Missing/changed row versions:', missing_total)
    print('PRODUCTION MODIFIED: NO')
    print('AUTOMATIC DELETION ENABLED: NO')
    print('Report:', RESULT)


if __name__ == '__main__':
    main()
