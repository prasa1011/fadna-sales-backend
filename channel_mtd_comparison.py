"""FADNA channel net-sales comparisons for a selected calendar month.

Supports month=current, previous, or YYYY-MM.
- Current month: like-for-like MTD through today (Colombo time).
- Historical month: full selected month versus full preceding month.
- If preceding month has no stored rows, comparison stays N/A (not zero).
Read-only, authenticated, and limited to approved management roles.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

router = APIRouter(prefix="/sales", tags=["Sales Analytics"])
security = HTTPBearer(auto_error=False)
CHANNELS = ("GT", "MT", "SALON", "ONLINE", "INSTITUTE", "OTHER")
MAX_ROWS = 200000
PAGE_SIZE = 1000


def _management_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    # Lazy import prevents circular imports when main.py includes this router.
    from main import get_verified_staff
    staff = get_verified_staff(credentials)
    if str(staff.get("role", "")).upper() not in {"ADMIN", "GM", "SUPER_ADMIN"}:
        raise HTTPException(status_code=403, detail="Management access required")
    return staff


def _first_of_next_month(start: date) -> date:
    return date(start.year + (start.month == 12), start.month % 12 + 1, 1)


def _resolve_month(value: str, today: date) -> date:
    if value == "current":
        return today.replace(day=1)
    if value == "previous":
        return (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise HTTPException(status_code=422, detail="month must be current, previous or YYYY-MM")
    selected = date(int(value[:4]), int(value[5:]), 1)
    if selected > today.replace(day=1):
        raise HTTPException(status_code=422, detail="Future months are not available")
    return selected


def _decimal(value) -> Decimal:
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError("Non-finite amount")
        return result
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise HTTPException(status_code=503, detail="Invalid ERP net sales amount") from exc


def _read_amounts(start: date, end: date):
    """Page through a bounded transaction window, no silent Supabase truncation."""
    from main import admin_db
    totals = defaultdict(lambda: Decimal("0"))
    counts = defaultdict(int)
    offset = 0
    while True:
        try:
            response = (
                admin_db.table("sales_transactions")
                .select("id,channel,nett_amount")
                .gte("transaction_date", start.isoformat())
                .lt("transaction_date", end.isoformat())
                .order("id")
                .range(offset, offset + PAGE_SIZE - 1)
                .execute()
            )
            rows = response.data or []
        except Exception as exc:
            raise HTTPException(status_code=503, detail="ERP sales data temporarily unavailable") from exc
        for row in rows:
            channel = str(row.get("channel") or "").strip().upper()
            if channel not in CHANNELS:
                raise HTTPException(status_code=503, detail="ERP row has unrecognized sales channel; reconcile mapping")
            totals[channel] += _decimal(row.get("nett_amount"))
            counts[channel] += 1
        offset += len(rows)
        if offset >= MAX_ROWS and len(rows) == PAGE_SIZE:
            raise HTTPException(status_code=503, detail="MTD row count exceeds safe read limit")
        if len(rows) < PAGE_SIZE:
            break
    return totals, counts


@router.get("/channel-mtd-comparison")
def channel_mtd_comparison(
    month: str = Query("current", description="current, previous or YYYY-MM"),
    _staff: dict = Depends(_management_user),
):
    today = datetime.now(ZoneInfo("Asia/Colombo")).date()
    selected_start = _resolve_month(month.strip().lower(), today)
    previous_start = (selected_start - timedelta(days=1)).replace(day=1)
    selected_next = _first_of_next_month(selected_start)
    is_current = selected_start == today.replace(day=1)

    if is_current:
        # Like-for-like calendar-day MTD, inclusive of today's date.
        selected_end = today + timedelta(days=1)
        previous_month_last = selected_start - timedelta(days=1)
        matched_day = min(today.day, previous_month_last.day)
        previous_end = previous_start + timedelta(days=matched_day)
        comparison_type = "MATCHED_MTD"
    else:
        # Historical comparisons always use complete months, not today's day number.
        selected_end = selected_next
        previous_end = selected_start
        comparison_type = "FULL_MONTH"

    selected_totals, selected_counts = _read_amounts(selected_start, selected_end)
    prior_totals, prior_counts = _read_amounts(previous_start, previous_end)

    channel_data = {}
    for channel in CHANNELS:
        current = selected_totals[channel]
        previous_available = prior_counts[channel] > 0
        previous = prior_totals[channel] if previous_available else None
        growth = (
            float((current - previous) / previous * 100)
            if previous is not None and previous > 0
            else None
        )
        channel_data[channel] = {
            "current_mtd_lkr": float(current),
            "previous_mtd_lkr": float(previous) if previous is not None else None,
            "growth_pct": growth,
            "current_transactions": selected_counts[channel],
            "previous_transactions": prior_counts[channel],
            "comparison_available": previous_available,
        }

    return {
        "selected_month": selected_start.strftime("%Y-%m"),
        "comparison_type": comparison_type,
        "current_start": selected_start.isoformat(),
        "current_end_inclusive": (selected_end - timedelta(days=1)).isoformat(),
        "previous_start": previous_start.isoformat(),
        "previous_end_inclusive": (previous_end - timedelta(days=1)).isoformat(),
        "channels": channel_data,
        "note": "Historical months use full-month comparisons; current month uses matched calendar-day MTD. Missing prior data returns null.",
    }
