"""The invoice as extracted from a document, and the findings the rules produce."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class Line(BaseModel):
    description: str
    hsn: str = Field(description="HSN/SAC code as printed")
    qty: Decimal
    unit: str | None = None
    rate: Decimal = Field(description="Unit price before tax")
    taxable_value: Decimal
    gst_rate: Decimal = Field(description="GST rate in percent, e.g. 18")
    cgst: Decimal = Decimal("0")
    sgst: Decimal = Decimal("0")
    igst: Decimal = Decimal("0")


class Invoice(BaseModel):
    vendor_name: str
    vendor_gstin: str
    buyer_gstin: str
    invoice_no: str
    invoice_date: date
    po_no: str | None = Field(description="Purchase order number quoted, or null if none")
    place_of_supply: str | None = Field(
        default=None, description="State code (2 digits) of the place of supply, if printed")
    lines: list[Line]
    taxable_total: Decimal
    cgst_total: Decimal = Decimal("0")
    sgst_total: Decimal = Decimal("0")
    igst_total: Decimal = Decimal("0")
    grand_total: Decimal


Severity = Literal["error", "warning", "info"]


class Finding(BaseModel):
    code: str
    severity: Severity
    field: str
    expected: str | None = None
    actual: str | None = None
    clause: str = Field(description="Policy clause that applies, e.g. AP-3.3")
