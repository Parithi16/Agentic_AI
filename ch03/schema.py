from typing import Literal, Optional
from pydantic import BaseModel, Field

Intent = Literal["order", "status", "complaint", "return", "other"]
Urgency = Literal["low", "normal", "high"]


class LineItem(BaseModel):
    sku: Optional[str] = Field(None, description="Exact SKU like MS-VLV-0200 if present in email, else null")
    description: Optional[str] = Field(None, description="Product description in words if no SKU or for clarity")
    quantity: Optional[int] = Field(None, ge=1)
    unit: Optional[str] = Field(None, description="e.g. units, pairs, boxes, lengths")


class OrderRequest(BaseModel):
    customer: str = Field(..., description="Customer name or company")
    intent: Intent = Field(..., description="Primary intent of the email")
    secondary_intents: list[Intent] = Field(
        default_factory=list,
        description="Additional intents if the email has multiple requests",
    )
    line_items: list[LineItem] = Field(default_factory=list)
    requested_date: Optional[str] = Field(None, description="Requested delivery/action date if mentioned")
    urgency: Urgency = "normal"
    confidence: float = Field(..., ge=0.0, le=1.0)