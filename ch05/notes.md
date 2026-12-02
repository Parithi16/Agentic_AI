## Where is order MS-10422 right now?"
    The assistant returned not in the documents  because *Static Markdown policies and catalog.csv don't contain live operational data.*

## What is a 12% bulk discount on 340 units at ₹1,875 each?
     The assistant returned not in the documents beacuse **RAG is great at fetching text, not executing deterministic math** 


## Cancel that order
    To cancel an order, you must do so **before the order is shipped**:
- Standard orders can be cancelled free of charge while the status is Pending or Processing (i.e., before carrier pickup). Once the status changes to Shipped,     
  cancellation is no longer possible and the order must be handled under the Returns Policy. [08_order_cancellation_policy.md#2]  
- Custom‑fabricated or special orders may only be cancelled if production has not yet started—typically within 24 hours of purchase‑order confirmation. After 
  production begins, cancellation is not permitted. [08_order_cancellation_policy.md#3]  

These rules are governed by the Order Cancellation Policy effective January 1, 2025. [08_order_cancellation_policy.md#1]

It retrieves 08_order_cancellation_policy.md and explains how cancellations work instead of actually canceling anything. desk ask is stateless (it doesn't know what "that order" refers to), and RAG is read-only (it can't take actions or modify external systems).