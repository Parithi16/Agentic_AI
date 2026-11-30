import argparse
import json

def norm(s):
    return (s or "").strip().lower()

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--results", default="results.jsonl")
    p.add_argument("--labels", default="labels.json")
    args = p.parse_args()

    labels = json.loads(open(args.labels, encoding="utf-8").read())
    preds = {}
    with open(args.results, encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            preds[row["file"]] = row["data"]

    scores = {"customer": 0, "intent": 0, "secondary_intents": 0, "urgency": 0, "item_count": 0}
    total = len(labels)

    for fname, truth in labels.items():
        pred = preds.get(fname)
        if not pred:
            print(f"[MISSING] {fname} (in needs_review?)")
            continue

        # customer: match if truth name appears in predicted customer string
        if norm(truth["customer"]) in norm(pred.get("customer")):
            scores["customer"] += 1

        if pred.get("intent") == truth["intent"]:
            scores["intent"] += 1

        if set(pred.get("secondary_intents", [])) == set(truth["secondary_intents"]):
            scores["secondary_intents"] += 1

        if pred.get("urgency") == truth["urgency"]:
            scores["urgency"] += 1

        if len(pred.get("line_items", [])) == truth["item_count"]:
            scores["item_count"] += 1

    print(f"Field-level accuracy across {total} labeled emails ({args.results}):")
    for field, hits in scores.items():
        print(f"  {field:<20} {hits:2d}/{total} ({hits / total * 100:5.1f}%)")

if __name__ == "__main__":
    main()