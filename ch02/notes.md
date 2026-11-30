# Challenge Notes

## Extracting order lines from 5 customer emails

I grabbed five emails from `D:/emails` (`email_001.txt`, `email_002.txt`, `email_003.txt`, `email_005.txt`, `email_020.txt`) and ran the same extraction prompt three times at `temperature=1`. After stripping out the markdown code fences, all three parsed cleanly with `json.loads()`.

### Run 1
Exit code 0 — loaded as a Python `list` with 8 items.

[
  {
    "email_file": "email_002.txt",
    "order_id": null,
    "description": "2-inch 316 stainless ball valve, 1000 PSI full port",
    "sku": null,
    "quantity": 12
  },
  {
    "email_file": "email_002.txt",
    "order_id": null,
    "description": "heavy-duty 316SS 90-degree elbow",
    "sku": null,
    "quantity": 4
  },
  {
    "email_file": "email_003.txt",
    "order_id": "88412",
    "description": null,
    "sku": "MS-VLV-0200",
    "quantity": 15
  },
  {
    "email_file": "email_003.txt",
    "order_id": "88412",
    "description": null,
    "sku": "MS-SNS-0102",
    "quantity": 4
  },
  {
    "email_file": "email_005.txt",
    "order_id": null,
    "description": "cast iron centrifugal pump, 2–3 HP",
    "sku": null,
    "quantity": 1
  },
  {
    "email_file": "email_005.txt",
    "order_id": null,
    "description": "viton o-ring kit for 2 inch flange",
    "sku": null,
    "quantity": null
  },
  {
    "email_file": "email_020.txt",
    "order_id": null,
    "description": "acid-resistant neoprene gloves, pair, Size L",
    "sku": null,
    "quantity": 10
  },
  {
    "email_file": "email_020.txt",
    "order_id": null,
    "description": "gravity-fed emergency eyewash station",
    "sku": null,
    "quantity": 1
  }
]

### Run 2
Exit code 0 — loaded as a Python `list` with 8 items.

[
  {
    "email_file": "email_002.txt",
    "order_id": null,
    "description": "2 inch stainless ball valve 316 1000 PSI full port",
    "sku": null,
    "quantity": 12
  },
  {
    "email_file": "email_002.txt",
    "order_id": null,
    "description": "heavy-duty 316SS 90-degree elbows",
    "sku": null,
    "quantity": 4
  },
  {
    "email_file": "email_003.txt",
    "order_id": "88412",
    "description": "MS-VLV-0200",
    "sku": "MS-VLV-0200",
    "quantity": 15
  },
  {
    "email_file": "email_003.txt",
    "order_id": "88412",
    "description": "MS-SNS-0102",
    "sku": "MS-SNS-0102",
    "quantity": 4
  },
  {
    "email_file": "email_005.txt",
    "order_id": null,
    "description": "cast iron centrifugal pump 2-3 HP",
    "sku": null,
    "quantity": null
  },
  {
    "email_file": "email_005.txt",
    "order_id": null,
    "description": "viton o-ring kits for 2 inch flanges",
    "sku": null,
    "quantity": null
  },
  {
    "email_file": "email_020.txt",
    "order_id": null,
    "description": "10 pairs of acid-resistant neoprene gloves (Size L)",
    "sku": null,
    "quantity": 10
  },
  {
    "email_file": "email_020.txt",
    "order_id": null,
    "description": "gravity-fed emergency eyewash station",
    "sku": null,
    "quantity": 1
  }
]

### Run 3
Exit code 0 — loaded as a Python `list` with 8 items.

[
  {
    "email_file": "email_002.txt",
    "order_id": null,
    "description": "2-inch 316 stainless ball valve (1000 PSI full port)",
    "sku": null,
    "quantity": 12
  },
  {
    "email_file": "email_002.txt",
    "order_id": null,
    "description": "heavy-duty 316SS 90-degree elbow",
    "sku": null,
    "quantity": 4
  },
  {
    "email_file": "email_003.txt",
    "order_id": "88412",
    "description": null,
    "sku": "MS-VLV-0200",
    "quantity": 15
  },
  {
    "email_file": "email_003.txt",
    "order_id": "88412",
    "description": null,
    "sku": "MS-SNS-0102",
    "quantity": 4
  },
  {
    "email_file": "email_005.txt",
    "order_id": null,
    "description": "cast iron centrifugal pump 2-3 HP",
    "sku": null,
    "quantity": 1
  },
  {
    "email_file": "email_005.txt",
    "order_id": null,
    "description": "viton o-ring kit for 2 inch flange",
    "sku": null,
    "quantity": 1
  },
  {
    "email_file": "email_020.txt",
    "order_id": null,
    "description": "10 pairs acid-resistant neoprene gloves (Size L)",
    "sku": null,
    "quantity": 10
  },
  {
    "email_file": "email_020.txt",
    "order_id": null,
    "description": "gravity-fed emergency eyewash station",
    "sku": null,
    "quantity": 1
  }
]

## What differed across the 3 runs

The overall structure actually held up well—every run gave me a JSON array of 8 dicts with the exact same keys (`email_file`, `order_id`, `description`, `sku`, `quantity`).

Where it drifted was in the values themselves:
- **email_003.txt:** Run 2 copied the SKU into `description`, while Runs 1 and 3 left `description` as `null`.
- **email_005.txt (O-rings):** Runs 1 and 2 left `quantity` as `null`, but Run 3 guessed `1`.
- **email_005.txt (pump):** Runs 1 and 3 returned `1`, while Run 2 returned `null`.
- **Wording:** Descriptions shifted slightly every time (punctuation, singular vs. plural, whether `"10 pairs"` stayed inside the description).

So even when the JSON parses fine, you can't rely on free-form prompting for consistent field values.

## 40-turn memory test

Tested long-session recall in `desk chat` using `openai/gpt-oss-20b`. I dropped the code `CHALLENGE9-ORCHID-742` on turn 2, chatted for 40 turns, and then asked Desk to repeat it back.

- Completed all 41 turns without errors.
- It remembered `CHALLENGE9-ORCHID-742` accurately.
- Saved the session to `sessions/challenge9_memory.json` (can reload it anytime with `/load challenge9_memory`).