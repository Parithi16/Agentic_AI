## Searching for "MS-VLV-0200"
    not in the documentsdesk ask "MS-VLV-0200" --debug

## desk ask "What is the bulk discount rate or shipping tier table for orders over $10,000?" --debug
    **Shipping tier for orders over $5,000**

    | Order Subtotal | Weight Limit | Service Level | Estimated Transit | Flat Rate |
    |----------------|--------------|---------------|-------------------|-----------|
    | **$5,000+** | Unlimited | Priority LTL / Dedicated | 1–3 Business Days | **Free** | [04_shipping_and_freight.md#1]  

    *Bulk discount rates are based on single‑SKU quantity tiers (see §1 of the Bulk Pricing document) and are not tied to the order subtotal.*

    [in: 1047 | out: 405 | 1.15s | ~$0.000200]

## Topic where two policy documents disagree:
    ### desk ask "What is the exact return window and restocking fee?" --debug
    1. The current policy (2026 revision) states that standard catalog items may be returned within **45 calendar days** of delivery【02_returns_policy_2026.md#1】. Non‑defective returns are subject to a **10 % restocking fee**【02_returns_policy_2026.md#1】, but this fee is **waived completely** for defective or mis‑shipped items and for standard returns whose total value is under **$500.00**【02_returns_policy_2026.md#1】.

    ### desk ask "What is the cutoff time for same-day shipping?" --debug
    2. The cutoff time for same‑day shipping is **2:00 PM CST** for in‑stock items. [04_shipping_and_freight.md#1]


## Vague follow-up in chat:
    you> What is Meridian's return policy for standard orders?
    desk> I’m sorry, but I don’t have the details of Meridian’s return policy for standard orders. For accurate information, please contact our customer support team at 1‑800‑MERIDIAN or visit the “Return Policy” section on our website.
    [turn: in 145 / out 234 | total: in 145 / out 234 | 0.99s]

    you> what about for bulk?
    desk> I don’t have the bulk‑order return policy on hand. Please reach out to our customer support at 1‑800‑MERIDIAN or check the “Bulk Return Policy” page on our website for the exact terms.
    [turn: in 211 / out 101 | total: in 356 / out 335 | 0.63s]


## Reviews:
    1. desk chat isn't wired to RAG yet. Only desk ask calls retrieve(). Because run_chat() never queries ChromaDB, it had no policy chunks in context on Turn 1 or Turn 2.

    2. It still hallucinated while refusing. Even with your "if you don't know, say so" prompt, the model invented a fake phone number (1-800-MERIDIAN) and a "Bulk Return Policy" webpage.
