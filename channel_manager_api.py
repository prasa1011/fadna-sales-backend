"""Read-only channel-manager dashboard with product-wise like-for-like MTD.

Integration: from channel_manager_api import router as channel_manager_router
             app.include_router(channel_manager_router)
Requires existing main.py: auth_client, admin_db, get_staff_profile.
Requires existing product_performance.py: mapping_configuration, match_product_name, norm.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from calendar import monthrange
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from product_performance import mapping_configuration, match_product_name, norm

router = APIRouter(prefix='/sales', tags=['Channel Manager'])
security = HTTPBearer(auto_error=False)
_ALLOWED = {'GT', 'MT', 'SALON', 'ONLINE', 'INSTITUTE', 'OTHER'}


def _num(v):
    return Decimal(str(v if v is not None else 0))


def _get_user_id(credentials: HTTPAuthorizationCredentials = Depends(security)):
    from main import auth_client, get_staff_profile
    if not credentials or credentials.scheme.lower() != 'bearer' or not credentials.credentials:
        raise HTTPException(401, 'Authentication required')
    try:
        user = auth_client.auth.get_user(credentials.credentials).user
        if user is None:
            raise ValueError('Missing user')
    except Exception as e:
        raise HTTPException(401, 'Invalid or expired login') from e
    try:
        profile = get_staff_profile(str(user.id))
    except Exception as e:
        raise HTTPException(503, 'Profile service unavailable') from e
    if not profile or not profile.get('is_active'):
        raise HTTPException(403, 'Inactive or unauthorized user')
    if norm(profile.get('role')) != 'CHANNEL_MANAGER':
        raise HTTPException(403, 'Channel Manager role required')
    return str(user.id)


def _assigned_channels(user_id):
    from main import admin_db
    try:
        rows = (admin_db.table('channel_manager_assignments')
                .select('channel').eq('user_id', user_id).eq('is_active', True)
                .execute().data or [])
    except Exception as e:
        raise HTTPException(503, 'Channel assignments unavailable') from e
    channels = {norm(row.get('channel')) for row in rows}
    if not channels or not channels.issubset(_ALLOWED):
        raise HTTPException(403, 'No valid channels assigned')
    return sorted(channels)


def _read_transactions(start, end_exclusive, channels):
    from main import admin_db
    # Supabase/PostgREST commonly caps page size; page explicitly, no silent truncation.
    offset, page_size = 0, 1000
    while True:
        try:
            rows = (admin_db.table('sales_transactions')
                    .select('id,transaction_date,channel,sales_unit,product,nett_qty,nett_amount')
                    .gte('transaction_date', start.isoformat())
                    .lt('transaction_date', end_exclusive.isoformat())
                    .in_('channel', channels)
                    .order('id').range(offset, offset + page_size - 1)
                    .execute().data or [])
        except Exception as e:
            raise HTTPException(503, 'ERP sales database unavailable') from e
        for row in rows:
            yield row
        offset += len(rows)
        if len(rows) < page_size:
            break
        if offset >= 200000:
            raise HTTPException(503, 'Sales response exceeds safe paging limit')


def _targets(channels):
    from test_google_sheets import connect_to_google_sheets, read_monthly_targets
    from target_calculator import calculate_targets
    try:
        rows = calculate_targets(read_monthly_targets(connect_to_google_sheets()))['units']
        if not isinstance(rows, list):
            raise ValueError('Targets are not a list')
    except Exception as e:
        raise HTTPException(503, 'Google Sheets targets unavailable') from e
    total = Decimal(0)
    per_unit = defaultdict(Decimal)
    per_product = defaultdict(Decimal)
    for row in rows:
        channel = norm(row.get('channel'))
        if channel not in channels:
            continue
        unit = norm(row.get('unit_code'))
        total += _num(row.get('target_qty'))
        per_unit[(channel, unit)] += _num(row.get('target_qty'))
        for product, qty in (row.get('products') or {}).items():
            per_product[norm(product)] += _num(qty)
    return total, per_unit, per_product


def _growth_status(current, previous):
    """Avoid misleading percentage when prior-month baseline is nonpositive."""
    if previous > 0:
        return 'COMPARABLE', float((current - previous) / previous * 100)
    if previous == 0 and current > 0:
        return 'NEW', None
    if previous == 0 and current == 0:
        return 'NO_SALES', 0.0
    return 'N/A', None


@router.get('/manager-dashboard')
def manager_dashboard(
    channel: str = Query('ALL'),
    user_id: str = Depends(_get_user_id),
):
    assigned = _assigned_channels(user_id)
    choice = norm(channel)
    if choice != 'ALL' and choice not in assigned:
        raise HTTPException(403, 'Channel is not assigned to this manager')
    selected = assigned if choice == 'ALL' else [choice]

    today = datetime.now(ZoneInfo('Asia/Colombo')).date()
    current_start = today.replace(day=1)
    previous_last = current_start - timedelta(days=1)
    previous_start = previous_last.replace(day=1)
    previous_end = previous_start.replace(
        day=min(today.day, monthrange(previous_start.year, previous_start.month)[1]))
    # Exact calendar-day comparison; unlike MTD, these are single-day totals.
    previous_day = previous_start.replace(day=today.day) if today.day <= monthrange(previous_start.year, previous_start.month)[1] else None
    end = today + timedelta(days=1)  # exclusive

    target_total, rep_targets, product_targets = _targets(selected)
    rules, excluded = mapping_configuration(set(product_targets))
    current_amt = previous_amt = current_qty = previous_qty = Decimal(0)
    rep_values = defaultdict(lambda: {'qty': Decimal(0), 'sales': Decimal(0)})
    # Keep both months separately, ensuring exactly the same product mapping rules.
    products = defaultdict(lambda: {
        'previous_qty': Decimal(0), 'current_qty': Decimal(0),
        'previous_sales': Decimal(0), 'current_sales': Decimal(0),
        'previous_day_qty': Decimal(0), 'current_day_qty': Decimal(0),
        'previous_day_sales': Decimal(0), 'current_day_sales': Decimal(0),
    })
    unmapped_current = 0
    unmapped_previous = 0
    unmapped_previous_day = 0
    unmapped_current_day = 0

    for row in _read_transactions(previous_start, end, selected):
        dt = datetime.fromisoformat(str(row['transaction_date'])[:10]).date()
        is_previous = previous_start <= dt <= previous_end
        is_current = current_start <= dt <= today
        if not (is_previous or is_current):
            continue

        qty = _num(row.get('nett_qty'))
        amount = _num(row.get('nett_amount'))
        if is_previous:
            previous_amt += amount
            previous_qty += qty
        else:
            current_amt += amount
            current_qty += qty
            rep = (norm(row.get('channel')), norm(row.get('sales_unit')))
            rep_values[rep]['qty'] += qty
            rep_values[rep]['sales'] += amount

        # Map historical and current products with identical mapping configuration.
        category, status = match_product_name(row.get('product'), rules, excluded)
        if category:
            p = products[category]
            if is_previous:
                p['previous_qty'] += qty
                p['previous_sales'] += amount
                if dt == previous_day:
                    p['previous_day_qty'] += qty
                    p['previous_day_sales'] += amount
            else:
                p['current_qty'] += qty
                p['current_sales'] += amount
                if dt == today:
                    p['current_day_qty'] += qty
                    p['current_day_sales'] += amount
        elif status != 'excluded':
            if is_previous:
                unmapped_previous += 1
                if dt == previous_day:
                    unmapped_previous_day += 1
            else:
                unmapped_current += 1
                if dt == today:
                    unmapped_current_day += 1

    def growth(new, old):
        return float((new - old) / old * 100) if old > 0 else None

    rep_output = []
    for key in sorted(set(rep_targets) | set(rep_values)):
        target = rep_targets.get(key)
        actual = rep_values[key]
        rep_output.append({
            'channel': key[0], 'unit_code': key[1],
            'target_qty': float(target) if target is not None else None,
            'actual_qty': float(actual['qty']), 'net_sales_lkr': float(actual['sales']),
            'achievement_pct': float(actual['qty'] / target * 100)
                if target and target > 0 else None,
        })

    product_output = []
    for key in sorted(set(product_targets) | set(products)):
        target = product_targets.get(key)
        actual = products[key]
        status, change = _growth_status(actual['current_qty'], actual['previous_qty'])
        revenue_status, revenue_change = _growth_status(
            actual['current_sales'], actual['previous_sales'])
        day_status, day_change = _growth_status(actual['current_day_qty'], actual['previous_day_qty'])
        day_revenue_status, day_revenue_change = _growth_status(actual['current_day_sales'], actual['previous_day_sales'])
        day_comparable = previous_day is not None and unmapped_previous_day == 0 and unmapped_current_day == 0
        product_output.append({
            'product': key,
            'target_qty': float(target) if target is not None else None,
            'actual_qty': float(actual['current_qty']),
            'net_sales_lkr': float(actual['current_sales']),
            'achievement_pct': float(actual['current_qty'] / target * 100)
                if unmapped_current == 0 and target and target > 0 else None,
            'previous_mtd_qty': float(actual['previous_qty']) if unmapped_previous == 0 else None,
            'current_mtd_qty': float(actual['current_qty']) if unmapped_current == 0 else None,
            'previous_mtd_lkr': float(actual['previous_sales']) if unmapped_previous == 0 else None,
            'current_mtd_lkr': float(actual['current_sales']) if unmapped_current == 0 else None,
            'growth_pct': change if unmapped_current == 0 and unmapped_previous == 0 else None,
            'growth_status': status if unmapped_current == 0 and unmapped_previous == 0 else 'UNVERIFIED_MAPPING',
            'revenue_growth_pct': revenue_change,
            'revenue_growth_status': revenue_status,
            'previous_day_qty': float(actual['previous_day_qty']) if day_comparable else None,
            'current_day_qty': float(actual['current_day_qty']) if day_comparable else None,
            'previous_day_lkr': float(actual['previous_day_sales']) if day_comparable else None,
            'current_day_lkr': float(actual['current_day_sales']) if day_comparable else None,
            'day_growth_pct': day_change if day_comparable else None,
            'day_growth_status': day_status if day_comparable else 'UNVERIFIED',
            'day_revenue_growth_pct': day_revenue_change if day_comparable else None,
            'day_revenue_growth_status': day_revenue_status if day_comparable else 'UNVERIFIED',
        })

    return {
        'status': 'success',
        'api_version': 'channel-manager-daily-mtd-v2',
        'assigned_channels': assigned,
        'selected_channels': selected,
        'current_start': current_start.isoformat(),
        'current_end': today.isoformat(),
        'previous_start': previous_start.isoformat(),
        'previous_end': previous_end.isoformat(),
        'previous_day': previous_day.isoformat() if previous_day else None,
        'current_day': today.isoformat(),
        'summary': {
            'net_sales_lkr': float(current_amt),
            'net_sales_qty': float(current_qty),
            'target_qty': float(target_total),
            'achievement_pct': float(current_qty / target_total * 100)
                if target_total > 0 else None,
            'previous_mtd_lkr': float(previous_amt),
            'previous_mtd_qty': float(previous_qty),
            'growth_pct': growth(current_amt, previous_amt),
        },
        'units': rep_output,
        'products': product_output,
        'unmapped_product_transactions': unmapped_current,
        'unmapped_previous_product_transactions': unmapped_previous,
        'unmapped_previous_day_transactions': unmapped_previous_day,
        'unmapped_current_day_transactions': unmapped_current_day,
        'note': ('ERP actuals use latest imported snapshot. Targets are current Google Sheets '
                 'quantities. Product MTD figures compare the same calendar dates; '
                 'product mapping is applied to both months.'),
    }
