
import os
from datetime import date
from decimal import Decimal

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from supabase import create_client

load_dotenv()

router = APIRouter(prefix="/sales", tags=["Sales Analytics"])
bearer = HTTPBearer()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SECRET_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise RuntimeError("Supabase server configuration missing")

db = create_client(SUPABASE_URL, SUPABASE_KEY)


def allowed_months():
    today = date.today()
    current = today.replace(day=1)

    if current.month == 1:
        previous = current.replace(
            year=current.year - 1, month=12
        )
    else:
        previous = current.replace(month=current.month - 1)

    return current, previous



def verify_admin(
    credentials: HTTPAuthorizationCredentials = Depends(bearer)
):
    from main import get_verified_staff

    staff = get_verified_staff(credentials)

    allowed_roles = {
        "SUPER_ADMIN",
        "ADMIN",
        "GM",
    }

    if staff.get("role") not in allowed_roles:
        raise HTTPException(
            status_code=403,
            detail="Access denied"
        )

    return staff



@router.get("/summary")
def sales_summary(
    month: str = "current",
    channel: str = "ALL",
    user=Depends(verify_admin)
):
    current, previous = allowed_months()

    selected_month = current if month == "current" else previous

    if month not in {"current", "previous"}:
        raise HTTPException(
            status_code=400,
            detail="Month must be current or previous"
        )

    if channel.upper() not in {
        "ALL", "GT", "MT", "SALON",
        "ONLINE", "INSTITUTE", "OTHER"
    }:
        raise HTTPException(status_code=400, detail="Invalid channel")

    if selected_month.month == 12:
        end_date = selected_month.replace(
            year=selected_month.year + 1,
            month=1
        )
    else:
        end_date = selected_month.replace(
            month=selected_month.month + 1
        )

    total_amount = Decimal("0")
    total_quantity = Decimal("0")
    transaction_count = 0

    offset = 0
    page_size = 1000

    while True:
        query = (
            db.table("sales_transactions")
            .select("nett_amount,nett_qty")
            .gte("transaction_date", selected_month.isoformat())
            .lt("transaction_date", end_date.isoformat())
        )

        if channel.upper() != "ALL":
            query = query.eq("channel", channel.upper())

        response = query.range(
            offset, offset + page_size - 1
        ).execute()

        records = response.data or []

        for record in records:
            total_amount += Decimal(
                str(record.get("nett_amount") or "0")
            )
            total_quantity += Decimal(
                str(record.get("nett_qty") or "0")
            )

        transaction_count += len(records)

        if len(records) < page_size:
            break

        offset += page_size

    return {
        "status": "success",
        "month": selected_month.strftime("%Y-%m"),
        "channel": channel.upper(),
        "net_sales_lkr": float(total_amount),
        "net_sales_qty": float(total_quantity),
        "transaction_count": transaction_count,
    }
