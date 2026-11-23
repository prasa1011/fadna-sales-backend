"""FADNA Phase 2 Admin Product Mapping API.

Reads ERP product identities; saves only mapping rules via atomic audited RPC.
Does NOT mutate sales_transactions or staging, or claim historical reprocessing.
Register router explicitly in main.py after reviewing permissions.
"""
from collections import defaultdict
import logging
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from product_mapping_engine import Rule, resolve_product, normalize

router = APIRouter(prefix='/sales/admin/product-mappings', tags=['Admin Product Mapping'])
_bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)


def _staff(credentials: HTTPAuthorizationCredentials = Depends(_bearer)) -> dict:
    from main import auth_client, get_staff_profile

    if credentials is None or credentials.scheme.lower() != 'bearer':
        raise HTTPException(status_code=401, detail='Authentication required')

    try:
        response = auth_client.auth.get_user(credentials.credentials)
        user = response.user
        if user is None:
            raise ValueError('Missing authenticated user')
    except Exception as exc:
        # Never log credentials or reveal internal authentication details to the caller.
        logger.error('Admin token validation failed (%s)', type(exc).__name__)
        raise HTTPException(status_code=401, detail='Invalid session') from None

    try:
        staff = get_staff_profile(str(user.id))
    except Exception:
        logger.exception('Admin staff profile lookup failed')
        raise HTTPException(status_code=503, detail='Staff profile service unavailable') from None

    if not staff or not staff.get('is_active') or staff.get('role') not in {'ADMIN', 'SUPER_ADMIN'}:
        raise HTTPException(status_code=403, detail='Admin role required')

    return {'id': str(user.id), 'role': staff['role']}


def _db():
    from main import admin_db
    return admin_db


def _paged_rows(table: str, fields: str, filters=None, max_rows: int = 50000) -> list[dict]:
    all_rows = []
    offset = 0
    while True:
        q = _db().table(table).select(fields)
        if filters:
            q = filters(q)
        try:
            rows = q.order('id').range(offset, offset + 999).execute().data or []
        except Exception:
            raise HTTPException(503, 'Database temporarily unavailable')
        all_rows.extend(rows)
        offset += len(rows)
        if len(rows) < 1000:
            break
        if offset >= max_rows:
            raise HTTPException(413, 'Too many rows for live preview; use an indexed SQL aggregation')
    return all_rows


def _rules_and_products() -> tuple[list[Rule], dict[str, dict], dict[str, dict]]:
    try:
        products = _db().table('fadna_master_products').select('*').execute().data or []
        raw_rules = _db().table('fadna_product_mapping_rules').select('*').execute().data or []
    except Exception:
        raise HTTPException(503, 'Mapping configuration unavailable')
    products_by_id = {p['id']: p for p in products}
    products_by_key = {p['product_key']: p for p in products}
    rules = []
    for row in raw_rules:
        master = products_by_id.get(row['master_product_id'])
        if master is None:
            raise HTTPException(503, 'Mapping references unknown product')
        data = {**row, 'product_key': master['product_key']}
        try:
            rule = Rule.from_dict(data)
        except (TypeError, ValueError):
            raise HTTPException(503, 'Invalid mapping rule in database')
        if master.get('is_active'):
            rules.append(rule)
    return rules, products_by_id, products_by_key


class RulePayload(BaseModel):
    master_product_key: str = Field(min_length=1, max_length=100)
    rule_type: Literal['CODE', 'TAGS', 'OVERRIDE']
    source_system: str = Field(default='*', min_length=1, max_length=80)
    erp_product_code: str | None = Field(default=None, max_length=250)
    erp_product_name: str | None = Field(default=None, max_length=500)
    tag_groups: list[list[str]] = Field(default_factory=list)
    excluded_tags: list[str] = Field(default_factory=list)
    priority: int = Field(default=100, ge=0, le=100000)
    reason: str = Field(min_length=5, max_length=1000)

    @model_validator(mode='after')
    def validate_rule(self):
        if self.rule_type == 'CODE' and not normalize(self.erp_product_code):
            raise ValueError('CODE mapping requires ERP code')
        if self.rule_type == 'OVERRIDE' and not normalize(self.erp_product_name):
            raise ValueError('OVERRIDE requires exact ERP product name')
        if self.rule_type == 'TAGS' and not self.tag_groups:
            raise ValueError('TAGS mapping requires tag groups')
        if len(self.tag_groups) > 15 or any(len(group) > 15 or not group for group in self.tag_groups):
            raise ValueError('Too many or empty tag groups')
        for phrase in [x for group in self.tag_groups for x in group] + self.excluded_tags:
            if not isinstance(phrase, str) or not normalize(phrase) or len(phrase) > 100:
                raise ValueError('Tag phrases must be nonempty strings of 100 chars or less')
        if len(self.excluded_tags) > 25:
            raise ValueError('Too many excluded tags')
        return self


class TestIdentity(BaseModel):
    source_system: str = Field(default='ERP_API_1', min_length=1)
    product_code: str | None = None
    product_name: str | None = None


class EditAction(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


@router.get('/products')
def products(staff=Depends(_staff)):
    _, _, by_key = _rules_and_products()
    return {'products': sorted(by_key.values(), key=lambda p: p['product_key'])}


@router.get('/rules')
def rules(staff=Depends(_staff)):
    _, by_id, _ = _rules_and_products()
    raw = _db().table('fadna_product_mapping_rules').select('*').order('created_at', desc=True).execute().data or []
    return {'rules': [{**r, 'master_product_key': by_id[r['master_product_id']]['product_key']} for r in raw]}


@router.post('/preview')
def preview(identity: TestIdentity, staff=Depends(_staff)):
    approved, _, _ = _rules_and_products()
    resolution = resolve_product(identity.source_system, identity.product_code, identity.product_name, approved)
    return resolution.__dict__


@router.get('/unmapped')
def unmapped(limit: int = Query(default=100, ge=1, le=500), staff=Depends(_staff)):
    approved, _, _ = _rules_and_products()
    rows = _paged_rows('sales_transactions',
        'id,source_system,product_code,product,nett_qty,nett_amount', max_rows=50000)
    aggregated: dict[tuple, dict[str, Any]] = {}
    for row in rows:
        result = resolve_product(row['source_system'], row.get('product_code'), row.get('product'), approved)
        if result.status == 'MAPPED':
            continue
        k = (row['source_system'], normalize(row.get('product_code')), normalize(row.get('product')), result.status)
        if k not in aggregated:
            aggregated[k] = {'source_system': row['source_system'], 'product_code': row.get('product_code'),
                             'product_name': row.get('product'), 'status': result.status,
                             'reason': result.reason, 'transaction_count': 0, 'net_qty': Decimal(0),
                             'net_sales_lkr': Decimal(0)}
        item = aggregated[k]
        item['transaction_count'] += 1
        item['net_qty'] += Decimal(str(row.get('nett_qty') or 0))
        item['net_sales_lkr'] += Decimal(str(row.get('nett_amount') or 0))
    results = sorted(aggregated.values(), key=lambda r: -r['transaction_count'])
    for r in results:
        r['net_qty'] = float(r['net_qty'])
        r['net_sales_lkr'] = float(r['net_sales_lkr'])
    return {'unmapped_product_identities': len(results), 'items': results[:limit],
            'truncated': len(results) > limit,
            'note': 'Read-only live classification of existing sales; does not depend on source_record_key.'}


def _save(action: str, payload: RulePayload | None, actor: dict, rule_id: UUID | None = None, reason: str | None = None):
    _, _, by_key = _rules_and_products()
    product = by_key.get(payload.master_product_key) if payload else None
    if payload and (not product or not product.get('is_active')):
        raise HTTPException(422, 'Unknown or inactive master product')
    if payload:
        # Validate in the SAME shared engine used by reporting integrations.
        try:
            Rule.from_dict({'id': str(rule_id or 'draft'), 'product_key': payload.master_product_key,
                            'rule_type': payload.rule_type, 'source_system': payload.source_system,
                            'erp_product_code': payload.erp_product_code,
                            'erp_product_name': payload.erp_product_name,
                            'tag_groups': payload.tag_groups, 'excluded_tags': payload.excluded_tags,
                            'priority': payload.priority})
        except (ValueError, TypeError):
            raise HTTPException(422, 'Invalid mapping rule')
    args = {'p_action': action, 'p_rule_id': str(rule_id) if rule_id else None,
            'p_master_product_id': product['id'] if product else None,
            'p_rule_type': payload.rule_type if payload else None,
            'p_source_system': payload.source_system if payload else None,
            'p_erp_product_code': payload.erp_product_code if payload else None,
            'p_erp_product_name': payload.erp_product_name if payload else None,
            'p_tag_groups': payload.tag_groups if payload else [],
            'p_excluded_tags': payload.excluded_tags if payload else [],
            'p_priority': payload.priority if payload else 100,
            'p_reason': reason or (payload.reason if payload else ''),
            'p_actor': actor['id']}
    try:
        return _db().rpc(
            'fadna_admin_save_mapping_rule', args
        ).execute().data
    except Exception as exc:
        # Local diagnostics only: do not return database details to API clients.
        import sys
        import traceback
        print('========== FADNA MAPPING SAVE ERROR ==========', file=sys.stderr, flush=True)
        print('ACTION:', action, file=sys.stderr, flush=True)
        print('ERROR TYPE:', type(exc).__name__, file=sys.stderr, flush=True)
        print('ERROR MESSAGE:', str(exc), file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        print('==============================================', file=sys.stderr, flush=True)
        raise HTTPException(
            status_code=409,
            detail='Mapping rule could not be saved. Check backend logs.'
        ) from None


@router.post('/rules')
def create_rule(payload: RulePayload, staff=Depends(_staff)):
    return _save('CREATE', payload, staff)


@router.put('/rules/{rule_id}')
def edit_rule(rule_id: UUID, payload: RulePayload, staff=Depends(_staff)):
    return _save('EDIT', payload, staff, rule_id=rule_id)


@router.post('/rules/{rule_id}/deactivate')
def deactivate_rule(rule_id: UUID, action: EditAction, staff=Depends(_staff)):
    return _save('DEACTIVATE', None, staff, rule_id=rule_id, reason=action.reason)


@router.post('/rules/{rule_id}/activate')
def activate_rule(rule_id: UUID, action: EditAction, staff=Depends(_staff)):
    return _save('ACTIVATE', None, staff, rule_id=rule_id, reason=action.reason)


@router.get('/history')
def history(limit: int = Query(default=100, ge=1, le=500), staff=Depends(_staff)):
    try:
        rows = _db().table('fadna_product_mapping_audit').select('*').order('id', desc=True).limit(limit).execute().data or []
        return {'events': rows}
    except Exception:
        raise HTTPException(503, 'Mapping history unavailable')
