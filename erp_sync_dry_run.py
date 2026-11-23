"""Read-only FADNA ERP snapshot comparison: local preview vs verified staging batch.
Run api_preview_pipeline.py first to refresh the local snapshot.
Does not write to Supabase.
"""
import json
import os
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
PREVIEW = ROOT / 'local_data' / 'api_preview'
EXCEL = PREVIEW / 'api_mapped.xlsx'
REPORT = PREVIEW / 'api_preview_report.json'
BASELINE_BATCH = '874ed5b4-e242-40b1-bb5c-95b4db98d947'
SOURCES = ('ERP_API_1', 'ERP_API_2')
FIELDS = (
    'source_system', 'transaction_date', 'document_no', 'product_code',
    'product', 'category', 'customer', 'rep', 'region', 'route',
    'invoice_category', 'channel', 'sales_unit', 'nett_qty', 'nett_amount',
)
EXCEL_FIELDS = {
    'source_system': 'SourceSystem', 'transaction_date': 'Date',
    'document_no': 'DocumentNo', 'product_code': 'Code',
    'product': 'Product', 'category': 'Category', 'customer': 'Customer',
    'rep': 'Rep', 'region': 'Region', 'route': 'Route',
    'invoice_category': 'InvoiceCategory', 'channel': 'Channel',
    'sales_unit': 'SalesUnit', 'nett_qty': 'NettQty',
    'nett_amount': 'NettAmount',
}


def canonical(field, value):
    if field == 'transaction_date':
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        return str(value or '').strip()[:10]
    if field in ('nett_amount', 'nett_qty'):
        try:
            # Excel stores numbers as floats; use a transparent tolerance for comparison.
            places = Decimal('0.01') if field == 'nett_amount' else Decimal('0.00001')
            return str(Decimal(str(value or 0)).quantize(places, rounding=ROUND_HALF_UP))
        except (InvalidOperation, ValueError):
            raise RuntimeError(f'Invalid numeric value in {field}')
    return str(value or '').strip()


def key_from_record(record):
    return tuple(canonical(field, record.get(field)) for field in FIELDS)


def load_local():
    if not EXCEL.is_file() or not REPORT.is_file():
        raise RuntimeError('Run api_preview_pipeline.py first (missing preview files).')
    report = json.loads(REPORT.read_text(encoding='utf-8'))
    if report.get('status') != 'PASS':
        raise RuntimeError('Local preview report is not PASS. Dry run stopped.')
    wb = load_workbook(EXCEL, read_only=True, data_only=True)
    try:
        rows = wb.active.iter_rows(values_only=True)
        headers = next(rows)
        missing = set(EXCEL_FIELDS.values()) - set(headers)
        if missing:
            raise RuntimeError('Missing Excel columns: ' + ', '.join(sorted(missing)))
        idx = {h: i for i, h in enumerate(headers)}
        result = Counter()
        counts = Counter()
        for cells in rows:
            rec = {field: cells[idx[excel_name]] for field, excel_name in EXCEL_FIELDS.items()}
            if rec['source_system'] not in SOURCES:
                raise RuntimeError('Unexpected source in local file')
            result[key_from_record(rec)] += 1
            counts[rec['source_system']] += 1
        for source in SOURCES:
            expected = int(report['sources'][source]['counts'].get('mapped', 0))
            if counts[source] != expected:
                raise RuntimeError(f'Local preview count mismatch for {source}')
        return result, counts, report
    finally:
        wb.close()


def load_staging():
    url = os.getenv('SUPABASE_URL', '').rstrip('/')
    key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '')
    if not url or not key:
        raise RuntimeError('Missing SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY in backend/.env')
    headers = {'apikey': key, 'Authorization': f'Bearer {key}'}
    result = Counter()
    counts = Counter()
    offset = 0
    page_size = 1000
    with httpx.Client(timeout=60) as client:
        while True:
            response = client.get(
                f'{url}/rest/v1/erp_sales_staging',
                headers=headers,
                params={
                    'select': ','.join(FIELDS) + ',id',
                    'import_batch_id': f'eq.{BASELINE_BATCH}',
                    'order': 'id.asc',
                    'limit': str(page_size),
                    'offset': str(offset),
                },
            )
            response.raise_for_status()
            page = response.json()
            for rec in page:
                if rec.get('source_system') not in SOURCES:
                    raise RuntimeError('Unexpected source in staging')
                result[key_from_record(rec)] += 1
                counts[rec['source_system']] += 1
            if len(page) < page_size:
                break
            offset += len(page)
    if sum(counts.values()) != 13601:
        raise RuntimeError('Baseline staging batch count is not 13601; verify before comparing.')
    return result, counts


def main():
    print('FADNA ERP DRY RUN - READ ONLY')
    print('Comparing refreshed local preview with verified staging batch')
    current, current_counts, report = load_local()
    baseline, baseline_counts = load_staging()
    added = current - baseline
    removed = baseline - current
    same = current & baseline
    by_source = {}
    for source in SOURCES:
        # source_system is first field in FIELDS
        by_source[source] = {
            'baseline_rows': baseline_counts[source],
            'current_rows': current_counts[source],
            'unchanged_rows': sum(n for k, n in same.items() if k[0] == source),
            'new_or_modified_row_versions': sum(n for k, n in added.items() if k[0] == source),
            'missing_or_modified_row_versions': sum(n for k, n in removed.items() if k[0] == source),
        }
    result = {
        'status': 'NO_DIFFERENCES' if not added and not removed else 'DIFFERENCES_FOUND',
        'baseline_batch': BASELINE_BATCH,
        'periods': report.get('periods'),
        'sources': by_source,
        'notes': [
            'Differences are row-version changes, not definitive add/edit/delete classifications.',
            'Full snapshot completeness has not been verified by the ERP vendor.',
            'No Supabase data was modified.',
        ],
    }
    output = PREVIEW / 'erp_sync_dry_run_report.json'
    output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print('STATUS:', result['status'])
    for source, values in by_source.items():
        print(source, values)
    print('Report:', output)
    print('SUPABASE MODIFIED: NO')
    print('IMPORTANT: Do not use this test alone to approve production deletion/replacement.')


if __name__ == '__main__':
    main()
