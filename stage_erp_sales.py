
"""
FADNA ERP -> SUPABASE STAGING UPLOAD

Uses the previously validated api_mapped.xlsx.
Does NOT modify public.sales_transactions.
"""

import os
import json
import uuid
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openpyxl import load_workbook


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

PREVIEW_DIR = BASE_DIR / "local_data" / "api_preview"
EXCEL_FILE = PREVIEW_DIR / "api_mapped.xlsx"
REPORT_FILE = PREVIEW_DIR / "api_preview_report.json"

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

TABLE = "erp_sales_staging"
CHUNK_SIZE = 200
MONEY = Decimal("0.01")

FIELD_MAP = {
    "Date": "transaction_date",
    "DocumentNo": "document_no",
    "Code": "product_code",
    "Product": "product",
    "Category": "category",
    "Customer": "customer",
    "Rep": "rep",
    "Region": "region",
    "Route": "route",
    "InvoiceCategory": "invoice_category",
    "Channel": "channel",
    "SalesUnit": "sales_unit",
    "NettQty": "nett_qty",
    "NettAmount": "nett_amount",
    "SourceSystem": "source_system",
}


def decimal_value(value):
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def money_round(value):
    return value.quantize(
        MONEY,
        rounding=ROUND_HALF_UP,
    )


def date_value(value):
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(
            value, datetime
        ) else value.isoformat()

    return str(value).strip()


def read_validated_data():
    if not EXCEL_FILE.exists():
        raise RuntimeError(
            f"Mapped Excel file not found: {EXCEL_FILE}"
        )

    if not REPORT_FILE.exists():
        raise RuntimeError(
            f"Validation report not found: {REPORT_FILE}"
        )

    report = json.loads(
        REPORT_FILE.read_text(encoding="utf-8")
    )

    if report.get("status") != "PASS":
        raise RuntimeError(
            "Preview validation is not PASS. "
            "Upload cancelled."
        )

    if report.get("supabase_modified") is not False:
        raise RuntimeError(
            "Unexpected preview report. Upload cancelled."
        )

    workbook = load_workbook(
        EXCEL_FILE,
        read_only=True,
        data_only=True,
    )

    try:
        sheet = workbook.active
        iterator = sheet.iter_rows(values_only=True)
        headers = list(next(iterator))

        missing = set(FIELD_MAP) - set(headers)

        if missing:
            raise RuntimeError(
                f"Missing Excel columns: {sorted(missing)}"
            )

        rows = []
        amount_by_source = Counter()
        qty_by_source = Counter()
        count_by_source = Counter()

        for values in iterator:
            record = dict(zip(headers, values))

            if all(v is None for v in values):
                continue

            if record.get("Channel") == "REVIEW":
                raise RuntimeError(
                    "Unmapped record found. Upload cancelled."
                )

            source = str(
                record.get("SourceSystem") or ""
            ).strip()

            if source not in {"ERP_API_1", "ERP_API_2"}:
                raise RuntimeError(
                    f"Unexpected source: {source}"
                )

            item = {}

            for excel_name, database_name in FIELD_MAP.items():
                value = record.get(excel_name)

                if database_name == "transaction_date":
                    value = date_value(value)

                elif database_name in {
                    "nett_qty", "nett_amount"
                }:
                    value = str(decimal_value(value))

                elif value is not None:
                    value = str(value)

                item[database_name] = value

            rows.append(item)

            count_by_source[source] += 1

            amount_by_source[source] += decimal_value(
                record.get("NettAmount")
            )

            qty_by_source[source] += decimal_value(
                record.get("NettQty")
            )

        # Validate against the existing local report.
        for source in ("ERP_API_1", "ERP_API_2"):
            expected = report["sources"][source]

            expected_count = int(
                expected["counts"].get("mapped", 0)
            )

            expected_amount = Decimal(
                expected["amounts"]["mapped_amount"]
            )

            expected_qty = Decimal(
                expected["quantities"]["mapped_qty"]
            )

            if count_by_source[source] != expected_count:
                raise RuntimeError(
                    f"{source}: row count mismatch"
                )

            # Excel stores numeric cells as floats.
            # Compare financial totals to cents.
            if money_round(amount_by_source[source]) != (
                money_round(expected_amount)
            ):
                raise RuntimeError(
                    f"{source}: amount mismatch"
                )

            if qty_by_source[source] != expected_qty:
                raise RuntimeError(
                    f"{source}: quantity mismatch"
                )

        if not rows:
            raise RuntimeError("No records to upload")

        return rows, count_by_source, amount_by_source

    finally:
        workbook.close()


def request_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }


def upload_batch(client, records, batch_id):
    endpoint = f"{SUPABASE_URL}/rest/v1/{TABLE}"

    for start in range(0, len(records), CHUNK_SIZE):
        chunk = records[start:start + CHUNK_SIZE]

        payload = [
            {
                **record,
                "import_batch_id": batch_id,
            }
            for record in chunk
        ]

        response = client.post(
            endpoint,
            headers=request_headers(),
            json=payload,
        )

        response.raise_for_status()

        print(
            f"Uploaded: {min(start + CHUNK_SIZE, len(records))}"
            f"/{len(records)}"
        )


def verify_batch(client, batch_id):
    endpoint = f"{SUPABASE_URL}/rest/v1/{TABLE}"

    offset = 0
    page_size = 1000

    counts = Counter()
    amounts = Counter()

    while True:
        response = client.get(
            endpoint,
            headers=request_headers(),
            params={
                "select": "source_system,nett_amount",
                "import_batch_id": f"eq.{batch_id}",
                "order": "id.asc",
                "limit": page_size,
                "offset": offset,
            },
        )

        response.raise_for_status()
        page = response.json()

        for record in page:
            source = record["source_system"]
            counts[source] += 1
            amounts[source] += decimal_value(
                record["nett_amount"]
            )

        if len(page) < page_size:
            break

        offset += page_size

    return counts, amounts


def main():
    print("\nFADNA ERP STAGING UPLOAD")
    print("========================")

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY "
            "is missing in backend/.env"
        )

    records, local_counts, local_amounts = (
        read_validated_data()
    )

    print("Local validation: PASS")
    print("Records to stage:", len(records))
    print("Production table: NOT MODIFIED")

    for source in ("ERP_API_1", "ERP_API_2"):
        print(
            source,
            "records:",
            local_counts[source],
        )

    # Require an explicit confirmation before writing.
    confirmation = input(
        "\nType STAGE to upload to the staging table: "
    ).strip()

    if confirmation != "STAGE":
        print("Upload cancelled.")
        return

    batch_id = str(uuid.uuid4())

    manifest_path = (
        PREVIEW_DIR / f"staging_batch_{batch_id}.json"
    )

    manifest = {
        "batch_id": batch_id,
        "status": "STARTED",
        "expected_records": len(records),
        "table": TABLE,
        "production_modified": False,
    }

    manifest_path.write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )

    try:
        with httpx.Client(timeout=120) as client:
            upload_batch(client, records, batch_id)

            print("\nVerifying staging batch...")

            db_counts, db_amounts = verify_batch(
                client, batch_id
            )

        problems = []

        for source in ("ERP_API_1", "ERP_API_2"):
            if db_counts[source] != local_counts[source]:
                problems.append(
                    f"{source}: row count mismatch"
                )

            if money_round(db_amounts[source]) != (
                money_round(local_amounts[source])
            ):
                problems.append(
                    f"{source}: sales total mismatch"
                )

        if problems:
            raise RuntimeError(
                "; ".join(problems)
            )

        manifest["status"] = "STAGING_VERIFIED"

        print("\n========================")
        print("STATUS: STAGING_VERIFIED")
        print("Batch ID:", batch_id)
        print("Verified rows:", sum(db_counts.values()))
        print("Production table: NOT MODIFIED")

    except Exception as error:
        manifest["status"] = "FAILED_OR_PARTIAL"
        manifest["error"] = str(error)

        print("\nSTATUS: FAILED_OR_PARTIAL")
        print("Batch ID:", batch_id)
        print(
            "Some rows may already exist in staging."
        )
        print("Do not promote this batch.")
        raise

    finally:
        manifest_path.write_text(
            json.dumps(manifest, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
