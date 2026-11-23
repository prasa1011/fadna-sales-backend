"""Phase 3: Admin-reviewed, CODE-only bulk mapping. Existing APIs unchanged.
Install alongside admin_product_mapping_api.py and include this router once in main.py.
A preview never mutates DB; apply uses one atomic database RPC.
"""
import logging
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from admin_product_mapping_api import _staff, _db, _rules_and_products
from product_mapping_engine import normalize

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/sales/admin/product-mappings", tags=["Admin Product Mapping Bulk"])

class BulkCodeItem(BaseModel):
    source_system: Literal["ERP_API_1", "ERP_API_2"]
    erp_product_code: str = Field(min_length=1, max_length=250)
    master_product_key: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=5, max_length=1000)
    priority: int = Field(default=100, ge=0, le=100000)

    @model_validator(mode="after")
    def clean(self):
        if not normalize(self.erp_product_code):
            raise ValueError("ERP product code required")
        return self

class BulkCodeRequest(BaseModel):
    items: list[BulkCodeItem] = Field(min_length=1, max_length=50)


def _preflight(payload: BulkCodeRequest):
    _, _, products = _rules_and_products()
    try:
        existing = _db().table("fadna_product_mapping_rules").select(
            "id,rule_type,source_system,erp_product_code,is_active"
        ).eq("rule_type", "CODE").eq("is_active", True).execute().data or []
    except Exception:
        raise HTTPException(503, "Could not validate existing mapping rules")
    seen = set()
    errors = []
    for i, row in enumerate(payload.items):
        key = (row.source_system, normalize(row.erp_product_code))
        product = products.get(row.master_product_key)
        if not product or not product.get("is_active"):
            errors.append({"index": i, "error": "Unknown or inactive master product"})
        if key in seen:
            errors.append({"index": i, "error": "Duplicate identity in request"})
        seen.add(key)
        for rule in existing:
            if (normalize(rule.get("erp_product_code")) == key[1]
                and rule.get("source_system") in ("*", row.source_system)):
                errors.append({"index": i, "error": "Existing active CODE rule overlaps", "rule_id": rule["id"]})
                break
    return errors

@router.post("/bulk-code/preview")
def preview_bulk_code(payload: BulkCodeRequest, staff=Depends(_staff)):
    errors = _preflight(payload)
    return {"ready": not errors, "item_count": len(payload.items), "errors": errors,
            "note": "CODE mappings only; does not save data. Other rule types must be reviewed separately."}

@router.post("/bulk-code/apply")
def apply_bulk_code(payload: BulkCodeRequest, staff=Depends(_staff)):
    errors = _preflight(payload)
    if errors:
        raise HTTPException(409, {"message": "Bulk preflight failed; nothing saved", "errors": errors})
    try:
        response = _db().rpc("fadna_admin_bulk_save_code_rules", {
            "p_rules": [item.model_dump() for item in payload.items],
            "p_actor": staff["id"]
        }).execute()
        return response.data
    except Exception:
        logger.exception("FADNA atomic bulk CODE mapping failed")
        raise HTTPException(409, "Bulk save failed; database transaction rolled back. Check backend logs")
