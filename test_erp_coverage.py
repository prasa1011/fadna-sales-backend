
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from integrations.erp_clients import (
    API_SOURCES,
    fetch_source,
)


def numeric(value):
    text = str(value or "").strip()
    text = text.replace(",", "")

    if not text:
        raise ValueError("Missing numeric value")

    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError("Invalid numeric value")


for source in API_SOURCES:
    print(f"\n===== {source} =====")

    try:
        rows = fetch_source(source)["records"]

        dates = []
        years = Counter()
        qty_total = Decimal("0")
        amount_total = Decimal("0")
        invalid_rows = 0

        for row in rows:
            try:
                d = date.fromisoformat(
                    str(row["Date"]).strip()
                )

                qty = numeric(row["NettQty"])
                amount = numeric(row["NettAmount"])

                dates.append(d)
                years[d.year] += 1

                qty_total += qty
                amount_total += amount

            except (ValueError, KeyError, TypeError):
                invalid_rows += 1

        print("Raw record count:", len(rows))
        print("Invalid rows:", invalid_rows)

        if dates:
            print("First date:", min(dates))
            print("Last date:", max(dates))

        print("Records by year:", dict(sorted(years.items())))
        print("Total net quantity:", qty_total)
        print("Total net amount:", amount_total)
        print("Database: NOT MODIFIED")

    except Exception as error:
        print("FAILED:", type(error).__name__)

