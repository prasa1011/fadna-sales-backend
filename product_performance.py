"""FADNA product/category performance. Read-only, management-only, fail-closed mapping."""
import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from test_google_sheets import connect_to_google_sheets, read_monthly_targets
from target_calculator import calculate_targets

router = APIRouter(prefix='/sales', tags=['Product Performance'])
security = HTTPBearer(auto_error=False)
MAPPING_PATH = Path(__file__).resolve().parent / 'product_category_mapping.json'
CHANNELS = {'ALL', 'GT', 'MT', 'SALON', 'ONLINE', 'INSTITUTE', 'OTHER'}
D = lambda value: Decimal(str(value or 0))
# Kept for imports from older modules; API validation now uses live product master.
# Do not add new product names to this static compatibility constant.
VALID_TARGET_CATEGORIES = {
    'TEA', 'ORTHO', 'SATINY', 'SATINY_ACQUA', 'MC-MALE', 'MC-FEMALE',
    'VERNOLAC', 'ZET-CAP', 'ZET-CRE', 'SATINY SHAMPOO', 'GLOMIX'
}


def active_master_products():
    """Load the current active product catalogue on each request (not at import time)."""
    from main import admin_db
    try:
        rows = (admin_db.table('fadna_master_products')
                .select('product_key,display_name,is_active')
                .execute().data or [])
    except Exception:
        raise HTTPException(503, 'Product master temporarily unavailable') from None
    return {norm(p['product_key']): p for p in rows
            if p.get('is_active') and norm(p.get('product_key'))}


def master_category_aliases(products):
    """Return aliases only when they identify exactly one active master product."""
    index = defaultdict(set)
    for key, row in products.items():
        index[key].add(key)
        display_name = norm(row.get('display_name'))
        if display_name:
            index[display_name].add(key)
    return {alias: next(iter(keys)) for alias, keys in index.items()
            if len(keys) == 1}


def canonical_targets(raw_targets, products):
    """Resolve sheet column headings to product keys without guessing."""
    aliases = master_category_aliases(products)
    resolved = defaultdict(Decimal)
    unknown = []
    for raw_name, qty in raw_targets.items():
        key = aliases.get(norm(raw_name))
        if key is None:
            unknown.append(raw_name)
        else:
            resolved[key] += qty
    return resolved, sorted(unknown)



def norm(text):
    return ' '.join(str(text or '').upper().split())


def require_management(credentials: HTTPAuthorizationCredentials = Depends(security)):
    # Import lazily: main.py imports this router.
    from main import auth_client, get_staff_profile
    if credentials is None or credentials.scheme.lower() != 'bearer' or not credentials.credentials.strip():
        raise HTTPException(401, 'Authentication required')
    try:
        user = auth_client.auth.get_user(credentials.credentials.strip()).user
        if user is None:
            raise ValueError('Missing user')
    except Exception:
        raise HTTPException(401, 'Invalid or expired session')
    try:
        staff = get_staff_profile(str(user.id))
    except Exception:
        raise HTTPException(503, 'Profile service unavailable')
    if not staff or not staff.get('is_active'):
        raise HTTPException(403, 'Staff account not authorized')
    if staff.get('role') not in {'SUPER_ADMIN', 'ADMIN', 'GM'}:
        raise HTTPException(403, 'Company product analytics restricted to management')
    return staff


def month_range(which):
    today = date.today()
    first = today.replace(day=1)
    if which == 'previous':
        first = first.replace(year=first.year - 1, month=12) if first.month == 1 else first.replace(month=first.month - 1)
    following = first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1)
    return first, following


def target_rows(chosen_channel):
    try:
        result = calculate_targets(read_monthly_targets(connect_to_google_sheets()))
        units = result['units']
    except Exception:
        raise HTTPException(503, 'Target data temporarily unavailable')
    if not isinstance(units, list):
        raise HTTPException(503, 'Unexpected target unit structure')
    targets = defaultdict(Decimal)
    for unit in units:
        if not isinstance(unit, dict):
            raise HTTPException(503, 'Unexpected target unit row')
        if chosen_channel != 'ALL' and norm(unit.get('channel')) != chosen_channel:
            continue
        if chosen_channel == 'ALL' and norm(unit.get('channel')) == 'OTHER':
            continue
        products = unit.get('products')
        if not isinstance(products, dict):
            raise HTTPException(503, 'Target unit product breakdown missing')
        for category, value in products.items():
            if not norm(category):
                raise HTTPException(503, 'Blank target category')
            try:
                targets[norm(category)] += D(value)
            except Exception:
                raise HTTPException(503, 'Invalid target quantity')
    return targets


def normalized_words(text):
    """Exact word matching, ignoring punctuation/case (not random substrings)."""
    return set(re.findall(r'[A-Z0-9]+', norm(text)))


def mapping_configuration(target_categories):
    """Validate name rules strictly. Never infer missing category or accept ambiguities."""
    try:
        config = json.loads(MAPPING_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise HTTPException(503, 'Approved product mapping is missing or invalid')
    rules = config.get('rules')
    exclusions = config.get('excluded_product_names')
    if not isinstance(rules, list) or not rules or not isinstance(exclusions, list):
        raise HTTPException(503, 'Expected nonempty name rules and excluded_product_names')
    active_categories = set(active_master_products())
    validated = []
    for entry in rules:
        if not isinstance(entry, dict):
            raise HTTPException(503, 'Invalid name mapping rule')
        category = norm(entry.get('target_category'))
        phrases = entry.get('keywords')
        if not isinstance(phrases, list) or not phrases:
            raise HTTPException(503, 'Invalid mapping category or keyword list')
        # Deactivated/removed categories cannot receive new ERP sales.
        if category not in active_categories:
            continue
        sets = [normalized_words(phrase) for phrase in phrases if isinstance(phrase, str)]
        if len(sets) != len(phrases) or any(not part for part in sets):
            raise HTTPException(503, 'Invalid mapping keyword')
        validated.append((category, sets))
    excluded = set()
    for name in exclusions:
        if not isinstance(name, str) or not norm(name):
            raise HTTPException(503, 'Invalid excluded product name')
        excluded.add(' '.join(re.findall(r'[A-Z0-9]+', norm(name))))
    # Unknown columns are handled by the endpoint as explicit unmapped
    # target categories. Never turn them into guessed sales categories.
    return validated, excluded


def match_product_name(name, rules, excluded):
    words = normalized_words(name)
    canonical = ' '.join(re.findall(r'[A-Z0-9]+', norm(name)))
    if not words:
        return None, 'unmapped'
    if canonical in excluded:
        return None, 'excluded'
    matches = {category for category, parts in rules
               if all(part.issubset(words) for part in parts)}
    if len(matches) == 1:
        return next(iter(matches)), 'matched'
    return None, 'ambiguous' if matches else 'unmapped'


def read_sales(first, following, channel):
    from main import admin_db
    offset, limit = 0, 1000
    while True:
        query = (admin_db.table('sales_transactions')
                 .select('product_code,product,channel,nett_qty,nett_amount')
                 .gte('transaction_date', first.isoformat())
                 .lt('transaction_date', following.isoformat()))
        if channel != 'ALL':
            query = query.eq('channel', channel)
        try:
            rows = query.order('id').range(offset, offset + limit - 1).execute().data or []
        except Exception:
            raise HTTPException(503, 'Sales database temporarily unavailable')
        for row in rows:
            yield row
        offset += len(rows)
        if len(rows) < limit:
            break
        if offset >= 200000:
            raise HTTPException(503, 'Sales volume exceeds safe request limit; use aggregated SQL endpoint')


@router.get('/product-performance')
def product_performance(
    month: str = Query('current', pattern='^(current|previous)$'),
    channel: str = Query('GT'),
    staff: dict = Depends(require_management),
):
    channel = channel.upper().strip()
    if channel not in CHANNELS:
        raise HTTPException(422, 'Invalid channel')
    first, following = month_range(month)
    # Current Google targets MUST NOT be compared to historical months.
    raw_targets = target_rows(channel) if month == 'current' and channel != 'OTHER' else {}
    master_products = active_master_products()
    targets, unknown_targets = canonical_targets(raw_targets, master_products)
    rules, excluded_names = mapping_configuration(set(targets))
    categories = defaultdict(lambda: {'qty': Decimal(0), 'amount': Decimal(0), 'count': 0})
    skus = {}
    unmatched = {}
    excluded_products = {}
    for row in read_sales(first, following, channel):
        code = norm(row.get('product_code'))
        name = str(row.get('product') or '').strip()
        qty, amount = D(row.get('nett_qty')), D(row.get('nett_amount'))
        category, matching_status = match_product_name(name, rules, excluded_names)
        # Codes are not reliable unique keys in the supplied ERP product master.
        key = (code, norm(name))
        if matching_status == 'excluded':
            item = excluded_products.setdefault(key, {'product_code': code, 'product': name, 'actual_qty': Decimal(0), 'net_sales_lkr': Decimal(0), 'transactions': 0})
            item['actual_qty'] += qty
            item['net_sales_lkr'] += amount
            item['transactions'] += 1
            continue
        if not category:
            item = unmatched.setdefault(key, {'product_code': code, 'product': name, 'actual_qty': Decimal(0), 'net_sales_lkr': Decimal(0), 'transactions': 0})
            item['actual_qty'] += qty
            item['net_sales_lkr'] += amount
            item['transactions'] += 1
            continue
        bucket = categories[category]
        bucket['qty'] += qty
        bucket['amount'] += amount
        bucket['count'] += 1
        sku_key = (category, code, norm(name))
        sku = skus.setdefault(sku_key, {'product_code': code, 'product': name, 'actual_qty': Decimal(0), 'net_sales_lkr': Decimal(0), 'transactions': 0})
        sku['actual_qty'] += qty
        sku['net_sales_lkr'] += amount
        sku['transactions'] += 1

    # If there are unmatched SKUs, mapped category actuals are partial.
    mapping_complete = not unmatched and not unknown_targets and bool(rules) and bool(targets)
    payload = []
    for category in sorted(set(master_products) | set(targets) | set(categories)):
        row = categories[category]
        target = targets.get(category) if month == 'current' else None
        actual = row['qty']
        rate = actual / target * 100 if mapping_complete and target is not None and target > 0 else None
        payload.append({
            'category': category,
            'product_key': category,
            'display_name': master_products.get(category, {}).get('display_name') or category,
            'target_qty': float(target) if target is not None else None,
            'actual_qty': float(actual),
            'net_sales_lkr': float(row['amount']),
            'transactions': row['count'],
            'achievement_pct': float(rate) if rate is not None else None,
            'variance_qty': float(actual - target) if mapping_complete and target is not None else None,
            'status': ('verified' if mapping_complete else 'mapping_incomplete') if target is not None else 'no_target',
            'skus': [
                {**{k: (float(v) if isinstance(v, Decimal) else v) for k, v in sku.items()},
                 'sku_target_qty': None, 'sku_achievement_pct': None}
                for (cat, _, _), sku in sorted(skus.items()) if cat == category
            ],
        })
    for unknown in unknown_targets:
        payload.append({
            'category': unknown, 'product_key': None, 'display_name': unknown,
            'target_qty': float(raw_targets[unknown]), 'actual_qty': None,
            'net_sales_lkr': None, 'transactions': None,
            'achievement_pct': None, 'variance_qty': None,
            'status': 'unrecognized_target_category', 'skus': [],
        })
    return {
        'month': first.strftime('%Y-%m'), 'channel': channel,
        'mapping_complete': mapping_complete,
        'notice': (
            'All non-excluded ERP product names mapped; excluded items are deliberately omitted from category totals. Individual SKU targets are unavailable.'
            if mapping_complete else
            'Mapping incomplete, unrecognized target columns, or monthly targets unavailable. Achievement suppressed. Excluded products are separately reported; individual SKU targets are unavailable.'
        ),
        'categories': payload,
        'unknown_target_categories': unknown_targets,
        'excluded_products': [
            {k: (float(v) if isinstance(v, Decimal) else v) for k, v in item.items()}
            for _, item in sorted(excluded_products.items())
        ],
        'unmatched_skus': [
            {k: (float(v) if isinstance(v, Decimal) else v) for k, v in item.items()}
            for _, item in sorted(unmatched.items())
        ],
    }
