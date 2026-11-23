
from collections import Counter, defaultdict
from integrations.erp_clients import API_SOURCES, fetch_source

FIELDS = [
    "Code", "Product", "Category",
    "Region", "Rep", "Customer", "Route",
    "InvoiceCategory", "Year", "Month",
    "Date", "DocumentNo", "NettQty",
    "NettAmount"
]

KEY_FIELDS = ["Date", "DocumentNo", "Code"]


def normalize(value):
    return str(value or "").strip()


for source in API_SOURCES:
    print(f"\n===== {source} =====")

    try:
        rows = fetch_source(source)["records"]

        key_groups = defaultdict(list)
        full_rows = Counter()

        for row in rows:
            key = tuple(
                normalize(row.get(f)) for f in KEY_FIELDS
            )
            full_key = tuple(
                normalize(row.get(f)) for f in FIELDS
            )

            key_groups[key].append(full_key)
            full_rows[full_key] += 1

        repeated_keys = {
            key: values
            for key, values in key_groups.items()
            if len(values) > 1
        }

        exact_duplicate_groups = sum(
            count > 1 for count in full_rows.values()
        )

        exact_extra_rows = sum(
            count - 1
            for count in full_rows.values()
            if count > 1
        )

        repeated_with_differences = sum(
            len(set(values)) > 1
            for values in repeated_keys.values()
        )

        print("Total records:", len(rows))
        print("Repeated candidate-key groups:",
              len(repeated_keys))
        print("Exact duplicate groups:",
              exact_duplicate_groups)
        print("Extra identical rows:",
              exact_extra_rows)
        print("Candidate-key groups with differing rows:",
              repeated_with_differences)

        print("Database: NOT MODIFIED")

    except Exception as error:
        print("FAILED:", type(error).__name__)
