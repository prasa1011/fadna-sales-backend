"""Authenticated sales-rep dashboard. Never accepts a rep id from the client.
Requires sales_rep_assignments(user_id, channel, unit_code, is_active).
"""
from collections import defaultdict
from datetime import datetime, date, timedelta
from calendar import monthrange
from decimal import Decimal
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from product_performance import norm, mapping_configuration, match_product_name

router = APIRouter(prefix='/sales', tags=['Sales Representative'])
security = HTTPBearer(auto_error=False)


def n(value):
    return Decimal(str(0 if value is None else value))


def growth(current, previous, valid=True):
    if not valid: return None, 'UNVERIFIED_MAPPING'
    if previous > 0: return float((current-previous)*100/previous), 'PERCENT'
    if previous == 0 and current > 0: return None, 'NEW'
    if previous == 0 and current == 0: return 0.0, 'NO_SALES'
    return None, 'NONPOSITIVE_BASELINE'


def authenticated_rep(credentials: HTTPAuthorizationCredentials = Depends(security)):
    from main import admin_db, auth_client, get_staff_profile
    if not credentials or credentials.scheme.lower() != 'bearer':
        raise HTTPException(401, 'Authentication required')
    try:
        user = auth_client.auth.get_user(credentials.credentials).user
        if not user: raise ValueError('No user')
    except Exception as exc:
        raise HTTPException(401, 'Invalid or expired token') from exc
    try:
        profile = get_staff_profile(str(user.id))
    except Exception as exc:
        raise HTTPException(503, 'Staff profile unavailable') from exc
    if not profile or not profile.get('is_active'):
        raise HTTPException(403, 'Inactive staff profile')
    if norm(profile.get('role')) not in {'SALES_REP', 'SALES_REPRESENTATIVE'}:
        raise HTTPException(403, 'Sales representative role required')
    try:
        links = (admin_db.table('sales_rep_assignments')
                 .select('channel,unit_code').eq('user_id', str(user.id))
                 .eq('is_active', True).execute().data or [])
    except Exception as exc:
        raise HTTPException(503, 'Rep assignment lookup unavailable') from exc
    pairs = {(norm(link.get('channel')), norm(link.get('unit_code'))) for link in links}
    if not pairs or any(not ch or not unit for ch, unit in pairs):
        raise HTTPException(403, 'At least one valid approved rep assignment required')
    return {'assignments': sorted(pairs),
            'channel': ', '.join(sorted({c for c, _ in pairs})),
            'unit_code': ', '.join(unit for _, unit in sorted(pairs)),
            'full_name': profile.get('full_name') or profile.get('name') or 'Sales Representative'}



def transactions(ch, unit, start, end):
    from main import admin_db
    offset, page_size = 0, 1000
    while True:
        try:
            rows = (admin_db.table('sales_transactions')
                    .select('id,transaction_date,product,nett_qty,nett_amount')
                    .eq('channel', ch).eq('sales_unit', unit)
                    .gte('transaction_date', start.isoformat())
                    .lt('transaction_date', end.isoformat())
                    .order('id').range(offset, offset+page_size-1).execute().data or [])
        except Exception as exc:
            raise HTTPException(503, 'Sales database unavailable') from exc
        for row in rows: yield row
        offset += len(rows)
        if len(rows) < page_size: break
        if offset >= 200000: raise HTTPException(503, 'Sales pagination limit exceeded')


@router.get('/rep-dashboard')
def rep_dashboard(rep=Depends(authenticated_rep)):
    from test_google_sheets import connect_to_google_sheets, read_monthly_targets
    from target_calculator import calculate_targets
    permitted_pairs = set(rep['assignments'])
    try:
        target_rows = calculate_targets(read_monthly_targets(connect_to_google_sheets()))['units']
    except Exception as exc:
        raise HTTPException(503, 'Google Sheets targets unavailable') from exc
    matches = [r for r in target_rows
               if (('SALON' if norm(r.get('unit_code')).startswith('SL-')
                    else norm(r.get('channel'))), norm(r.get('unit_code'))) in permitted_pairs]
    if len(matches) != len(permitted_pairs):
        raise HTTPException(503, 'Missing or ambiguous assigned rep Target Sheet units')
    if any(not isinstance(r.get('products'), dict) for r in matches):
        raise HTTPException(503, 'Product target configuration invalid')
    targets = defaultdict(Decimal)
    for row in matches:
        for key, value in row['products'].items():
            targets[norm(key)] += n(value)
    rules, excluded = mapping_configuration(set(targets))
    today = datetime.now(ZoneInfo('Asia/Colombo')).date()
    start = today.replace(day=1)
    previous_end_of_month = start-timedelta(days=1)
    prev_start = previous_end_of_month.replace(day=1)
    prev_day = prev_start.replace(day=today.day) if today.day <= monthrange(prev_start.year, prev_start.month)[1] else None
    prev_end = prev_start.replace(day=min(today.day, monthrange(prev_start.year, prev_start.month)[1]))
    history_start = (start.replace(day=1))
    for _ in range(5):
        history_start = (history_start-timedelta(days=1)).replace(day=1)
    vals = defaultdict(lambda: defaultdict(Decimal))
    months = defaultdict(lambda: {'qty': Decimal(0), 'sales': Decimal(0)})
    unmapped = defaultdict(int)
    for channel, unit in sorted(permitted_pairs):
      for tx in transactions(channel, unit, history_start, today+timedelta(days=1)):
          try: dt = date.fromisoformat(str(tx['transaction_date'])[:10])
          except Exception as exc: raise HTTPException(503, 'Invalid ERP transaction date') from exc
          qty, amount = n(tx.get('nett_qty')), n(tx.get('nett_amount'))
          mk = dt.strftime('%Y-%m')
          months[mk]['qty'] += qty
          months[mk]['sales'] += amount
          if not (prev_start <= dt <= prev_end or start <= dt <= today):
              continue
          period = 'prev' if dt < start else 'curr'
          product, status = match_product_name(tx.get('product'), rules, excluded)
          if status == 'excluded': continue
          if product is None:
              unmapped[period] += 1
              if dt == (prev_day if period == 'prev' else today): unmapped[period+'_day'] += 1
              continue
          vals[product][period+'_qty'] += qty
          vals[product][period+'_sales'] += amount
          if dt == (prev_day if period == 'prev' else today):
              vals[product][period+'_day_qty'] += qty
    products = []
    valid_mtd = not unmapped['prev'] and not unmapped['curr']
    valid_day = valid_mtd and prev_day is not None and not unmapped['prev_day'] and not unmapped['curr_day']
    for name in sorted(set(targets)|set(vals)):
        v = vals[name]; target = targets.get(name)
        old, current = v['prev_qty'], v['curr_qty']
        gp, gs = growth(current, old, valid_mtd)
        dp, ds = growth(v['curr_day_qty'], v['prev_day_qty'], valid_day)
        products.append({
            'product': name,
            'target_qty': float(target) if target is not None else None,
            'sold_qty': float(current),
            'net_sales_lkr': float(v['curr_sales']),
            'achievement_pct': float(current*100/target) if target and target > 0 and not unmapped['curr'] else None,
            'previous_mtd_qty': float(old) if valid_mtd else None,
            'current_mtd_qty': float(current) if valid_mtd else None,
            'previous_day_qty': float(v['prev_day_qty']) if valid_day else None,
            'current_day_qty': float(v['curr_day_qty']) if valid_day else None,
            'growth_pct': gp, 'growth_status': gs,
            'day_growth_pct': dp, 'day_growth_status': ds,
        })
    qty = sum((v['curr_qty'] for v in vals.values()), Decimal(0))
    money = months[today.strftime('%Y-%m')]['sales']
    prev_mtd = sum((v['prev_qty'] for v in vals.values()), Decimal(0))
    g, gs = growth(qty, prev_mtd, valid_mtd)
    target_total = sum(targets.values(), Decimal(0))
    history = []
    cursor = history_start
    while cursor <= start:
        key = cursor.strftime('%Y-%m')
        history.append({'month': key, 'net_sales_lkr': float(months[key]['sales']), 'sold_qty': float(months[key]['qty'])})
        cursor = (cursor.replace(day=28)+timedelta(days=4)).replace(day=1)
    return {
        'status': 'success', 'api_version': 'sales-rep-multi-assign-v2',
        'rep': rep, 'current_start': start.isoformat(), 'current_end': today.isoformat(),
        'previous_start': prev_start.isoformat(), 'previous_end': prev_end.isoformat(),
        'previous_day': prev_day.isoformat() if prev_day else None, 'current_day': today.isoformat(),
        'summary': {'target_qty': float(target_total), 'sold_qty': float(qty), 'net_sales_lkr': float(money),
                    'achievement_pct': float(qty*100/target_total) if target_total > 0 and not unmapped['curr'] else None,
                    'growth_pct': g, 'growth_status': gs},
        'products': products, 'history': history,
        'data_quality': {'unmapped_previous': unmapped['prev'], 'unmapped_current': unmapped['curr']},
        'note': 'Current targets from Google Sheets; sales from imported ERP data. No other rep data is returned.',
    }
