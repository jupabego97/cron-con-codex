from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from app.domain.business_pulse import BusinessPulse, PulseAttention, PulseSales
from app.services.analytics_queries import AnalyticsFilters, AnalyticsQueryService
from app.services.operations_health import OperationsHealthService


def comparison_periods(as_of: date) -> tuple[AnalyticsFilters, AnalyticsFilters]:
    """Compare closed days of the current month with the same prior cutoff."""
    last = as_of - timedelta(days=1)
    first = last.replace(day=1)
    previous_month = first - timedelta(days=1)
    previous_last = previous_month.replace(
        day=min(last.day, monthrange(previous_month.year, previous_month.month)[1])
    )
    return (
        AnalyticsFilters(first, last, metric_scope="commercial"),
        AnalyticsFilters(previous_last.replace(day=1), previous_last, metric_scope="commercial"),
    )


def build_pulse(*, session: Session, tenant_id: UUID, as_of: date) -> BusinessPulse:
    current, previous = comparison_periods(as_of)
    analytics = AnalyticsQueryService(session=session, tenant_id=tenant_id)
    status = analytics.refresh_status()
    current_sales = {row["currency_code"]: row for row in analytics.period_sales(current)}
    previous_sales = {row["currency_code"]: row for row in analytics.period_sales(previous)}
    attention = analytics.inventory_attention(current, as_of=as_of)
    stock_counts = {row["kind"]: row["total_rows"] for row in attention}
    tasks = OperationsHealthService(session=session, tenant_id=tenant_id).today(
        as_of=as_of, include_status=False, include_products=False
    )

    def count(key: str) -> int:
        return tasks[key][0]["total_rows"] if tasks[key] else 0

    def sales(currency: str) -> PulseSales:
        row = current_sales.get(currency, {})
        return PulseSales(
            currency_code=currency,
            net_sales=row.get("net_sales"),
            previous_net_sales=previous_sales.get(currency, {}).get("net_sales"),
            invoices=row.get("invoice_documents"),
            average_ticket=row.get("average_ticket"),
            gross_margin_pct=row.get("gross_margin_pct"),
            cost_coverage_value_pct=row.get("cost_coverage_value_pct"),
        )

    return BusinessPulse(
        as_of_date=as_of,
        generated_at=datetime.now(UTC),
        data_at=status.get("finished_at"),
        is_stale=status["is_stale"],
        period_from=current.from_date,
        period_to=current.to_date,
        previous_from=previous.from_date,
        previous_to=previous.to_date,
        sales=[sales(c) for c in sorted(current_sales.keys() | previous_sales.keys())],
        attention=PulseAttention(
            overdue_orders=count("overdue_orders"),
            overdue_repairs=count("overdue_repairs"),
            stockouts=stock_counts.get("stockout", 0),
            negative_stock=stock_counts.get("negative", 0),
            idle_stock=stock_counts.get("idle", 0),
        ),
    )
