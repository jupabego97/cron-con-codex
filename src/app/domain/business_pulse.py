"""Small, typed aggregate shared by the interactive and nightly dashboards."""

from datetime import date
from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, Field


class PulseSales(BaseModel):
    currency_code: str
    net_sales: Decimal | None = None
    previous_net_sales: Decimal | None = None
    invoices: int | None = None
    average_ticket: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    cost_coverage_value_pct: Decimal | None = None


class PulseAttention(BaseModel):
    overdue_orders: int = Field(ge=0)
    overdue_repairs: int = Field(ge=0)
    stockouts: int = Field(ge=0)
    negative_stock: int = Field(ge=0)
    idle_stock: int = Field(ge=0)


class BusinessPulse(BaseModel):
    as_of_date: date
    generated_at: AwareDatetime
    data_at: AwareDatetime | None = None
    is_stale: bool = False
    period_from: date
    period_to: date
    previous_from: date
    previous_to: date
    sales: list[PulseSales]
    attention: PulseAttention
