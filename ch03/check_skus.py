import argparse
import csv
import json
import re
from pathlib import Path

SKU_PATTERN = re.compile(r"\bMS-[A-Z]{3}-\d{4}\b")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--results", default="results_small.jsonl")
    p.add_argument("--emails-dir", default="D:/emails")
    p.add_argument("--catalog", default="D:/catalog.csv")
    args = p.parse_args()

    # 1. Load valid SKUs from catalog.csv
    with open(args.catalog, "r", encoding="utf-8", newline="") as f:
        valid_skus = {row["sku"].strip() for row in csv.DictReader(f)}

    word_only_emails = []
    total_filled_skus = 0
    invalid_skus = []

    # 2. Scan extracted results
    with open(args.results, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            fname = row["file"]
            items = row["data"].get("line_items", [])
            if not items:
                continue

            email_text = (Path(args.emails_dir) / fname).read_text(encoding="utf-8")
            has_sku_in_email = bool(SKU_PATTERN.search(email_text))

            if not has_sku_in_email:
                word_only_emails.append((fname, items))

            for item in items:
                sku = item.get("sku")
                if sku:
                    total_filled_skus += 1
                    if sku not in valid_skus:
                        invalid_skus.append((fname, sku, item.get("description")))

    # 3. Print report
    print(f"=== Emails describing products in words ({len(word_only_emails)}) ===")
    for fname, items in word_only_emails:
        print(f"  {fname}:")
        for it in items:
            print(f"    - desc={it.get('description')!r} | model_sku={it.get('sku')!r}")

    print(f"\n=== SKU Check against {args.catalog} ===")
    print(f"Total SKUs filled in by model : {total_filled_skus}")
    print(f"SKUs NOT found in catalog.csv : {len(invalid_skus)}")
    for fname, sku, desc in invalid_skus:
        print(f"  [DOES NOT EXIST] {fname}: sku={sku!r} (desc={desc!r})")


if __name__ == "__main__":
    main()