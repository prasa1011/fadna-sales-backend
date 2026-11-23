"""Admin-only master product management. Register independently in main.py.

All changes are made with an atomic audited PostgreSQL RPC. No ERP data mutation.
"""
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from admin_product_mapping_api import _staff, _db

router = APIRouter(prefix='/sales/admin/product-mappings', tags=['Admin Master Products'])


class NewProduct(BaseModel):
    product_key: str = Field(min_length=2, max_length=80)
    display_name: str = Field(min_length=2, max_length=200)
    reason: str = Field(min_length=5, max_length=1000)

    @field_validator('product_key')
    @classmethod
    def check_key(cls, value: str) -> str:
        value = value.strip().upper()
        if any(c not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in value):
            raise ValueError('Use uppercase A-Z, digits, underscore or hyphen for product key')
        return value

    @field_validator('display_name', 'reason')
    @classmethod
    def trim(cls, value: str) -> str:
        return value.strip()


class ProductChange(BaseModel):
    action: Literal['EDIT', 'ACTIVATE', 'DEACTIVATE']
    display_name: str | None = Field(default=None, min_length=2, max_length=200)
    reason: str = Field(min_length=5, max_length=1000)


@router.post('/master-products')
def create_master_product(payload: NewProduct, staff=Depends(_staff)):
    try:
        result = _db().rpc('fadna_admin_manage_master_product', {
            'p_action': 'CREATE',
            'p_product_key': payload.product_key,
            'p_display_name': payload.display_name,
            'p_reason': payload.reason,
            'p_actor': staff['id'],
        }).execute().data
    except Exception as exc:
        raise HTTPException(409, f'Master product could not be saved: {str(exc)}')
    return result


@router.patch('/master-products/{product_key}')
def change_master_product(product_key: str, payload: ProductChange, staff=Depends(_staff)):
    try:
        result = _db().rpc('fadna_admin_manage_master_product', {
            'p_action': payload.action,
            'p_product_key': product_key.strip().upper(),
            'p_display_name': payload.display_name,
            'p_reason': payload.reason,
            'p_actor': staff['id'],
        }).execute().data
    except Exception as exc:
        raise HTTPException(409, f'Master product update failed: {str(exc)}')
    return result


@router.get('/master-products/history')
def master_product_history(staff=Depends(_staff)):
    try:
        records = (_db().table('fadna_master_product_audit')
                   .select('id,event_at,product_key,action,old_product,new_product,reason,actor_user_id')
                   .order('event_at', desc=True).limit(100).execute().data or [])
    except Exception:
        raise HTTPException(503, 'Master product history unavailable')
    return {'events': records}
