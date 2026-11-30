import argparse
import csv
import json
import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import ValidationError
from schema import OrderRequest

load_dotenv()

COSTS = {
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}

SYSTEM_PROMPT = (
    "Extract structured customer request data from the email. "
    "Only fill in `sku` if an exact SKU appears in the email; never invent one. "
    "If an email has multiple intents, put the main one in `intent` and the rest in `secondary_intents`."
)


def make_client():
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        sys.exit("Missing LLM_API_KEY")
    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    return OpenAI(api_key=api_key, base_url=base_url)


def extract_email(client, model, email_text, max_repairs=2):
    schema = OrderRequest.model_json_schema()
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": email_text},
    ]

    total_in = 0
    total_out = 0
    last_error = None
    last_raw = None

    for attempt in range(max_repairs + 1):
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "OrderRequest",
                    "schema": schema,
                },
            },
        )

        if resp.usage:
            total_in += resp.usage.prompt_tokens or 0
            total_out += resp.usage.completion_tokens or 0

        raw = resp.choices[0].message.content or ""
        last_raw = raw

        try:
            parsed = OrderRequest.model_validate_json(raw)
            return parsed, total_in, total_out, None
        except ValidationError as e:
            last_error = str(e)
            if attempt < max_repairs:
                messages.append({"role": "assistant", "content": raw})
                messages.append({
                    "role": "user",
                    "content": f"Your JSON failed validation with this error:\n{last_error}\nFix it and return valid JSON only.",
                })

    return None, total_in, total_out, {"error": last_error, "raw": last_raw}


def check_catalog_skus(results_path, catalog_path):
    if not Path(catalog_path).exists():
        return
    with open(catalog_path, encoding="utf-8") as f:
        valid_skus = {row["sku"].strip() for row in csv.DictReader(f)}

    total_skus = 0
    bad_skus = []

    with open(results_path, encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            for item in row["data"].get("line_items", []):
                sku = item.get("sku")
                if sku:
                    total_skus += 1
                    if sku not in valid_skus:
                        bad_skus.append((row["file"], sku))

    print(f"\nSKU check vs {catalog_path}: {total_skus} extracted, {len(bad_skus)} not in catalog")
    for fname, sku in bad_skus:
        print(f"  [INVALID SKU] {fname}: {sku}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--emails-dir", default="emails")
    p.add_argument("--catalog", default="catalog.csv")
    p.add_argument("--model", default=os.environ.get("LLM_MODEL", "openai/gpt-oss-20b"))
    p.add_argument("--out", default="results.jsonl")
    p.add_argument("--review", default="needs_review.jsonl")
    args = p.parse_args()

    client = make_client()
    files = sorted(Path(args.emails_dir).glob("*.txt"))
    if not files:
        sys.exit(f"No .txt files found in {args.emails_dir}")

    ok_count = 0
    review_count = 0
    sum_in = 0
    sum_out = 0

    with open(args.out, "w", encoding="utf-8") as f_ok, open(args.review, "w", encoding="utf-8") as f_rev:
        for path in files:
            text = path.read_text(encoding="utf-8")
            parsed, in_tok, out_tok, fail = extract_email(client, args.model, text)
            sum_in += in_tok
            sum_out += out_tok

            if parsed:
                ok_count += 1
                f_ok.write(json.dumps({
                    "file": path.name,
                    "model": args.model,
                    "in_tokens": in_tok,
                    "out_tokens": out_tok,
                    "data": parsed.model_dump(),
                }) + "\n")
                print(f"[OK] {path.name} -> {parsed.intent} (+{len(parsed.secondary_intents)} secondary, {len(parsed.line_items)} items)")
            else:
                review_count += 1
                f_rev.write(json.dumps({
                    "file": path.name,
                    "model": args.model,
                    "error": fail["error"],
                    "raw": fail["raw"],
                }) + "\n")
                print(f"[REVIEW] {path.name} -> validation failed after retries")

    in_rate, out_rate = COSTS.get(args.model, (0.50, 1.50))
    total_cost = (sum_in * in_rate + sum_out * out_rate) / 1_000_000
    print(f"\nDone: {ok_count}/{len(files)} validated, {review_count} sent to {args.review}")
    print(f"Tokens: {sum_in} in / {sum_out} out | Total est. cost: ${total_cost:.6f} (${total_cost/len(files):.6f}/email)")

    check_catalog_skus(args.out, args.catalog)


if __name__ == "__main__":
    main()