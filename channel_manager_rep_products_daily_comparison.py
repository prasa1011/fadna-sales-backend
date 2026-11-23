"""Read-only, channel-scoped rep product detail with like-for-like Colombo MTD.

Register separately in main.py; does not alter admin endpoints.
"""
from collections import defaultdict
from datetime import datetime, timedelta, date
from calendar import monthrange
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from channel_manager_api import _get_user_id, _assigned_channels
from product_performance import mapping_configuration, match_product_name, norm

router = APIRouter(prefix='/sales', tags=['Channel Manager'])


def _decimal(value):
    return Decimal(str(value if value is not None else 0))


def _growth(current, previous, comparable=True):
    if not comparable:
        return None, 'UNVERIFIED_MAPPING'
    if previous > 0:
        return float((current - previous) / previous * 100), 'PERCENT'
    if previous == 0 and current == 0:
        return 0.0, 'NO_SALES'
    if previous == 0 and current > 0:
        return None, 'NEW'
    return None, 'NONPOSITIVE_BASELINE'


@router.get('/manager-rep-products')
def manager_rep_products(
    channel: str = Query(..., min_length=1),
    unit_code: str = Query(..., min_length=1),
    user_id: str = Depends(_get_user_id),
):
    """Target quantities from Sheets; current/previous MTD from ERP.

    The last day of a shorter previous month is capped to that month's length.
    Uses the same product mapping for both periods and limits queries to the
    authenticated manager's assigned channel and requested sales unit.
    """
    from main import admin_db
    from test_google_sheets import connect_to_google_sheets, read_monthly_targets
    from target_calculator import calculate_targets

    ch, unit = norm(channel), norm(unit_code)
    assigned = _assigned_channels(user_id)
    if ch == 'ALL' or ch not in assigned:
        raise HTTPException(403, 'Channel is not assigned to this manager')
    if not unit:
        raise HTTPException(422, 'unit_code is required')

    try:
        sheet_units = calculate_targets(read_monthly_targets(connect_to_google_sheets()))['units']
    except Exception as exc:
        raise HTTPException(503, 'Google Sheets targets unavailable') from exc
    if not isinstance(sheet_units, list):
        raise HTTPException(503, 'Invalid target units data')

    matching = [r for r in sheet_units
                if norm(r.get('channel')) == ch and norm(r.get('unit_code')) == unit]
    if len(matching) > 1:
        raise HTTPException(503, 'Duplicate unit target records')
    if not matching:
        raise HTTPException(404, 'Rep has no approved target in this channel')
    target_products = matching[0].get('products')
    if not isinstance(target_products, dict):
        raise HTTPException(503, 'Product targets unavailable')
    targets = {norm(k): _decimal(v) for k, v in target_products.items()}
    rules, excluded = mapping_configuration(set(targets))

    today = datetime.now(ZoneInfo('Asia/Colombo')).date()
    current_start = today.replace(day=1)
    previous_last = current_start - timedelta(days=1)
    previous_start = previous_last.replace(day=1)
    previous_end = previous_start.replace(
        day=min(today.day, monthrange(previous_start.year, previous_start.month)[1]))
    previous_day = previous_start.replace(day=today.day) if today.day <= monthrange(previous_start.year, previous_start.month)[1] else None
    end_exclusive = today + timedelta(days=1)

    buckets = defaultdict(lambda: {
        'previous_qty': Decimal(0), 'current_qty': Decimal(0),
        'previous_sales': Decimal(0), 'current_sales': Decimal(0),
        'previous_day_qty': Decimal(0), 'current_day_qty': Decimal(0),
        'previous_day_sales': Decimal(0), 'current_day_sales': Decimal(0),
    })
    unmapped = {'previous': 0, 'current': 0}
    unmapped_days = {'previous': 0, 'current': 0}
    excluded_count = 0
    offset, size = 0, 1000
    while True:
        try:
            rows = (admin_db.table('sales_transactions')
                    .select('id,transaction_date,product,nett_qty,nett_amount')
                    .eq('channel', ch)
                    .eq('sales_unit', unit)
                    .gte('transaction_date', previous_start.isoformat())
                    .lt('transaction_date', end_exclusive.isoformat())
                    .order('id').range(offset, offset + size - 1)
                    .execute().data or [])
        except Exception as exc:
            raise HTTPException(503, 'Sales database unavailable') from exc
        for r in rows:
            try:
                dt = date.fromisoformat(str(r['transaction_date'])[:10])
            except (ValueError, TypeError) as exc:
                raise HTTPException(503, 'Invalid ERP transaction date') from exc
            if not ((previous_start <= dt <= previous_end)
                    or (current_start <= dt <= today)):
                continue
            period = 'previous' if dt < current_start else 'current'
            category, status = match_product_name(r.get('product'), rules, excluded)
            if status == 'excluded':
                excluded_count += 1
                continue
            if category is None:
                unmapped[period] += 1
                if (period == 'previous' and dt == previous_day) or (period == 'current' and dt == today):
                    unmapped_days[period] += 1
                continue
            buckets[category][f'{period}_qty'] += _decimal(r.get('nett_qty'))
            buckets[category][f'{period}_sales'] += _decimal(r.get('nett_amount'))
            if (period == 'previous' and dt == previous_day) or (period == 'current' and dt == today):
                buckets[category][f'{period}_day_qty'] += _decimal(r.get('nett_qty'))
                buckets[category][f'{period}_day_sales'] += _decimal(r.get('nett_amount'))
        offset += len(rows)
        if len(rows) < size:
            break
        if offset >= 200000:
            raise HTTPException(503, 'Sales volume exceeds safe pagination limit')

    output = []
    comparable = unmapped['previous'] == 0 and unmapped['current'] == 0
    for category in sorted(set(targets) | set(buckets)):
        values = buckets[category]
        previous, current = values['previous_qty'], values['current_qty']
        previous_sales, current_sales = values['previous_sales'], values['current_sales']
        target = targets.get(category)
        growth_pct, growth_status = _growth(current, previous, comparable)
        revenue_growth_pct, revenue_growth_status = _growth(
            current_sales, previous_sales, comparable)
        day_comparable = previous_day is not None and all(v == 0 for v in unmapped_days.values())
        day_growth_pct, day_growth_status = _growth(values['current_day_qty'], values['previous_day_qty'], day_comparable)
        day_revenue_growth_pct, day_revenue_growth_status = _growth(values['current_day_sales'], values['previous_day_sales'], day_comparable)
        output.append({
            'product': category,
            'target_qty': float(target) if target is not None else None,
            'sold_qty': float(current),
            'actual_qty': float(current),  # dashboard-compatible alias
            'achievement_pct': float(current / target * 100)
                if target is not None and target > 0 and unmapped['current'] == 0 else None,
            'previous_mtd_qty': float(previous) if unmapped['previous'] == 0 else None,
            'current_mtd_qty': float(current) if unmapped['current'] == 0 else None,
            'previous_mtd_lkr': float(previous_sales) if unmapped['previous'] == 0 else None,
            'current_mtd_lkr': float(current_sales) if unmapped['current'] == 0 else None,
            'net_sales_lkr': float(current_sales),
            'growth_pct': growth_pct,
            'growth_status': growth_status,
            'revenue_growth_pct': revenue_growth_pct,
            'revenue_growth_status': revenue_growth_status,
            'previous_day_qty': float(values['previous_day_qty']) if day_comparable else None,
            'current_day_qty': float(values['current_day_qty']) if day_comparable else None,
            'previous_day_lkr': float(values['previous_day_sales']) if day_comparable else None,
            'current_day_lkr': float(values['current_day_sales']) if day_comparable else None,
            'day_growth_pct': day_growth_pct,
            'day_growth_status': day_growth_status,
            'day_revenue_growth_pct': day_revenue_growth_pct,
            'day_revenue_growth_status': day_revenue_growth_status,
        })

    return {
        'status': 'success', 'channel': ch, 'unit_code': unit,
        'current_start': current_start.isoformat(), 'current_end': today.isoformat(),
        'previous_start': previous_start.isoformat(), 'previous_end': previous_end.isoformat(),
        'previous_day': previous_day.isoformat() if previous_day else None,
        'current_day': today.isoformat(),
        'products': output,
        'unmapped_previous': unmapped['previous'],
        'unmapped_current': unmapped['current'],
        'excluded_transactions': excluded_count,
        'unmapped_previous_day': unmapped_days['previous'],
        'unmapped_current_day': unmapped_days['current'],
        'note': ('Targets are monthly Google Sheets quantities. Sales come from the latest '
                 'imported ERP snapshot. MTD dates are matched by Colombo calendar day; '
                 'unmapped product transactions make comparison unverified.'),
    }
