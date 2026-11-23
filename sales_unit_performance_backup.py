"""Read-only sales-unit actuals. Register this router in main.py."""
from collections import defaultdict
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from product_performance import (require_management, month_range,
    mapping_configuration, match_product_name, norm, CHANNELS)

router = APIRouter(prefix="/sales", tags=["Sales Unit Performance"])


def money(v):
    return Decimal(str(v if v is not None else 0))


@router.get("/unit-performance")
def unit_performance(
    month: str = Query('current', pattern='^(current|previous)$'),
    channel: str = Query('ALL'),
    staff: dict = Depends(require_management),
):
    from main import admin_db
    from test_google_sheets import connect_to_google_sheets, read_monthly_targets
    from target_calculator import calculate_targets

    channel = norm(channel)
    if channel not in CHANNELS:
        raise HTTPException(status_code=422, detail='Invalid channel')
    first, following = month_range(month)
    try:
        sheet_units = calculate_targets(
            read_monthly_targets(connect_to_google_sheets())
        )['units'] if month == 'current' else []
    except Exception:
        raise HTTPException(status_code=503, detail='Sales unit targets unavailable')
    if not isinstance(sheet_units, list):
        raise HTTPException(status_code=503, detail='Unexpected target unit data')
    approved = {}
    for unit in sheet_units:
        unit_code = norm(unit.get('unit_code'))
        unit_channel = norm(unit.get('channel'))
        if not unit_code or not unit_channel:
            raise HTTPException(status_code=503, detail='Invalid target unit')
        if (unit_channel, unit_code) in approved:
            raise HTTPException(status_code=503, detail='Duplicate Google target unit')
        approved[(unit_channel, unit_code)] = unit
    rules, exclusions = mapping_configuration(set())
    metrics = defaultdict(lambda: {
        'actual_qty': Decimal(0), 'net_sales_lkr': Decimal(0),
        'transactions': 0, 'products': defaultdict(lambda: {
            'actual_qty': Decimal(0), 'net_sales_lkr': Decimal(0)}),
        'unmapped_count': 0, 'excluded_count': 0})
    offset, batch_size = 0, 1000
    while True:
        try:
            query = (admin_db.table('sales_transactions')
                .select('sales_unit,channel,product,nett_qty,nett_amount')
                .gte('transaction_date', first.isoformat())
                .lt('transaction_date', following.isoformat()))
            if channel != 'ALL':
                query = query.eq('channel', channel)
            rows = query.order('id').range(offset, offset + batch_size - 1).execute().data or []
        except Exception as error:
            # Includes missing sales_unit column: do not silently show zero sales.
            raise HTTPException(status_code=503, detail='Unit sales data unavailable: verify sales_transactions.sales_unit column') from error
        for row in rows:
            code, group = norm(row.get('sales_unit')), norm(row.get('channel'))
            if not code:
                raise HTTPException(status_code=503, detail='Some ERP sales lack a mapped sales_unit; reconcile importer data')
            item = metrics[(group, code)]
            qty, amt = money(row.get('nett_qty')), money(row.get('nett_amount'))
            item['actual_qty'] += qty
            item['net_sales_lkr'] += amt
            item['transactions'] += 1
            category, status = match_product_name(row.get('product'), rules, exclusions)
            if status == 'excluded':
                item['excluded_count'] += 1
            elif category:
                item['products'][category]['actual_qty'] += qty
                item['products'][category]['net_sales_lkr'] += amt
            else:
                item['unmapped_count'] += 1
        offset += len(rows)
        if len(rows) < batch_size:
            break
        if offset >= 200000:
            raise HTTPException(status_code=503, detail='Unit sales request exceeds safe limit')

    output = []
    for key in sorted(set(metrics) | set(approved)):
        ch, code = key
        if channel != 'ALL' and ch != channel:
            continue
        m = metrics[key]
        t = approved.get(key)
        target = money(t.get('target_qty')) if t is not None else None
        # Total unit actual is reliable even if some individual product names aren't mapped.
        # Category achievement is suppressed if any nonexcluded product remains unmapped.
        actual = m['actual_qty']
        categories = {}
        target_products = (t.get('products') or {}) if t is not None else {}
        normalized_targets = {norm(k): money(v) for k,v in target_products.items()}
        for cat in sorted(set(normalized_targets) | set(m['products'])):
            c = m['products'][cat]
            target_cat = normalized_targets.get(cat)
            cat_ok = (m['unmapped_count'] == 0 and target_cat is not None
                      and target_cat > 0 and month == 'current')
            categories[cat] = {
                'target_qty': float(target_cat) if target_cat is not None else None,
                'actual_qty': float(c['actual_qty']),
                'net_sales_lkr': float(c['net_sales_lkr']),
                'achievement_pct': float(c['actual_qty']/target_cat*100) if cat_ok else None,
            }
        output.append({
            'channel': ch, 'unit_code': code,
            'target_qty': float(target) if target is not None else None,
            'actual_qty': float(actual), 'net_sales_lkr': float(m['net_sales_lkr']),
            'transactions': m['transactions'],
            'achievement_pct': float(actual / target * 100) if target is not None and target > 0 else None,
            'mapping_complete': m['unmapped_count'] == 0,
            'unmapped_transactions': m['unmapped_count'],
            'excluded_transactions': m['excluded_count'],
            'products': categories,
        })
    return {'status':'success', 'month': first.strftime('%Y-%m'),
            'channel':channel, 'units':output,
            'note':'Total unit actuals include all transactions and returns. Product category totals exclude unmapped/excluded products.'}
