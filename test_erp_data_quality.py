
from collections import Counter
from integrations.erp_clients import (
    API_SOURCES,
    fetch_source,
)

REQUIRED = [
    "Code",
    "Product",
    "Date",
    "DocumentNo",
    "NettQty",
    "NettAmount",
]

for source_name in API_SOURCES:
    print(f"\n===== {source_name} =====")

    try:
        result = fetch_source(source_name)
        rows = result["records"]

        print("Total records:", len(rows))

        print("\nMissing fields:")
        for field in REQUIRED:
            missing = sum(
                1 for row in rows
                if not str(row.get(field) or "").strip()
            )
            print(f"  {field}: {missing}")

        # Candidate invoice-line identity,
        # not yet an approved unique key.
        keys = [
            (
                str(r.get("Date") or "").strip(),
                str(r.get("DocumentNo") or "").strip(),
                str(r.get("Code") or "").strip(),
            )
            for r in rows
        ]

        counts = Counter(keys)

        duplicate_groups = sum(
            1 for count in counts.values()
            if count > 1
        )

        extra_duplicate_rows = sum(
            count - 1
            for count in counts.values()
            if count > 1
        )

        print("\nCandidate key: Date + DocumentNo + Code")
        print("Duplicate groups:", duplicate_groups)
        print("Extra repeated rows:", extra_duplicate_rows)

        dates = [
            str(r.get("Date") or "").strip()
            for r in rows
            if r.get("Date")
        ]

        print("\nDate examples:", list(dict.fromkeys(dates))[:5])

        print("\nValidation: COMPLETED")
        print("Database: NOT MODIFIED")

    except Exception as error:
        print("Validation: FAILED")
        print("Error type:", type(error).__name__)
