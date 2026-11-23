"""FADNA supervisor scope API for the EXISTING Supabase tables:
  supervisor_access_policies(user_id,channel_mode,unit_mode,product_mode,updated_at)
  supervisor_access_items(id,user_id,item_type,channel,item_code)

Register once in backend/main.py: app.include_router(supervisor_router).
Only verified active staff can call APIs. All scope filtering happens on the server.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator

router = APIRouter(prefix="/sales", tags=["Supervisor"])
bearer = HTTPBearer(auto_error=False)
log = logging.getLogger(__name__)
CHANNELS = {"GT", "MT", "SALON", "ONLINE", "INSTITUTE", "OTHER"}


def _db():
    from main import admin_db
    return admin_db


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError):
        raise HTTPException(422, "Invalid user ID") from None


def _staff(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    from main import get_verified_staff
    return get_verified_staff(credentials)


def _admin(staff=Depends(_staff)):
    if str(staff.get("role", "")).upper() not in {"ADMIN", "SUPER_ADMIN"}:
        raise HTTPException(403, "Admin access required")
    return staff


def _supervisor(staff=Depends(_staff)):
    if str(staff.get("role", "")).upper() != "SUPERVISOR":
        raise HTTPException(403, "Supervisor access required")
    return staff


def _fetch(table, columns="*", **filters):
    query = _db().table(table).select(columns)
    for key, value in filters.items():
        query = query.eq(key, value)
    return query.execute().data or []


def _norm(text):
    return str(text or "").strip().upper()


def _catalog_targets():
    from target_calculator import calculate_targets
    from test_google_sheets import connect_to_google_sheets, read_monthly_targets
    payload = calculate_targets(read_monthly_targets(connect_to_google_sheets()))
    return payload


def _master_products():
    # Product permission IDs MUST come from the existing mapping master.
    data = _fetch("fadna_master_products", "product_key,display_name,is_active", is_active=True)
    return {str(r["product_key"]).upper(): r for r in data}


class UnitPair(BaseModel):
    channel: str
    unit_code: str = Field(min_length=1, max_length=120)

    @field_validator("channel")
    @classmethod
    def clean_channel(cls, value):
        value = _norm(value)
        if value not in CHANNELS:
            raise ValueError("Invalid channel")
        return value

    @field_validator("unit_code")
    @classmethod
    def clean_unit(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Empty unit code")
        return value


class SupervisorPolicyUpdate(BaseModel):
    channel_mode: str = "SELECTED"
    channels: list[str] = Field(default_factory=list, max_length=6)
    unit_mode: str = "SELECTED"
    units: list[UnitPair] = Field(default_factory=list, max_length=150)
    rep_user_ids: list[str] = Field(default_factory=list, max_length=100)
    product_mode: str = "SELECTED"
    product_keys: list[str] = Field(default_factory=list, max_length=300)
    reason: str = Field(min_length=5, max_length=500)

    @field_validator("channel_mode", "unit_mode", "product_mode")
    @classmethod
    def valid_mode(cls, v):
        v = _norm(v)
        if v not in {"ALL", "SELECTED"}:
            raise ValueError("Mode must be ALL or SELECTED")
        return v

    @field_validator("channels")
    @classmethod
    def valid_channels(cls, values):
        values = [_norm(c) for c in values]
        if len(values) != len(set(values)) or not set(values).issubset(CHANNELS):
            raise ValueError("Invalid channel selection")
        return values

    @field_validator("product_keys")
    @classmethod
    def valid_products(cls, values):
        values = [_norm(p) for p in values]
        if not all(values) or len(values) != len(set(values)):
            raise ValueError("Invalid product selection")
        return values


def _read_policy(uid):
    rows = _fetch("supervisor_access_policies", user_id=uid)
    if not rows:
        raise HTTPException(403, "Supervisor policy not configured")
    p = rows[0]
    items = _fetch("supervisor_access_items", "item_type,channel,item_code", user_id=uid)
    result = {
        "channel_mode": _norm(p["channel_mode"]),
        "unit_mode": _norm(p["unit_mode"]),
        "product_mode": _norm(p["product_mode"]),
        "channels": [], "units": [], "rep_user_ids": [], "product_keys": [],
    }
    for item in items:
        typ = _norm(item.get("item_type"))
        code = str(item.get("item_code") or "").strip()
        ch = _norm(item.get("channel"))
        if typ == "CHANNEL":
            result["channels"].append(_norm(code))
        elif typ == "UNIT":
            result["units"].append({"channel": ch, "unit_code": code})
        elif typ == "REP":
            result["rep_user_ids"].append(code)
        elif typ == "PRODUCT":
            result["product_keys"].append(_norm(code))
    return result


def _resolved_scope(uid, *, require_active_reps=True):
    policy = _read_policy(uid)
    channel_mode = policy["channel_mode"]
    unit_mode = policy["unit_mode"]
    product_mode = policy["product_mode"]
    if any(m not in {"ALL", "SELECTED"} for m in (channel_mode, unit_mode, product_mode)):
        raise HTTPException(403, "Invalid supervisor policy")
    channels = set(CHANNELS) if channel_mode == "ALL" else set(policy["channels"]) & CHANNELS
    if not channels:
        raise HTTPException(403, "No authorized channels")
    products = None if product_mode == "ALL" else set(policy["product_keys"])
    if products is not None and not products:
        raise HTTPException(403, "No authorized products")
    units = None
    if unit_mode == "SELECTED":
        units = {(_norm(r["channel"]), _norm(r["unit_code"])) for r in policy["units"]}
        for rid in policy["rep_user_ids"]:
            rep = _fetch("staff_profiles", "id,role,is_active", id=_uuid(rid))
            if not rep or rep[0]["role"] != "SALES_REP":
                continue
            if require_active_reps and not rep[0]["is_active"]:
                continue
            assignments = _fetch("sales_rep_assignments", "channel,unit_code,is_active", user_id=rid)
            units.update((_norm(x["channel"]), _norm(x["unit_code"])) for x in assignments if x["is_active"])
        units = {x for x in units if x[0] in channels}
        if not units:
            raise HTTPException(403, "No authorized ERP units")
    return channels, units, products, policy


def validate_saved_supervisor_policy(uid):
    """Used by Admin activation, rejects incomplete permissions before reactivation."""
    rows = _fetch("staff_profiles", "id,role", id=_uuid(uid))
    if not rows or rows[0]["role"] != "SUPERVISOR":
        raise HTTPException(409, "SUPERVISOR role required")
    _resolved_scope(uid)


@router.get("/admin/supervisors/catalog")
def catalog(_actor=Depends(_admin)):
    try:
        payload = _catalog_targets()
        reps = _fetch("staff_profiles", "id,username,full_name,role,is_active", role="SALES_REP")
        return {"channels": sorted(CHANNELS), "units": payload["units"],
                "reps": reps, "products": list(_master_products().values())}
    except Exception:
        log.exception("Supervisor assignment catalog failed")
        raise HTTPException(503, "Supervisor catalog unavailable") from None


@router.get("/admin/supervisors/{user_id}/policy")
def admin_policy(user_id: str, _actor=Depends(_admin)):
    try:
        return _read_policy(_uuid(user_id))
    except HTTPException:
        raise
    except Exception:
        log.exception("Cannot read supervisor policy")
        raise HTTPException(503, "Supervisor policy unavailable") from None


@router.put("/admin/supervisors/{user_id}/policy")
def save_policy(user_id: str, body: SupervisorPolicyUpdate, actor=Depends(_admin)):
    uid = _uuid(user_id)
    staff = _fetch("staff_profiles", "id,role", id=uid)
    if not staff:
        raise HTTPException(404, "User not found")
    if staff[0]["role"] != "SUPERVISOR":
        raise HTTPException(409, "SUPERVISOR role required")
    if body.channel_mode == "SELECTED" and not body.channels:
        raise HTTPException(422, "Select at least one channel")
    if body.unit_mode == "SELECTED" and not (body.units or body.rep_user_ids):
        raise HTTPException(422, "Select units or reps")
    if body.product_mode == "SELECTED" and not body.product_keys:
        raise HTTPException(422, "Select products")
    if body.channel_mode == "ALL" and body.channels:
        raise HTTPException(422, "ALL channels cannot include a selected-channel list")
    if body.unit_mode == "ALL" and (body.units or body.rep_user_ids):
        raise HTTPException(422, "ALL units cannot include selected units/reps")
    if body.product_mode == "ALL" and body.product_keys:
        raise HTTPException(422, "ALL products cannot include a selected-product list")

    # Validate against live Google Sheet, existing reps, and mapped product master.
    try:
        available = {(_norm(u["channel"]), _norm(u["unit_code"])) for u in _catalog_targets()["units"]}
        requested = [(_norm(u.channel), _norm(u.unit_code)) for u in body.units]
        if len(requested) != len(set(requested)) or not set(requested).issubset(available):
            raise HTTPException(422, "Units must exist in live Google Target Sheet")
        if body.channel_mode == "SELECTED" and any(c not in body.channels for c, _ in requested):
            raise HTTPException(422, "Unit outside authorized channel selection")
        repids = [_uuid(x) for x in body.rep_user_ids]
        if len(repids) != len(set(repids)):
            raise HTTPException(422, "Duplicate Sales Reps")
        for rid in repids:
            rep = _fetch("staff_profiles", "role,is_active", id=rid)
            if not rep or rep[0]["role"] != "SALES_REP" or not rep[0]["is_active"]:
                raise HTTPException(422, "Only active Sales Reps can be assigned")
            links = _fetch("sales_rep_assignments", "channel,unit_code,is_active", user_id=rid)
            usable = [x for x in links if x["is_active"] and (_norm(x["channel"]), _norm(x["unit_code"])) in available]
            if not usable:
                raise HTTPException(422, "Selected Rep has no active unit in target sheet")
            if body.channel_mode == "SELECTED" and any(_norm(x["channel"]) not in body.channels for x in usable):
                raise HTTPException(422, "Rep assignment extends beyond selected channels")
        if not set(body.product_keys).issubset(_master_products()):
            raise HTTPException(422, "Unknown or inactive product key")
    except HTTPException:
        raise
    except Exception:
        log.exception("Supervisor policy validation unavailable")
        raise HTTPException(503, "Supervisor assignment validation unavailable") from None

    # Supabase REST calls are not atomic across tables. Fail closed by keeping
    # supervisor inactive until a successful save and an EXPLICIT activation.
    try:
        db = _db()
        db.table("staff_profiles").update({"is_active": False}).eq("id", uid).execute()
        # Delete old policy first (items cascade); errors must never allow access.
        db.table("supervisor_access_policies").delete().eq("user_id", uid).execute()
        db.table("supervisor_access_policies").insert({
            "user_id": uid, "channel_mode": body.channel_mode,
            "unit_mode": body.unit_mode, "product_mode": body.product_mode,
        }).execute()
        items = []
        if body.channel_mode == "SELECTED":
            items.extend({"user_id": uid, "item_type": "CHANNEL", "channel": "", "item_code": c} for c in body.channels)
        if body.unit_mode == "SELECTED":
            items.extend({"user_id": uid, "item_type": "UNIT", "channel": u.channel, "item_code": u.unit_code} for u in body.units)
            items.extend({"user_id": uid, "item_type": "REP", "channel": "", "item_code": r} for r in repids)
        if body.product_mode == "SELECTED":
            items.extend({"user_id": uid, "item_type": "PRODUCT", "channel": "", "item_code": p} for p in body.product_keys)
        if items:
            db.table("supervisor_access_items").insert(items).execute()
        validate_saved_supervisor_policy(uid)
        try:
            db.table("fadna_user_management_audit").insert({
                "actor_user_id": actor["id"], "target_user_id": uid,
                "action": "SUPERVISOR_POLICY_SAVED", "reason": body.reason,
            }).execute()
        except Exception:
            log.exception("Supervisor policy saved but audit log failed")
        return {"status": "SAVED_INACTIVE", "message": "Policy saved. Admin must activate supervisor explicitly."}
    except HTTPException:
        raise
    except Exception:
        log.exception("Supervisor save failed; user remains inactive")
        raise HTTPException(503, "Supervisor policy save failed; account remains inactive") from None


@router.get("/supervisor/my-permissions")
def my_permissions(staff=Depends(_supervisor)):
    try:
        channels, units, products, policy = _resolved_scope(staff["id"])
        return {"policy": policy, "effective": {
            "channels": sorted(channels),
            "units": "ALL" if units is None else [
                {"channel": c, "unit_code": u} for c, u in sorted(units)],
            "products": "ALL" if products is None else sorted(products),
        }}
    except HTTPException:
        raise
    except Exception:
        log.exception("Cannot resolve supervisor scope")
        raise HTTPException(503, "Supervisor permissions unavailable") from None


def _num(value):
    try:
        result = Decimal(str(value if value is not None else 0))
        return result if result.is_finite() else Decimal(0)
    except Exception:
        return Decimal(0)


@router.get("/supervisor/dashboard")
def dashboard(channel: str = Query("ALL"), unit_code: str = Query("ALL"), staff=Depends(_supervisor)):
    from main import admin_db
    from product_performance import mapping_configuration, match_product_name, master_category_aliases

    try:
        channels, allowed_units, allowed_products, policy = _resolved_scope(staff["id"])
        ch, unit = _norm(channel), _norm(unit_code)
        if ch != "ALL" and ch not in channels:
            raise HTTPException(403, "Channel not assigned")
        if unit != "ALL":
            if ch == "ALL":
                raise HTTPException(422, "Select channel first")
            if allowed_units is not None and (ch, unit) not in allowed_units:
                raise HTTPException(403, "ERP Unit not assigned")
        selected_channels = sorted(channels if ch == "ALL" else {ch})
        today = datetime.now(ZoneInfo("Asia/Colombo")).date()
        month_start = today.replace(day=1)
        prev_end = month_start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
        # Like-for-like previous MTD through the same day-of-month.
        from calendar import monthrange
        prev_comparable = prev_start.replace(day=min(today.day, monthrange(prev_start.year, prev_start.month)[1]))

        payload = _catalog_targets()
        catalog_units = payload["units"]
        # Re-use the same mapping configuration that ERP products use.
        masters = _master_products()
        aliases = master_category_aliases(masters)
        rules, excluded = mapping_configuration(set(masters))

        targets = defaultdict(Decimal)
        per_unit_target = defaultdict(Decimal)
        for record in catalog_units:
            c, u = _norm(record["channel"]), _norm(record["unit_code"])
            if c not in selected_channels or (unit != "ALL" and u != unit):
                continue
            if allowed_units is not None and (c, u) not in allowed_units:
                continue
            for header, qty in (record.get("products") or {}).items():
                # Google Target headings map via exact master-key/display-name aliases.
                # Never guess from ERP text keywords or leak unmapped products.
                key = aliases.get(_norm(header), "")
                if not key:
                    continue
                if allowed_products is not None and key not in allowed_products:
                    continue
                quantity = _num(qty)
                targets[key] += quantity
                per_unit_target[(c, u)] += quantity

        current = defaultdict(lambda: {"qty": Decimal(0), "lkr": Decimal(0)})
        previous = defaultdict(lambda: {"qty": Decimal(0), "lkr": Decimal(0)})
        per_unit_sold = defaultdict(Decimal)
        offset = 0
        while True:
            rows = (admin_db.table("sales_transactions")
                    .select("id,transaction_date,channel,sales_unit,product,nett_qty,nett_amount")
                    .gte("transaction_date", prev_start.isoformat())
                    .lt("transaction_date", (today + timedelta(days=1)).isoformat())
                    .in_("channel", selected_channels)
                    .order("id")
                    .range(offset, offset + 999).execute().data or [])
            for r in rows:
                c, u = _norm(r.get("channel")), _norm(r.get("sales_unit"))
                if (unit != "ALL" and u != unit) or (allowed_units is not None and (c, u) not in allowed_units):
                    continue
                txn_date = datetime.fromisoformat(str(r["transaction_date"])[:10]).date()
                if prev_comparable < txn_date < month_start:
                    continue
                key, status = match_product_name(r.get("product"), rules, excluded)
                if not key:
                    continue
                key = _norm(key)
                if allowed_products is not None and key not in allowed_products:
                    continue
                bucket = current if txn_date >= month_start else previous
                quantity = _num(r.get("nett_qty"))
                bucket[key]["qty"] += quantity
                bucket[key]["lkr"] += _num(r.get("nett_amount"))
                if txn_date >= month_start:
                    per_unit_sold[(c, u)] += quantity
            offset += len(rows)
            if len(rows) < 1000:
                break
            if offset >= 200000:
                raise HTTPException(503, "Sales pagination safety limit reached")

        keys = set(targets) | set(current) | set(previous)
        products = []
        for key in sorted(keys):
            tgt, sold, prev = targets[key], current[key]["qty"], previous[key]["qty"]
            products.append({"product_key": key, "target_qty": float(tgt),
                             "sold_qty": float(sold), "net_sales_lkr": float(current[key]["lkr"]),
                             "achievement_pct": float(sold/tgt*100) if tgt > 0 else None,
                             "remaining_75": float(max(Decimal(0), tgt*Decimal(".75")-sold)),
                             "remaining_100": float(max(Decimal(0), tgt-sold)),
                             "previous_mtd_qty": float(prev),
                             "growth_pct": float((sold-prev)/prev*100) if prev > 0 else None})
        unit_keys = set(per_unit_target) | set(per_unit_sold)
        unit_rows = []
        for c, u in sorted(unit_keys):
            target_qty, sold_qty = per_unit_target[(c, u)], per_unit_sold[(c, u)]
            unit_rows.append({"channel": c, "unit_code": u, "target_qty": float(target_qty),
                              "sold_qty": float(sold_qty),
                              "achievement_pct": float(sold_qty/target_qty*100) if target_qty > 0 else None})
        target_total = sum(targets.values(), Decimal(0))
        current_total = sum((r["qty"] for r in current.values()), Decimal(0))
        prev_total = sum((r["qty"] for r in previous.values()), Decimal(0))
        amount = sum((r["lkr"] for r in current.values()), Decimal(0))
        return {"status": "success", "api_version": "supervisor-scope-v2",
                "as_of": today.isoformat(),
                "scope": {"channels": selected_channels,
                          "units": "ALL" if allowed_units is None else [
                              {"channel": c, "unit_code": u} for c, u in sorted(allowed_units)],
                          "products": "ALL" if allowed_products is None else sorted(allowed_products)},
                "summary": {"target_qty": float(target_total), "sold_qty": float(current_total),
                            "achievement_pct": float(current_total/target_total*100) if target_total > 0 else None,
                            "net_sales_lkr": float(amount), "previous_mtd_qty": float(prev_total),
                            "remaining_75": float(max(Decimal(0), target_total*Decimal(".75")-current_total)),
                            "remaining_100": float(max(Decimal(0), target_total-current_total))},
                "products": products, "units": unit_rows,
                "note": "All totals are filtered by supervisor permissions before aggregation."}
    except HTTPException:
        raise
    except Exception:
        log.exception("Supervisor dashboard computation failed")
        raise HTTPException(503, "Supervisor dashboard unavailable") from None
