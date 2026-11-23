
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from test_google_sheets import (
    connect_to_google_sheets,
    read_monthly_targets,
)


def identify_channel(unit_code):
    code = str(unit_code).strip().upper()

    if code.startswith("REP-"):
        return "GT"

    if code.startswith("MT-"):
        return "MT"

    if code.startswith("SL-"):
        return "SALON"

    if code == "ONLINE":
        return "ONLINE"

    if code == "INSTITUTE":
        return "INSTITUTE"

    return None



def parse_quantity(value, row_number, product, warnings):
    # Empty or unassigned targets
    if value is None:
        return None

    text = str(value).strip()

    if text.upper() in {
        "", "-", "–", "—",
        "N/A", "NA", "NONE", "NULL"
    }:
        return None

    # Other text is also treated as empty,
    # but retain a warning for data quality.
    if isinstance(value, bool):
        warnings.append(
            f"Row {row_number}, {product}: "
            "text value treated as empty"
        )
        return None

    try:
        number = Decimal(
            text.replace(",", "")
        )

        if (
            not number.is_finite()
            or number < 0
            or number != number.to_integral_value()
        ):
            raise InvalidOperation

        return int(number)

    except (InvalidOperation, ValueError):
        warnings.append(
            f"Row {row_number}, {product}: "
            "text value treated as empty"
        )
        return None



def calculate_targets(rows):
    if not rows:
        raise ValueError("Google Sheet is empty.")

    headers = [
        str(value).strip()
        for value in rows[0]
    ]

    if not headers or headers[0].lower() != "unit":
        raise ValueError(
            "First header must be 'Unit'."
        )

    products = []
    product_columns = []

    seen_products = set()

    for col_index in range(1, len(headers)):
        product = headers[col_index]

        if not product:
            continue

        normalized = product.upper()

        if normalized in seen_products:
            raise ValueError(
                f"Duplicate product header: {product}"
            )

        seen_products.add(normalized)
        products.append(product)
        product_columns.append((col_index, product))

    if not products:
        raise ValueError("No product columns found.")

    channels = {
        key: {
            "units": 0,
            "target_qty": 0,
        }
        for key in [
            "GT",
            "MT",
            "SALON",
            "ONLINE",
            "INSTITUTE",
        ]
    }

    product_totals = {
        product: 0 for product in products
    }

    units = []
    warnings = []
    seen_units = set()

    for row_number, row in enumerate(rows[1:], start=2):
        if not row:
            continue

        unit_code = str(row[0]).strip()

        if not unit_code:
            if any(
                str(value).strip()
                for value in row[1:]
            ):
                warnings.append(
                    f"Row {row_number}: "
                    "data found without a unit code"
                )
            continue

        channel = identify_channel(unit_code)

        if channel is None:
            warnings.append(
                f"Row {row_number}: "
                "unrecognized unit code"
            )
            continue

        normalized_unit = unit_code.upper()

        if normalized_unit in seen_units:
            raise ValueError(
                f"Duplicate unit code: {unit_code}"
            )

        seen_units.add(normalized_unit)

        unit_products = {}
        unit_total = 0
        populated_cells = 0

        for col_index, product in product_columns:
            value = (
                row[col_index]
                if col_index < len(row)
                else None
            )

            quantity = parse_quantity(
                value,
                row_number,
                product,
                warnings,
            )

            if quantity is not None:
                populated_cells += 1

            safe_quantity = (
                quantity if quantity is not None else 0
            )

            unit_products[product] = safe_quantity
            unit_total += safe_quantity
            product_totals[product] += safe_quantity

        # Detect values beyond the known headers.
        if len(row) > len(headers):
            extra = row[len(headers):]

            if any(
                str(value).strip()
                for value in extra
            ):
                warnings.append(
                    f"Row {row_number}, {unit_code}: "
                    "nonempty values beyond product headers"
                )

        if populated_cells == 0:
            warnings.append(
                f"Row {row_number}, {unit_code}: "
                "all product targets are blank"
            )

        channels[channel]["units"] += 1
        channels[channel]["target_qty"] += unit_total

        units.append({
            "unit_code": unit_code,
            "channel": channel,
            "target_qty": unit_total,
            "populated_product_cells": populated_cells,
            "products": unit_products,
        })

    company_total = sum(
        item["target_qty"]
        for item in units
    )

    channel_total = sum(
        item["target_qty"]
        for item in channels.values()
    )

    product_total = sum(product_totals.values())

    if not (
        company_total
        == channel_total
        == product_total
    ):
        raise ValueError(
            "Target reconciliation failed."
        )

    return {
        "source": "Google Sheets",
        "quantity_unit": "units",
        "fetched_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "summary": {
            "company_target_qty": company_total,
            "unit_count": len(units),
            "product_count": len(products),
            "channel_count": len(channels),
            "warning_count": len(warnings),
        },
        "channels": channels,
        "products": product_totals,
        "units": units,
        "warnings": warnings,
    }


def main():
    service = connect_to_google_sheets()
    rows = read_monthly_targets(service)

    result = calculate_targets(rows)

    print("\n====== FADNA TARGET SUMMARY ======")

    print(
        "Company Target Qty:",
        f"{result['summary']['company_target_qty']:,}"
    )

    print(
        "Sales Units:",
        result["summary"]["unit_count"]
    )

    print(
        "Products:",
        result["summary"]["product_count"]
    )

    print("\n====== CHANNEL TARGETS ======")

    for name, data in result["channels"].items():
        print(
            f"{name:12s} | "
            f"Units: {data['units']:2d} | "
            f"Target Qty: {data['target_qty']:,}"
        )

    print("\n====== PRODUCT TARGETS ======")

    for product, quantity in result["products"].items():
        print(f"{product:20s} | {quantity:,}")

    print("\n====== VALIDATION ======")

    warnings = result["warnings"]

    if warnings:
        for warning in warnings:
            print("WARNING:", warning)
    else:
        print("No validation warnings.")

    print(
        "\nTotal Warnings:",
        len(warnings)
    )

    # Local report: no credentials are written.
    with open(
        "target_summary.json",
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            result,
            file,
            indent=2,
            ensure_ascii=False,
        )

    print(
        "\nSaved report: target_summary.json"
    )


if __name__ == "__main__":
    main()
