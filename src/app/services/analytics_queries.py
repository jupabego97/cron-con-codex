# ruff: noqa: E501
"""Read-only query service for the tenant-scoped analytics data mart."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.business_time import nightly_data_is_stale

BUSINESS_TIMEZONE = "America/Bogota"
BUSINESS_OPEN_HOUR = 10
BUSINESS_CLOSE_HOUR = 20


@dataclass(frozen=True)
class AnalyticsFilters:
    from_date: date
    to_date: date
    currency: str | None = None
    product_key: int | None = None
    seller_key: int | None = None
    warehouse_key: int | None = None
    document_status: str | None = None
    family: str | None = None
    provider_key: int | None = None
    metric_scope: str = "audit"

    @classmethod
    def default(cls) -> "AnalyticsFilters":
        today = datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()
        return cls(from_date=today - timedelta(days=29), to_date=today)

    def previous_period(self) -> "AnalyticsFilters":
        days = (self.to_date - self.from_date).days + 1
        previous_to = self.from_date - timedelta(days=1)
        return replace(self, from_date=previous_to - timedelta(days=days - 1), to_date=previous_to)


class AnalyticsQueryService:
    def product_sales_page(self, filters: AnalyticsFilters, *, offset: int = 0, limit: int = 50) -> dict:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        rows = self._rows(f"""SELECT f.product_key,COALESCE(p.name,'Sin producto') product,
          p.family_name,f.currency_code,sum(f.quantity) units,sum(f.net_sales_amount) net_sales,
          sum(f.margin_amount) FILTER(WHERE f.cost_status IN ('costed','estimated')) margin,
          count(DISTINCT f.document_alegra_id) FILTER(WHERE f.document_type='invoice') invoices,
          COALESCE(sum(abs(f.net_sales_amount)) FILTER(WHERE f.cost_status IN ('costed','estimated')),0)
            /NULLIF(sum(abs(f.net_sales_amount)),0)*100 cost_coverage_value_pct,
          count(*) OVER() total_rows
          FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key
          LEFT JOIN dim_product p ON p.tenant_id=f.tenant_id AND p.key=f.product_key
          WHERE {where} GROUP BY f.product_key,p.name,p.family_name,f.currency_code
          ORDER BY net_sales DESC,f.product_key NULLS LAST,f.currency_code
          LIMIT :page_limit OFFSET :page_offset""",
          {**params, "page_limit": limit, "page_offset": offset})
        total = rows[0]["total_rows"] if rows else 0
        return {"items": rows, "pagination": {"offset": offset, "limit": limit,
                "total": total, "has_more": offset+len(rows)<total}}

    def __init__(
        self,
        *,
        session: Session,
        tenant_id: UUID,
        monthly_sales_target_cop: Decimal | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._monthly_sales_target_cop = monthly_sales_target_cop

    def filters(self) -> dict[str, Any]:
        return {
            "date_range": self._one(
                """
                WITH snapshot_edges AS (
                    -- Snapshot date keys are projected from captured_at. Only
                    -- the two indexed time edges can affect the date bounds.
                    (SELECT date_key FROM fact_inventory_snapshot
                     WHERE tenant_id=:tenant_id ORDER BY captured_at ASC LIMIT 1)
                    UNION ALL
                    (SELECT date_key FROM fact_inventory_snapshot
                     WHERE tenant_id=:tenant_id ORDER BY captured_at DESC LIMIT 1)
                ), used_dates AS (
                    SELECT date_key FROM fact_sales_line
                    WHERE tenant_id = :tenant_id AND is_deleted = false
                    UNION
                    SELECT date_key FROM fact_purchase_line
                    WHERE tenant_id = :tenant_id AND is_deleted = false
                    UNION
                    SELECT date_key FROM fact_payment
                    WHERE tenant_id = :tenant_id AND is_deleted = false
                    UNION
                    SELECT date_key FROM fact_inventory_movement
                    WHERE tenant_id = :tenant_id AND is_deleted = false
                    UNION
                    SELECT date_key FROM snapshot_edges
                )
                SELECT min(d.calendar_date) AS min_date, max(d.calendar_date) AS max_date
                FROM dim_date d JOIN used_dates u ON u.date_key = d.date_key
                """
            ),
            "currencies": self._rows(
                """
                SELECT DISTINCT currency_code AS value FROM (
                  SELECT currency_code FROM fact_sales_line WHERE tenant_id = :tenant_id AND is_deleted = false
                  UNION SELECT currency_code FROM fact_purchase_line WHERE tenant_id = :tenant_id AND is_deleted = false
                  UNION SELECT currency_code FROM fact_payment WHERE tenant_id = :tenant_id AND is_deleted = false
                ) currencies WHERE currency_code IS NOT NULL ORDER BY value
                """
            ),
            "products": self._rows(
                """
                SELECT key AS value, name AS label, reference
                FROM dim_product WHERE tenant_id = :tenant_id AND is_deleted = false
                ORDER BY name LIMIT 500
                """
            ),
            "sellers": self._dimension_options("dim_seller"),
            "warehouses": self._dimension_options("dim_warehouse"),
            "families": self._rows(
                """
                SELECT DISTINCT family_name AS value, family_name AS label
                FROM dim_product
                WHERE tenant_id = :tenant_id AND is_deleted = false
                  AND family_name IS NOT NULL
                ORDER BY label
                """
            ),
            "suppliers": self._rows(
                """
                SELECT DISTINCT c.key AS value, c.name AS label
                FROM fact_purchase_line f
                JOIN dim_contact c ON c.key = f.provider_key
                WHERE f.tenant_id = :tenant_id AND f.is_deleted = false
                  AND c.is_deleted = false
                ORDER BY label
                """
            ),
            "document_statuses": self._rows(
                """
                SELECT DISTINCT document_status AS value FROM fact_sales_line
                WHERE tenant_id = :tenant_id AND is_deleted = false AND document_status IS NOT NULL
                ORDER BY value
                """
            ),
        }

    def overview(self, filters: AnalyticsFilters) -> dict[str, Any]:
        current = self._sales_metrics(filters)
        previous = self._sales_metrics(filters.previous_period())
        return {
            "current": current,
            "previous": previous,
            "series": self._sales_series(filters),
        }

    def period_sales(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        return self._sales_metrics(filters)

    def inventory_attention(
        self, filters: AnalyticsFilters, *, as_of: date, kind: str | None = None,
        search: str = "", offset: int = 0, limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Rank review candidates using the latest snapshot and 90 completed days."""
        clauses = ["f.product_key IS NOT NULL"]
        params: dict[str, Any] = {"first": as_of - timedelta(days=90), "as_of": as_of}
        for column, value in (
            ("product_key", filters.product_key),
            ("warehouse_key", filters.warehouse_key),
        ):
            if value is not None:
                clauses.append(f"f.{column} = :{column}")
                params[column] = value
        if filters.family is not None:
            clauses.append("COALESCE(p.family_name,'SIN FAMILIA')=:family")
            params["family"] = filters.family
        term = search.strip()
        if term:
            clauses.append("(p.name ILIKE :term ESCAPE '!' OR p.reference ILIKE :term ESCAPE '!')")
            params["term"] = "%" + term.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        kind_scope = ""
        if kind is not None:
            kind_scope = "AND kind=:kind"
            params["kind"] = kind
        params.update({"offset": offset, "end_rank": offset + limit})
        sale_scope = "AND s.warehouse_key=:warehouse_key" if filters.warehouse_key else ""
        return self._rows(
            f"""
            WITH run AS (
                SELECT r.id FROM inventory_snapshot_runs r
                WHERE r.tenant_id=:tenant_id AND r.status='succeeded'
                  AND EXISTS (SELECT 1 FROM fact_inventory_snapshot f
                              WHERE f.tenant_id=r.tenant_id AND f.snapshot_run_id=r.id)
                ORDER BY r.finished_at DESC LIMIT 1
            ), stock AS (
                SELECT f.product_key, p.name, p.reference, sum(f.quantity_on_hand) AS quantity,
                       sum(f.inventory_value) AS inventory_value, b.introduced_on,
                       COALESCE(b.lifecycle,'active') AS lifecycle
                FROM fact_inventory_snapshot f
                JOIN dim_product p ON p.key=f.product_key AND p.tenant_id=f.tenant_id
                LEFT JOIN product_business_profiles b
                  ON b.tenant_id=f.tenant_id AND b.product_key=p.key
                WHERE f.tenant_id=:tenant_id AND f.snapshot_run_id=(SELECT id FROM run)
                  AND NOT p.is_deleted AND {" AND ".join(clauses)}
                GROUP BY f.product_key,p.name,p.reference,b.introduced_on,b.lifecycle
            ), demand AS (
                SELECT s.product_key, sum(s.quantity) AS units_90d,
                       count(*) FILTER (WHERE s.document_type='invoice' AND s.quantity>0) AS sales_lines
                FROM fact_sales_line s JOIN dim_date d ON d.date_key=s.date_key
                JOIN stock ON stock.product_key=s.product_key
                WHERE s.tenant_id=:tenant_id AND NOT s.is_deleted
                  AND s.document_status IN ('open','closed')
                  AND d.calendar_date>=:first AND d.calendar_date<:as_of {sale_scope}
                GROUP BY s.product_key
            ), flagged AS (
                SELECT stock.*, COALESCE(demand.units_90d,0) AS units_90d,
                       CASE WHEN quantity<0 THEN 'negative'
                         WHEN lifecycle='active' AND quantity=0 AND demand.units_90d>0 THEN 'stockout'
                         WHEN quantity>0 AND COALESCE(demand.sales_lines,0)=0
                              AND (introduced_on IS NULL OR introduced_on<=:first) THEN 'idle'
                       END AS kind
                FROM stock LEFT JOIN demand USING (product_key)
            ), ranked AS (
                SELECT *, count(*) OVER (PARTITION BY kind) AS total_rows,
                       sum(inventory_value) OVER (PARTITION BY kind) AS total_value,
                       row_number() OVER (PARTITION BY kind ORDER BY
                           CASE WHEN kind='idle' THEN inventory_value END DESC NULLS LAST,
                           CASE WHEN kind='stockout' THEN units_90d END DESC NULLS LAST,
                           quantity, product_key) AS rank
                FROM flagged WHERE kind IS NOT NULL {kind_scope}
            )
            SELECT * FROM ranked WHERE rank>:offset AND rank<=:end_rank ORDER BY kind,rank
            """,
            params,
        )

    def inventory_attention_page(
        self, filters: AnalyticsFilters, *, kind: str, search: str, offset: int, limit: int
    ) -> dict[str, Any]:
        today = datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()
        options = {"as_of": today, "kind": kind, "search": search, "limit": limit}
        items = self.inventory_attention(filters, offset=offset, **options)
        if offset and not items:
            # The latest capture can remove rows while someone is paging.
            offset = 0
            items = self.inventory_attention(filters, offset=0, **options)
        return {
            "items": items,
            "total": items[0]["total_rows"] if items else 0,
            "offset": offset,
            "limit": limit,
        }

    def sales(self, filters: AnalyticsFilters) -> dict[str, Any]:
        return {
            "summary": self._sales_metrics(filters),
            "series": self._sales_series(filters),
            "by_hour": self._sales_by_hour(filters),
            "by_weekday": self._sales_by_weekday(filters),
            "by_weekday_hour": self._sales_by_weekday_hour(filters),
            "time_coverage": self._sales_time_coverage(filters),
            "by_product": self._sales_breakdown(filters, "product"),
            "by_seller": self._sales_breakdown(filters, "seller"),
            "by_warehouse": self._sales_breakdown(filters, "warehouse"),
            "by_customer": self._sales_breakdown(filters, "customer"),
            "by_status": self._sales_breakdown(filters, "status"),
            "by_family_detail": self._sales_detail(
                filters,
                joins="LEFT JOIN dim_product p ON p.key = f.product_key",
                dimension_select="COALESCE(p.family_name, 'SIN FAMILIA') AS family",
                group_by="COALESCE(p.family_name, 'SIN FAMILIA')",
            ),
            "catalog_supplier_detail": self._sales_detail(
                filters,
                joins="LEFT JOIN dim_product p ON p.key = f.product_key",
                dimension_select="COALESCE(NULLIF(p.preferred_supplier_name, ''), 'SIN PROVEEDOR') AS supplier",
                group_by="COALESCE(NULLIF(p.preferred_supplier_name, ''), 'SIN PROVEEDOR')",
            ),
            "modal_supplier_detail": self._sales_modal_supplier_detail(filters),
            "cost_supplier_detail": self._sales_cost_supplier_detail(filters),
            "product_detail": self._sales_detail(
                filters,
                joins="LEFT JOIN dim_product p ON p.key = f.product_key",
                dimension_select="COALESCE(p.name, 'Sin producto') AS product, "
                "p.key AS product_key, p.reference, COALESCE(p.family_name, 'SIN FAMILIA') AS family",
                group_by="p.key, p.name, p.reference, COALESCE(p.family_name, 'SIN FAMILIA')",
            ),
            "seller_detail": self._sales_detail(
                filters,
                joins="LEFT JOIN dim_seller s ON s.key = f.seller_key",
                dimension_select="COALESCE(s.name, 'Sin vendedor') AS seller",
                group_by="COALESCE(s.name, 'Sin vendedor')",
            ),
            "customer_detail": self._sales_detail(
                filters,
                joins="LEFT JOIN dim_contact c ON c.key = f.contact_key",
                dimension_select="COALESCE(c.name, 'Sin cliente') AS customer",
                group_by="COALESCE(c.name, 'Sin cliente')",
            ),
            "status_detail": self._sales_detail(
                filters,
                joins="",
                dimension_select="COALESCE(f.document_status, 'Sin estado') AS status",
                group_by="COALESCE(f.document_status, 'Sin estado')",
            ),
        }

    def _sales_detail(
        self,
        filters: AnalyticsFilters,
        *,
        joins: str,
        dimension_select: str,
        group_by: str,
    ) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        currency = "COALESCE(f.currency_code, 'COP')"
        return self._rows(
            f"""
            WITH aggregated AS (
              SELECT {dimension_select}, {currency} AS currency_code,
                     COALESCE(sum(f.net_sales_amount), 0) AS net_sales,
                     COALESCE(sum(f.quantity), 0) AS units,
                     count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice') AS invoice_documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='credit_note') AS credit_note_documents,
                     COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'invoice'), 0) AS invoice_sales,
                     abs(COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'credit_note'), 0)) AS credit_note_amount,
                     sum(f.cogs_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS cogs,
                     sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS gross_margin,
                     COALESCE(sum(f.net_sales_amount) / NULLIF(sum(f.quantity), 0), 0) AS average_unit_sale,
                     COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')), 0) AS costed_sales,
                     count(*) AS total_lines,
                     count(*) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS costed_lines,
                     count(*) FILTER (WHERE f.cost_status = 'unavailable') AS unavailable_cost_lines,
                     count(DISTINCT f.product_key) AS product_count,
                     max(d.calendar_date) AS last_sale_date
              FROM fact_sales_line f
              JOIN dim_date d ON d.date_key = f.date_key
              {joins}
              WHERE {where}
              GROUP BY {group_by}, {currency}
            )
            SELECT aggregated.*,
                   gross_margin / NULLIF(costed_sales, 0) * 100 AS gross_margin_pct,
                   COALESCE(costed_lines::numeric / NULLIF(total_lines, 0) * 100, 0) AS cost_coverage_pct,
                   COALESCE(net_sales / NULLIF(sum(net_sales) OVER (PARTITION BY currency_code), 0) * 100, 0) AS share_pct
            FROM aggregated
            ORDER BY net_sales DESC
            LIMIT 200
            """,
            params,
        )

    def _sales_modal_supplier_detail(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        """Group sales by each product's historical modal purchase supplier.

        The mode is calculated from purchase-line frequency in the mart. The
        confidence shown at supplier level is the absolute-sales-weighted
        average confidence across the products assigned to that supplier.
        """
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            WITH aggregated AS (
              SELECT COALESCE(c.name, 'SIN HISTORIAL DE PROVEEDOR') AS supplier,
                     COALESCE(f.currency_code, 'COP') AS currency_code,
                     COALESCE(sum(f.net_sales_amount), 0) AS net_sales,
                     COALESCE(sum(f.quantity), 0) AS units,
                     count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice') AS invoice_documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='credit_note') AS credit_note_documents,
                     COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'invoice'), 0) AS invoice_sales,
                     abs(COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'credit_note'), 0)) AS credit_note_amount,
                     sum(f.cogs_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS cogs,
                     sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS gross_margin,
                     COALESCE(sum(f.net_sales_amount) / NULLIF(sum(f.quantity), 0), 0) AS average_unit_sale,
                     COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')), 0) AS costed_sales,
                     count(*) AS total_lines,
                     count(*) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS costed_lines,
                     count(*) FILTER (WHERE f.cost_status = 'unavailable') AS unavailable_cost_lines,
                     count(DISTINCT f.product_key) AS product_count,
                     COALESCE(
                       sum(abs(f.net_sales_amount) * COALESCE(psm.confidence, 0)) /
                       NULLIF(sum(abs(f.net_sales_amount)), 0) * 100,
                       0
                     ) AS supplier_confidence_pct,
                     max(d.calendar_date) AS last_sale_date
              FROM fact_sales_line f
              JOIN dim_date d ON d.date_key = f.date_key
              LEFT JOIN product_supplier_modes psm
                ON psm.tenant_id = f.tenant_id
               AND psm.product_key = f.product_key
              LEFT JOIN dim_contact c ON c.key = psm.supplier_key
              WHERE {where}
              GROUP BY COALESCE(c.name, 'SIN HISTORIAL DE PROVEEDOR'),
                       COALESCE(f.currency_code, 'COP')
            )
            SELECT aggregated.*,
                   gross_margin / NULLIF(costed_sales, 0) * 100 AS gross_margin_pct,
                   COALESCE(costed_lines::numeric / NULLIF(total_lines, 0) * 100, 0) AS cost_coverage_pct,
                   COALESCE(net_sales / NULLIF(sum(net_sales) OVER (PARTITION BY currency_code), 0) * 100, 0) AS share_pct
            FROM aggregated
            ORDER BY net_sales DESC
            LIMIT 100
            """,
            params,
        )

    def _sales_cost_supplier_detail(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        """Attribute costed sales to the supplier that created each FIFO layer.

        Revenue is allocated proportionally to each cost allocation so the
        report can compare supplier-attributed sales with the corresponding
        COGS. Opening balances, unavailable cost, and credit-note return layers
        without a purchase-bill source remain explicitly unassigned.
        """
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            WITH latest_run AS (
              SELECT id
              FROM sales_cost_allocation_runs
              WHERE tenant_id = :tenant_id AND status LIKE 'succeeded%'
              ORDER BY finished_at DESC NULLS LAST, started_at DESC
              LIMIT 1
            ), allocated AS (
              SELECT a.document_type, a.document_alegra_id, a.line_number,
                     a.product_key, a.quantity_allocated, a.cost_amount,
                     COALESCE(f.currency_code, 'COP') AS currency_code,
                     f.net_sales_amount,
                     COALESCE(c.name, 'Sin proveedor/costo de apertura') AS supplier,
                     SUM(a.quantity_allocated) OVER (
                       PARTITION BY a.document_type, a.document_alegra_id, a.line_number
                     ) AS line_allocated_quantity
              FROM sales_cost_allocations a
              JOIN latest_run r ON r.id = a.run_id
              JOIN fact_sales_line f
                ON f.tenant_id = a.tenant_id
               AND f.document_type = a.document_type
               AND f.document_alegra_id = a.document_alegra_id
               AND f.line_number = a.line_number
               AND f.is_deleted = false
              JOIN dim_date d ON d.date_key = f.date_key
              LEFT JOIN inventory_cost_movements m ON m.id = a.source_movement_id
              LEFT JOIN fact_purchase_line purchase_source
                ON purchase_source.tenant_id = a.tenant_id
               AND purchase_source.document_alegra_id = m.source_id
               AND purchase_source.line_number = m.source_line_number
               AND purchase_source.is_deleted = false
              LEFT JOIN dim_contact c ON c.key = purchase_source.provider_key
              WHERE {where}
                AND a.tenant_id = :tenant_id
                AND a.cost_amount IS NOT NULL
                AND a.allocation_type <> 'unavailable'
            ), aggregated AS (
              SELECT supplier, currency_code,
                     COALESCE(sum(
                       net_sales_amount * quantity_allocated /
                       NULLIF(line_allocated_quantity, 0)
                     ), 0) AS attributed_net_sales,
                     COALESCE(sum(cost_amount), 0) AS cogs,
                     COALESCE(sum(quantity_allocated), 0) AS allocated_units,
                     count(DISTINCT (document_type, document_alegra_id)) AS documents,
                     count(DISTINCT product_key) AS products,
                     count(*) AS allocation_rows
              FROM allocated
              GROUP BY supplier, currency_code
            )
            SELECT aggregated.*,
                   attributed_net_sales - cogs AS gross_margin,
                   COALESCE(
                     (attributed_net_sales - cogs) /
                     NULLIF(attributed_net_sales, 0) * 100, 0
                   ) AS gross_margin_pct,
                   COALESCE(
                     attributed_net_sales /
                     NULLIF(sum(attributed_net_sales) OVER (PARTITION BY currency_code), 0) * 100,
                     0
                   ) AS share_pct
            FROM aggregated
            ORDER BY attributed_net_sales DESC
            LIMIT 100
            """,
            params,
        )

    def purchases(self, filters: AnalyticsFilters) -> dict[str, Any]:
        where, params = self._fact_where(
            filters, alias="f", allow_seller=False, allow_status=True, allow_provider=True
        )
        return {
            "summary": self._rows(
                f"""
                SELECT f.currency_code, COALESCE(sum(f.purchase_amount), 0) AS purchase_amount,
                       COALESCE(sum(f.quantity), 0) AS quantity,
                       count(DISTINCT f.document_alegra_id) AS documents
                FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} GROUP BY f.currency_code ORDER BY f.currency_code
                """,
                params,
            ),
            "series": self._rows(
                f"""
                SELECT date_trunc('month', d.calendar_date)::date AS period, f.currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS amount
                FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} GROUP BY period, f.currency_code ORDER BY period, f.currency_code
                """,
                params,
            ),
            "by_supplier": self._rows(
                f"""
                SELECT COALESCE(c.name, 'Sin proveedor') AS label, f.currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS amount
                FROM fact_purchase_line f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_contact c ON c.key = f.provider_key
                WHERE {where} GROUP BY label, f.currency_code ORDER BY amount DESC LIMIT 15
                """,
                params,
            ),
            "by_product": self._rows(
                f"""
                SELECT COALESCE(p.name, 'Sin producto') AS label, f.currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS amount
                FROM fact_purchase_line f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_product p ON p.key = f.product_key
                WHERE {where} GROUP BY label, f.currency_code ORDER BY amount DESC LIMIT 15
                """,
                params,
            ),
        }

    def suppliers(self, filters: AnalyticsFilters) -> dict[str, Any]:
        """Supplier scorecard over real purchase-bill providers."""
        where, params = self._fact_where(
            filters,
            alias="f",
            allow_seller=False,
            allow_status=True,
            allow_provider=True,
        )
        currency = "COALESCE(f.currency_code, 'COP')"
        return {
            "summary": self._rows(
                f"""
                SELECT {currency} AS currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS purchase_amount,
                       COALESCE(sum(f.quantity), 0) AS units,
                       count(DISTINCT f.document_alegra_id) AS documents,
                       count(DISTINCT f.provider_key) AS suppliers,
                       COALESCE(sum(f.purchase_amount) / NULLIF(count(DISTINCT f.document_alegra_id), 0), 0) AS average_purchase_ticket,
                       COALESCE(sum(f.purchase_amount) / NULLIF(sum(f.quantity), 0), 0) AS average_unit_cost
                FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where}
                GROUP BY {currency}
                ORDER BY currency_code
                """,
                params,
            ),
            "series": self._rows(
                f"""
                SELECT date_trunc('month', d.calendar_date)::date AS period,
                       {currency} AS currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS amount,
                       COALESCE(sum(f.quantity), 0) AS units
                FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where}
                GROUP BY period, {currency}
                ORDER BY period, currency_code
                """,
                params,
            ),
            "by_supplier": self._rows(
                f"""
                WITH filtered AS (
                  SELECT f.*, {currency} AS report_currency
                  FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
                  WHERE {where}
                ), totals AS (
                  SELECT report_currency, sum(purchase_amount) AS total_amount
                  FROM filtered GROUP BY report_currency
                )
                SELECT c.key AS supplier_key, COALESCE(c.name, 'Sin proveedor') AS supplier,
                       x.report_currency AS currency_code,
                       COALESCE(sum(x.purchase_amount), 0) AS purchase_amount,
                       COALESCE(sum(x.quantity), 0) AS units,
                       count(DISTINCT x.document_alegra_id) AS documents,
                       count(DISTINCT x.product_key) AS skus,
                       COALESCE(sum(x.purchase_amount) / NULLIF(count(DISTINCT x.document_alegra_id), 0), 0) AS average_purchase_ticket,
                       COALESCE(sum(x.purchase_amount) / NULLIF(sum(x.quantity), 0), 0) AS average_unit_cost,
                       COALESCE(sum(x.purchase_amount) / NULLIF(max(t.total_amount), 0) * 100, 0) AS share_pct,
                       min(d.calendar_date) AS first_purchase_date,
                       max(d.calendar_date) AS last_purchase_date
                FROM filtered x
                LEFT JOIN dim_contact c ON c.key = x.provider_key
                JOIN dim_date d ON d.date_key = x.date_key
                JOIN totals t ON t.report_currency = x.report_currency
                GROUP BY c.key, c.name, x.report_currency
                ORDER BY purchase_amount DESC
                LIMIT 100
                """,
                params,
            ),
            "by_family": self._rows(
                f"""
                SELECT COALESCE(p.family_name, 'SIN FAMILIA') AS family,
                       {currency} AS currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS purchase_amount,
                       COALESCE(sum(f.quantity), 0) AS units,
                       count(DISTINCT f.provider_key) AS suppliers,
                       count(DISTINCT f.product_key) AS skus
                FROM fact_purchase_line f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_product p ON p.key = f.product_key
                WHERE {where}
                GROUP BY family, {currency}
                ORDER BY purchase_amount DESC
                LIMIT 100
                """,
                params,
            ),
            "by_product_supplier": self._rows(
                f"""
                SELECT COALESCE(p.name, 'Sin producto') AS product,
                       COALESCE(p.family_name, 'SIN FAMILIA') AS family,
                       COALESCE(c.name, 'Sin proveedor') AS supplier,
                       p.key AS product_key,
                       p.reference,
                       {currency} AS currency_code,
                       COALESCE(sum(f.purchase_amount), 0) AS purchase_amount,
                       COALESCE(sum(f.quantity), 0) AS units,
                       COALESCE(sum(f.purchase_amount) / NULLIF(sum(f.quantity), 0), 0) AS average_unit_cost,
                       count(DISTINCT f.document_alegra_id) AS documents,
                       max(d.calendar_date) AS last_purchase_date
                FROM fact_purchase_line f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_product p ON p.key = f.product_key
                LEFT JOIN dim_contact c ON c.key = f.provider_key
                WHERE {where}
                GROUP BY product, family, supplier, p.key, p.reference, {currency}
                ORDER BY purchase_amount DESC
                LIMIT 200
                """,
                params,
            ),
            "supplier_last_costs": self.supplier_last_costs(filters) if filters.provider_key else [],
            "price_variations": self._rows(
                f"""
                SELECT COALESCE(p.name, 'Sin producto') AS product,
                       COALESCE(p.family_name, 'SIN FAMILIA') AS family,
                       COALESCE(c.name, 'Sin proveedor') AS supplier,
                       {currency} AS currency_code,
                       min(f.unit_cost) AS minimum_cost,
                       max(f.unit_cost) AS maximum_cost,
                       avg(f.unit_cost) AS average_unit_cost,
                       COALESCE((max(f.unit_cost) - min(f.unit_cost)) /
                         NULLIF(avg(f.unit_cost), 0) * 100, 0) AS cost_range_pct,
                       count(*) AS purchase_lines
                FROM fact_purchase_line f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_product p ON p.key = f.product_key
                LEFT JOIN dim_contact c ON c.key = f.provider_key
                WHERE {where} AND f.unit_cost IS NOT NULL AND f.unit_cost > 0
                GROUP BY product, family, supplier, {currency}
                HAVING count(*) >= 2
                ORDER BY cost_range_pct DESC
                LIMIT 100
                """,
                params,
            ),
        }

    def supplier_last_costs(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        """Compare the last two costed purchase documents, not lines or currencies."""
        where, params = self._fact_where(
            replace(filters, from_date=date(1, 1, 1)),
            alias="f", allow_seller=False, allow_status=True, allow_provider=True,
        )
        return self._rows(
            f"""
            WITH bills AS (
                SELECT f.product_key, f.currency_code, f.document_alegra_id, d.calendar_date,
                       sum(f.unit_cost*f.quantity) / NULLIF(sum(f.quantity),0) AS unit_cost
                FROM fact_purchase_line f JOIN dim_date d ON d.date_key=f.date_key
                WHERE {where} AND f.product_key IS NOT NULL AND f.quantity>0 AND f.unit_cost>0
                GROUP BY f.product_key,f.currency_code,f.document_alegra_id,d.calendar_date
            ), ranked AS (
                SELECT *, row_number() OVER (PARTITION BY product_key,currency_code
                    ORDER BY calendar_date DESC, document_alegra_id DESC) AS rank
                FROM bills
            )
            SELECT product_key, currency_code,
                   max(calendar_date) FILTER (WHERE rank=1) AS last_cost_date,
                   max(unit_cost) FILTER (WHERE rank=1) AS last_unit_cost,
                   max(calendar_date) FILTER (WHERE rank=2) AS previous_cost_date,
                   max(unit_cost) FILTER (WHERE rank=2) AS previous_unit_cost
            FROM ranked WHERE rank<=2 GROUP BY product_key,currency_code
            """,
            params,
        )

    def payments(self, filters: AnalyticsFilters) -> dict[str, Any]:
        where, params = self._fact_where(
            filters,
            alias="f",
            allow_seller=False,
            allow_status=False,
            allow_product=False,
            allow_warehouse=False,
            allow_family=False,
        )
        flow = """
                    COALESCE(sum(f.amount) FILTER (WHERE lower(f.payment_type) IN ('in','income')),0) AS receipts,
                    COALESCE(sum(f.amount) FILTER (WHERE lower(f.payment_type) IN ('out','expense','outcome')),0) AS outflows,
                    count(*) FILTER (WHERE lower(COALESCE(f.payment_type,'')) NOT IN
                      ('in','income','out','expense','outcome')) AS unclassified
        """
        return {
            "summary": self._rows(
                f"""
                SELECT f.currency_code, COALESCE(sum(f.amount), 0) AS amount, count(*) AS payments, {flow}
                FROM fact_payment f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} GROUP BY f.currency_code ORDER BY f.currency_code
                """,
                params,
            ),
            "series": self._rows(
                f"""
                SELECT date_trunc('month', d.calendar_date)::date AS period, f.currency_code,
                       COALESCE(sum(f.amount), 0) AS amount, {flow}
                FROM fact_payment f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} GROUP BY period, f.currency_code ORDER BY period, f.currency_code
                """,
                params,
            ),
            "by_type": self._rows(
                f"""
                SELECT COALESCE(f.payment_type, 'Sin tipo') AS label, f.currency_code,
                       COALESCE(sum(f.amount), 0) AS amount
                FROM fact_payment f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} GROUP BY label, f.currency_code ORDER BY amount DESC
                """,
                params,
            ),
            "by_contact": self._rows(
                f"""
                SELECT COALESCE(c.name, 'Sin contacto') AS label, f.currency_code,
                       COALESCE(sum(f.amount), 0) AS amount
                FROM fact_payment f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_contact c ON c.key = f.contact_key
                WHERE {where} GROUP BY label, f.currency_code ORDER BY amount DESC LIMIT 15
                """,
                params,
            ),
        }

    def inventory(self, filters: AnalyticsFilters) -> dict[str, Any]:
        where, params = self._fact_where(
            filters,
            alias="f",
            allow_seller=False,
            allow_status=False,
            allow_currency=False,
        )
        return {
            "snapshot": self._inventory_snapshot(filters),
            "attention": self.inventory_attention(
                filters, as_of=datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()
            ),
            "summary": self._rows(
                f"""
                SELECT f.movement_direction AS label, COALESCE(sum(f.quantity_delta), 0) AS quantity
                FROM fact_inventory_movement f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} GROUP BY f.movement_direction ORDER BY f.movement_direction
                """,
                params,
            ),
            "by_product": self._rows(
                f"""
                SELECT COALESCE(p.name, 'Sin producto') AS label,
                       COALESCE(sum(f.quantity_delta), 0) AS quantity
                FROM fact_inventory_movement f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_product p ON p.key = f.product_key
                WHERE {where} GROUP BY label ORDER BY abs(sum(f.quantity_delta)) DESC LIMIT 20
                """,
                params,
            ),
            "by_warehouse": self._rows(
                f"""
                SELECT COALESCE(w.name, 'Sin bodega') AS label,
                       COALESCE(sum(f.quantity_delta), 0) AS quantity
                FROM fact_inventory_movement f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_warehouse w ON w.key = f.warehouse_key
                WHERE {where} GROUP BY label ORDER BY abs(sum(f.quantity_delta)) DESC
                """,
                params,
            ),
            "recent": self._rows(
                f"""
                SELECT d.calendar_date AS date, f.document_type, f.document_number,
                       f.movement_direction, COALESCE(p.name, 'Sin producto') AS product,
                       COALESCE(w.name, 'Sin bodega') AS warehouse, f.quantity_delta
                FROM fact_inventory_movement f
                JOIN dim_date d ON d.date_key = f.date_key
                LEFT JOIN dim_product p ON p.key = f.product_key
                LEFT JOIN dim_warehouse w ON w.key = f.warehouse_key
                WHERE {where} ORDER BY d.calendar_date DESC, f.key DESC LIMIT 100
                """,
                params,
            ),
        }

    def customers(self, filters: AnalyticsFilters) -> dict[str, Any]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return {
            "summary": self._rows(
                f"""SELECT f.currency_code, count(DISTINCT f.contact_key) AS customers,
                count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice') AS invoice_documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='credit_note') AS credit_note_documents,
                COALESCE(sum(f.net_sales_amount),0) AS amount
                FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key
                WHERE {where} GROUP BY f.currency_code ORDER BY f.currency_code""",
                params,
            ),
            "by_customer": self._rows(
                f"""SELECT COALESCE(c.name,'Sin cliente') AS label, f.currency_code,
                COALESCE(sum(f.net_sales_amount),0) AS amount, count(DISTINCT f.document_alegra_id) AS documents
                FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key LEFT JOIN dim_contact c ON c.key=f.contact_key
                WHERE {where} GROUP BY label,f.currency_code ORDER BY amount DESC LIMIT 20""",
                params,
            ),
            "recent_customers": self._rows(
                f"""SELECT COALESCE(c.name,'Sin cliente') AS label, f.currency_code, max(d.calendar_date) AS last_purchase,
                COALESCE(sum(f.net_sales_amount),0) AS amount
                FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key LEFT JOIN dim_contact c ON c.key=f.contact_key
                WHERE {where} AND f.document_type='invoice'
                GROUP BY f.contact_key,label,f.currency_code ORDER BY last_purchase DESC, label LIMIT 20""",
                params,
            ),
        }

    def products(self, filters: AnalyticsFilters) -> dict[str, Any]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return {
            "summary": self._rows(
                f"""SELECT f.currency_code, count(DISTINCT f.product_key) AS products,
                COALESCE(sum(f.quantity),0) AS units, COALESCE(sum(f.net_sales_amount),0) AS amount
                FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key WHERE {where}
                GROUP BY f.currency_code ORDER BY f.currency_code""",
                params,
            ),
            "best_sellers": self._rows(
                f"""SELECT COALESCE(p.name,'Sin producto') AS label, f.currency_code,
                COALESCE(sum(f.net_sales_amount),0) AS amount, COALESCE(sum(f.quantity),0) AS quantity
                FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key LEFT JOIN dim_product p ON p.key=f.product_key
                WHERE {where} GROUP BY label,f.currency_code ORDER BY amount DESC LIMIT 25""",
                params,
            ),
            "by_type": self._rows(
                f"""SELECT COALESCE(p.item_type,'Sin tipo') AS label, f.currency_code,
                COALESCE(sum(f.net_sales_amount),0) AS amount, COALESCE(sum(f.quantity),0) AS quantity
                FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key LEFT JOIN dim_product p ON p.key=f.product_key
                WHERE {where} GROUP BY label,f.currency_code ORDER BY amount DESC""",
                params,
            ),
            "stock_coverage": self._stock_coverage(),
        }

    def kpis(self, filters: AnalyticsFilters) -> dict[str, Any]:
        """Actionable retail KPIs calculated exclusively from the analytics mart.

        The inventory measures use the most recent Alegra snapshot. Coverage is
        based on the net unit demand inside the selected dashboard period; it is
        a replenishment signal, not an accounting inventory-turn calculation.
        """
        return {
            "sales": self._sales_kpis(filters),
            "customers": self._customer_kpis(filters),
            "purchases": self._purchase_kpis(filters),
            **self._inventory_kpis(filters),
        }

    def sales_by_weekday_hour(self, filters: AnalyticsFilters) -> dict[str, Any]:
        """Return the compact time-of-week view used by the AI specialist."""
        return {
            "by_weekday": self._sales_by_weekday(filters),
            "by_weekday_hour": self._sales_by_weekday_hour(filters),
            "time_coverage": self._sales_time_coverage(filters),
        }

    def margin_diagnostics(self, filters: AnalyticsFilters) -> dict[str, Any]:
        """Compare margin drivers against the equivalent previous period."""
        previous = filters.previous_period()
        family_joins = "LEFT JOIN dim_product p ON p.key = f.product_key"
        family_dimension = "COALESCE(p.family_name, 'SIN FAMILIA') AS family"
        product_dimension = (
            "COALESCE(p.name, 'Sin producto') AS product, "
            "p.reference, COALESCE(p.family_name, 'SIN FAMILIA') AS family"
        )
        current_metrics = self._sales_metrics(filters)
        previous_metrics = self._sales_metrics(previous)
        current_families = self._sales_detail(
            filters,
            joins=family_joins,
            dimension_select=family_dimension,
            group_by="COALESCE(p.family_name, 'SIN FAMILIA')",
        )
        previous_families = self._sales_detail(
            previous,
            joins=family_joins,
            dimension_select=family_dimension,
            group_by="COALESCE(p.family_name, 'SIN FAMILIA')",
        )
        current_products = self._sales_detail(
            filters,
            joins=family_joins,
            dimension_select=product_dimension,
            group_by="p.name, p.reference, COALESCE(p.family_name, 'SIN FAMILIA')",
        )
        previous_products = self._sales_detail(
            previous,
            joins=family_joins,
            dimension_select=product_dimension,
            group_by="p.name, p.reference, COALESCE(p.family_name, 'SIN FAMILIA')",
        )
        return {
            "current": current_metrics,
            "previous": previous_metrics,
            "current_period": _filter_period_summary(filters),
            "previous_period": _filter_period_summary(previous),
            "families": {
                "current": current_families,
                "previous": previous_families,
            },
            "products": {
                "current": current_products,
                "previous": previous_products,
            },
        }

    def data_quality(self, filters: AnalyticsFilters) -> dict[str, Any]:
        """Expose data limitations before the AI makes a business conclusion."""
        sales_where, sales_params = self._fact_where(
            filters, alias="f", allow_seller=True, allow_status=True
        )
        purchase_where, purchase_params = self._fact_where(
            filters,
            alias="f",
            allow_seller=False,
            allow_status=True,
            allow_provider=True,
        )
        sales = (
            self._one(
                f"""
            SELECT count(*) AS lines,
                   count(*) FILTER (WHERE f.product_key IS NULL) AS lines_without_product,
                   count(*) FILTER (WHERE f.contact_key IS NULL) AS lines_without_customer,
                   count(*) FILTER (WHERE f.issued_at IS NULL) AS lines_without_time,
                   count(*) FILTER (WHERE f.sale_hour_local < {BUSINESS_OPEN_HOUR}
                                      OR f.sale_hour_local >= {BUSINESS_CLOSE_HOUR}) AS lines_outside_hours,
                   count(*) FILTER (WHERE f.cost_status = 'unavailable') AS lines_without_cost,
                   count(*) FILTER (WHERE f.cost_status = 'partial') AS lines_partial_cost,
                   count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents
            FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
            WHERE {sales_where}
            """,
                sales_params,
            )
            or {}
        )
        purchases = (
            self._one(
                f"""
            SELECT count(*) AS lines,
                   count(*) FILTER (WHERE f.product_key IS NULL) AS lines_without_product,
                   count(*) FILTER (WHERE f.provider_key IS NULL) AS lines_without_supplier,
                   count(DISTINCT f.document_alegra_id) AS documents
            FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
            WHERE {purchase_where}
            """,
                purchase_params,
            )
            or {}
        )
        snapshot = (
            self._one(
                """
            WITH latest AS (
                SELECT r.id FROM inventory_snapshot_runs r
                WHERE r.tenant_id = :tenant_id AND r.status = 'succeeded'
                  AND EXISTS (
                    SELECT 1 FROM fact_inventory_snapshot f
                    WHERE f.tenant_id = r.tenant_id AND f.snapshot_run_id = r.id
                  )
                ORDER BY finished_at DESC LIMIT 1
            )
            SELECT count(*) AS rows,
                   count(*) FILTER (WHERE f.product_key IS NULL) AS rows_without_product,
                   count(*) FILTER (WHERE f.quantity_on_hand < 0) AS negative_rows,
                   count(*) FILTER (WHERE f.quantity_on_hand <= 0) AS unavailable_rows,
                   max(f.captured_at) AS snapshot_at
            FROM fact_inventory_snapshot f
            JOIN latest ON latest.id = f.snapshot_run_id
            WHERE f.tenant_id = :tenant_id
            """
            )
            or {}
        )
        return {
            "filters": _filter_period_summary(filters),
            "sales": sales,
            "purchases": purchases,
            "inventory_snapshot": snapshot,
            "mart": self.refresh_status(),
        }

    def purchase_recommendations(
        self,
        filters: AnalyticsFilters,
        *,
        target_coverage_days: int = 30,
        lead_time_days: int = 7,
        safety_days: int = 7,
        limit: int = 100,
        review_status: str | None = None,
    ) -> dict[str, Any]:
        """Return an explainable replenishment queue grouped by supplier history.

        Demand uses the selected period for the recommendation and also exposes
        7/30/90-day context. Supplier options come from the reusable mart
        matrix, while review actions are persisted independently from each
        recalculation of inventory and demand.
        """
        run = self._one(
            "SELECT r.id, r.finished_at FROM inventory_snapshot_runs r "
            "WHERE r.tenant_id=:tenant_id AND r.status='succeeded' "
            "AND EXISTS (SELECT 1 FROM fact_inventory_snapshot f "
            "WHERE f.tenant_id=r.tenant_id AND f.snapshot_run_id=r.id) "
            "ORDER BY finished_at DESC LIMIT 1"
        )
        parameters = {
            "target_coverage_days": target_coverage_days,
            "lead_time_days": lead_time_days,
            "safety_days": safety_days,
            "demand_from": filters.from_date,
            "demand_to": filters.to_date,
            "velocity_7_from": filters.to_date - timedelta(days=6),
            "velocity_30_from": filters.to_date - timedelta(days=29),
            "velocity_90_from": filters.to_date - timedelta(days=89),
            # Pre-2025 inventory history is not considered reliable for
            # replenishment.  Purchases are only used as a recent lot-size
            # reference, never as an inferred stock balance.
            "purchase_history_from": max(date(2025, 1, 1), filters.to_date - timedelta(days=365)),
            "purchase_history_to": filters.to_date,
            "review_status": review_status,
        }
        if run is None:
            return {"snapshot_at": None, "parameters": parameters, "items": []}

        demand_start = min(filters.from_date, filters.to_date - timedelta(days=89))
        demand_filters = replace(filters, from_date=demand_start)
        demand_where, params = self._fact_where(
            demand_filters,
            alias="s",
            allow_seller=True,
            allow_status=True,
            allow_warehouse=False,
        )
        stock_clauses = [
            "f.tenant_id = :tenant_id",
            "f.snapshot_run_id = :snapshot_run_id",
            "f.product_key IS NOT NULL",
        ]
        if filters.product_key is not None:
            stock_clauses.append("f.product_key = :product_key")
        if filters.warehouse_key is not None:
            stock_clauses.append("f.warehouse_key = :warehouse_key")
        selected_days = (filters.to_date - filters.from_date).days + 1
        params.update(
            {
                "snapshot_run_id": run["id"],
                "selected_from": filters.from_date,
                "velocity_7_from": filters.to_date - timedelta(days=6),
                "velocity_30_from": filters.to_date - timedelta(days=29),
                "velocity_90_from": filters.to_date - timedelta(days=89),
                "selected_days": selected_days,
                "recommendation_currency": (filters.currency or "COP").upper(),
                "target_coverage_days": target_coverage_days,
                "reorder_point_days": lead_time_days + safety_days,
                "limit": limit,
                "review_status": review_status,
            }
        )
        stock_where = " AND ".join(stock_clauses)
        statement = f"""
            WITH stock AS (
              SELECT f.product_key, sum(f.quantity_on_hand) AS quantity_on_hand
              FROM fact_inventory_snapshot f
              WHERE {stock_where}
              GROUP BY f.product_key
            ), demand AS (
              SELECT s.product_key,
                     COALESCE(sum(s.quantity) FILTER (
                       WHERE d.calendar_date BETWEEN :selected_from AND :to_date
                     ), 0) AS units_selected,
                     COALESCE(sum(s.quantity) FILTER (
                       WHERE d.calendar_date >= :velocity_7_from
                     ), 0) AS units_7d,
                     COALESCE(sum(s.quantity) FILTER (
                       WHERE d.calendar_date >= :velocity_30_from
                     ), 0) AS units_30d,
                     COALESCE(sum(s.quantity) FILTER (
                       WHERE d.calendar_date >= :velocity_90_from
                     ), 0) AS units_90d
              FROM fact_sales_line s
              JOIN dim_date d ON d.date_key = s.date_key
              WHERE {demand_where} AND s.product_key IS NOT NULL
              GROUP BY s.product_key
            ), purchase_cost AS (
              SELECT p.product_key,
                     sum(p.purchase_amount) / NULLIF(sum(p.quantity), 0) AS average_unit_cost
              FROM fact_purchase_line p
              JOIN dim_date d ON d.date_key = p.date_key
              WHERE p.tenant_id = :tenant_id
                AND p.is_deleted = false
                AND d.calendar_date >= :selected_from
                AND d.calendar_date <= :to_date
                AND COALESCE(p.currency_code, :recommendation_currency) = :recommendation_currency
              GROUP BY p.product_key
            ), supplier_ranked AS (
              SELECT s.*, c.name AS supplier,
                     row_number() OVER (
                       PARTITION BY s.product_key, s.currency_code
                       ORDER BY CASE WHEN s.frequency_rank = 1 THEN 0 ELSE 1 END,
                                s.last_purchase_date DESC NULLS LAST,
                                s.cost_rank,
                                s.supplier_key
                     ) AS recommendation_rank
              FROM supplier_product_stats s
              LEFT JOIN dim_contact c ON c.key = s.supplier_key
              WHERE s.tenant_id = :tenant_id
                AND s.currency_code = :recommendation_currency
            ), supplier_choices AS (
              SELECT product_key, currency_code,
                     max(supplier_key) FILTER (WHERE recommendation_rank = 1) AS supplier_key,
                     max(supplier) FILTER (WHERE recommendation_rank = 1) AS supplier,
                     max(line_share_pct) FILTER (WHERE recommendation_rank = 1) AS confidence_pct,
                     max(average_unit_cost) FILTER (WHERE recommendation_rank = 1) AS average_unit_cost,
                     max(last_unit_cost) FILTER (WHERE recommendation_rank = 1) AS last_unit_cost,
                     max(last_purchase_date) FILTER (WHERE recommendation_rank = 1) AS last_purchase_date,
                     COALESCE(
                       jsonb_agg(
                         jsonb_build_object(
                           'supplier_key', supplier_key,
                           'supplier', COALESCE(supplier, 'Sin proveedor'),
                           'is_modal', frequency_rank = 1,
                           'confidence_pct', line_share_pct,
                           'unit_share_pct', unit_share_pct,
                           'purchase_lines', purchase_line_count,
                           'average_unit_cost', average_unit_cost,
                           'median_unit_cost', median_unit_cost,
                           'minimum_unit_cost', minimum_unit_cost,
                           'maximum_unit_cost', maximum_unit_cost,
                           'last_unit_cost', last_unit_cost,
                           'last_purchase_date', last_purchase_date
                         ) ORDER BY recommendation_rank
                       ) FILTER (WHERE recommendation_rank <= 3),
                       '[]'::jsonb
                     ) AS supplier_options
              FROM supplier_ranked
              GROUP BY product_key, currency_code
            ), candidates AS (
              SELECT p.key AS product_key, p.name, p.reference,
                     COALESCE(p.family_name, 'SIN FAMILIA') AS family,
                     COALESCE(stock.quantity_on_hand, 0) AS quantity_on_hand,
                     GREATEST(COALESCE(demand.units_selected, 0), 0) AS units_sold,
                     GREATEST(COALESCE(demand.units_7d, 0), 0) AS units_7d,
                     GREATEST(COALESCE(demand.units_30d, 0), 0) AS units_30d,
                     GREATEST(COALESCE(demand.units_90d, 0), 0) AS units_90d,
                     GREATEST(COALESCE(demand.units_selected, 0), 0) /
                       :selected_days AS daily_velocity,
                     CASE
                       WHEN GREATEST(COALESCE(demand.units_selected, 0), 0) > 0
                       THEN COALESCE(stock.quantity_on_hand, 0) /
                         (GREATEST(COALESCE(demand.units_selected, 0), 0) / :selected_days)
                     END AS coverage_days,
                     COALESCE(
                       purchase_cost.average_unit_cost,
                       supplier_choices.average_unit_cost,
                       p.current_cost,
                       0
                     ) AS unit_cost,
                     supplier_choices.supplier_key,
                     COALESCE(
                       supplier_choices.supplier,
                       NULLIF(p.preferred_supplier_name, '')
                     ) AS preferred_supplier,
                     CASE
                       WHEN supplier_choices.supplier IS NOT NULL THEN 'historial_modal'
                       WHEN NULLIF(p.preferred_supplier_name, '') IS NOT NULL THEN 'catalogo_actual'
                       ELSE 'sin_historial'
                     END AS supplier_source,
                     COALESCE(supplier_choices.confidence_pct, 0) AS supplier_confidence_pct,
                     supplier_choices.average_unit_cost AS modal_average_unit_cost,
                     supplier_choices.last_unit_cost,
                     supplier_choices.last_purchase_date,
                     COALESCE(supplier_choices.supplier_options, '[]'::jsonb) AS supplier_options,
                     CEIL(GREATEST(
                       GREATEST(COALESCE(demand.units_selected, 0), 0) /
                         :selected_days * :target_coverage_days
                         - COALESCE(stock.quantity_on_hand, 0),
                       0
                     )) AS recommended_quantity
              FROM dim_product p
              LEFT JOIN stock ON stock.product_key = p.key
              JOIN demand ON demand.product_key = p.key
              LEFT JOIN purchase_cost ON purchase_cost.product_key = p.key
              LEFT JOIN supplier_choices
                ON supplier_choices.product_key = p.key
               AND supplier_choices.currency_code = :recommendation_currency
              WHERE p.tenant_id = :tenant_id
                AND p.is_deleted = false
                AND (stock.product_key IS NOT NULL OR p.inventory_enabled IS TRUE)
            )
            SELECT candidates.*,
                   :recommendation_currency AS currency_code,
                   COALESCE(actions.status, 'pending') AS review_status,
                   actions.note AS review_note,
                   actions.snoozed_until,
                   CASE
                     WHEN candidates.quantity_on_hand <= 0 THEN 'critical'
                     WHEN candidates.coverage_days < :reorder_point_days THEN 'high'
                     ELSE 'medium'
                   END AS priority,
                   CASE
                     WHEN candidates.quantity_on_hand <= 0
                       THEN 'Agotado con demanda reciente'
                     WHEN candidates.preferred_supplier IS NULL
                       THEN 'Reponer y validar proveedor antes de comprar'
                     WHEN candidates.coverage_days < :reorder_point_days
                       THEN 'La cobertura no alcanza el plazo de compra y seguridad'
                     ELSE 'La cobertura está por debajo del objetivo'
                   END AS reason
            FROM candidates
            LEFT JOIN replenishment_item_actions actions
              ON actions.tenant_id = :tenant_id
             AND actions.product_key = candidates.product_key
            WHERE candidates.recommended_quantity > 0
              AND (
                CAST(:review_status AS TEXT) IS NULL
                OR COALESCE(actions.status, 'pending') = :review_status
              )
            ORDER BY CASE
                       WHEN candidates.quantity_on_hand <= 0 THEN 1
                       WHEN candidates.coverage_days < :reorder_point_days THEN 2
                       ELSE 3
                     END,
                     (candidates.recommended_quantity * candidates.unit_cost) DESC NULLS LAST
            LIMIT :limit
        """
        params["target_coverage_days"] = target_coverage_days
        parameters.update(
            {
                "demand_from": filters.from_date,
                "demand_to": filters.to_date,
                "selected_days": selected_days,
                "velocity_7_days": 7,
                "velocity_30_days": 30,
                "velocity_90_days": 90,
            }
        )
        raw_items = self._rows(statement, params)
        purchase_context = self._replenishment_purchase_context(
            currency_code=(filters.currency or "COP").upper(),
            history_from=parameters["purchase_history_from"],
            history_to=filters.to_date,
        )
        policy_context = self._replenishment_policy_context((filters.currency or "COP").upper())
        items = self._decorate_replenishment_items(
            raw_items,
            policy_context=policy_context,
            target_coverage_days=target_coverage_days,
            lead_time_days=lead_time_days,
            safety_days=safety_days,
            purchase_context=purchase_context,
            snapshot_age_days=max(
                0,
                (date.today() - run["finished_at"].date()).days,
            ),
        )
        supplier_orders = self._supplier_purchase_plans(items, filters.to_date)
        policies = self.replenishment_policies((filters.currency or "COP").upper())
        parameters.update(
            {
                "order_up_to_days": target_coverage_days + lead_time_days + safety_days,
                "velocity_7_days": 7,
                "velocity_30_days": 30,
                "velocity_90_days": 90,
            }
        )
        summary = {
            "recommended_products": len(items),
            "critical_products": sum(1 for item in items if item["priority"] == "critical"),
            "suppliers_to_buy": sum(
                1 for order in supplier_orders if order["decision"] in {"buy_now", "complete_order"}
            ),
            "suppliers_to_accumulate": sum(
                1 for order in supplier_orders if order["decision"] == "accumulate"
            ),
            "suppliers_to_review": sum(
                1 for order in supplier_orders if order["decision"] == "review"
            ),
            "estimated_value": sum(
                (item["estimated_purchase_value"] for item in items),
                Decimal("0"),
            ),
        }
        return {
            "snapshot_at": run["finished_at"],
            "parameters": parameters,
            "items": items,
            "supplier_orders": supplier_orders,
            "supplier_policies": policies["supplier_policies"],
            "product_policies": policies["product_policies"],
            "summary": summary,
            **self._replenishment_opportunities(filters, run["id"]),
        }

    def _replenishment_purchase_context(
        self,
        *,
        currency_code: str,
        history_from: date,
        history_to: date,
    ) -> dict[str, Any]:
        """Return recent purchase cadence and lot-size context by product.

        This deliberately starts no earlier than 2025-01-01.  The current
        inventory snapshot remains the physical-stock source; purchase
        quantities are only evidence for how the business historically buys
        a product.  Aggregating by document first prevents a multi-line bill
        from being mistaken for several purchase events.
        """
        rows = self._rows(
            """
            WITH purchase_events AS (
              SELECT p.product_key,
                     p.document_alegra_id,
                     min(d.calendar_date) AS purchase_date,
                     sum(p.quantity) AS quantity
              FROM fact_purchase_line p
              JOIN dim_date d ON d.date_key = p.date_key
              WHERE p.tenant_id = :tenant_id
                AND p.is_deleted = false
                AND p.product_key IS NOT NULL
                AND p.currency_code = :currency_code
                AND d.calendar_date BETWEEN :history_from AND :history_to
              GROUP BY p.product_key, p.document_alegra_id
              HAVING sum(p.quantity) > 0
            )
            SELECT product_key,
                   count(*) AS purchase_events_365d,
                   count(*) FILTER (
                     WHERE purchase_date >= :recent_90_from
                   ) AS purchase_events_90d,
                   min(purchase_date) AS first_purchase_date,
                   max(purchase_date) AS last_purchase_date,
                   (array_agg(quantity ORDER BY purchase_date DESC, document_alegra_id DESC))[1]
                     AS last_purchase_quantity,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY quantity)
                     AS median_purchase_quantity,
                   avg(quantity) AS average_purchase_quantity
            FROM purchase_events
            GROUP BY product_key
            """,
            {
                "currency_code": currency_code,
                "history_from": history_from,
                "history_to": history_to,
                "recent_90_from": max(history_from, history_to - timedelta(days=89)),
            },
        )
        return {
            "history_from": history_from,
            "history_to": history_to,
            "products": {int(row["product_key"]): row for row in rows},
        }

    def _replenishment_policy_context(self, currency_code: str) -> dict[str, Any]:
        supplier_rows = self._rows(
            """
            SELECT p.supplier_key, c.name AS supplier, p.currency_code,
                   p.minimum_order_amount, p.shipping_cost,
                   p.free_shipping_threshold, p.default_lead_time_days,
                   p.max_wait_days, p.priority, p.notes
            FROM supplier_replenishment_policies p
            JOIN dim_contact c ON c.key = p.supplier_key
            WHERE p.tenant_id = :tenant_id
              AND c.tenant_id = :tenant_id
              AND p.currency_code = :currency_code
              AND p.active = true
            """,
            {"currency_code": currency_code},
        )
        product_rows = self._rows(
            """
            SELECT p.supplier_key, p.product_key, p.currency_code,
                   p.minimum_order_quantity, p.pack_size, p.lead_time_days,
                   p.max_wait_days, p.is_preferred, p.notes,
                   c.name AS supplier, d.name AS product
            FROM supplier_product_policies p
            JOIN dim_contact c ON c.key = p.supplier_key
            JOIN dim_product d ON d.key = p.product_key
            WHERE p.tenant_id = :tenant_id
              AND c.tenant_id = :tenant_id
              AND d.tenant_id = :tenant_id
              AND p.currency_code = :currency_code
              AND p.active = true
            """,
            {"currency_code": currency_code},
        )
        preferred_rows = self._rows(
            """
            SELECT pp.product_key, pp.supplier_key, c.name AS supplier,
                   pp.minimum_order_quantity, pp.pack_size,
                   pp.lead_time_days, pp.max_wait_days,
                   s.line_share_pct, s.unit_share_pct, s.purchase_line_count,
                   s.average_unit_cost, s.last_unit_cost, s.last_purchase_date
            FROM supplier_product_policies pp
            JOIN supplier_product_stats s
              ON s.tenant_id = pp.tenant_id
             AND s.product_key = pp.product_key
             AND s.supplier_key = pp.supplier_key
             AND s.currency_code = pp.currency_code
            JOIN dim_contact c ON c.key = pp.supplier_key
            WHERE pp.tenant_id = :tenant_id
              AND c.tenant_id = :tenant_id
              AND pp.currency_code = :currency_code
              AND pp.active = true
              AND pp.is_preferred = true
            """,
            {"currency_code": currency_code},
        )
        return {
            "suppliers": {int(row["supplier_key"]): row for row in supplier_rows},
            "products": {
                (int(row["product_key"]), int(row["supplier_key"])): row for row in product_rows
            },
            "preferred": {int(row["product_key"]): row for row in preferred_rows},
        }

    def _decorate_replenishment_items(
        self,
        items: list[dict[str, Any]],
        *,
        policy_context: dict[str, Any],
        target_coverage_days: int,
        lead_time_days: int,
        safety_days: int,
        purchase_context: dict[str, Any] | None = None,
        snapshot_age_days: int | None = None,
    ) -> list[dict[str, Any]]:
        suppliers = policy_context["suppliers"]
        products = policy_context["products"]
        preferred_rows = policy_context["preferred"]
        purchase_context = purchase_context or {"products": {}}
        purchase_rows = purchase_context.get("products", {})
        history_from = purchase_context.get("history_from")
        for item in items:
            product_key = int(item["product_key"])
            purchase = purchase_rows.get(product_key, {})
            purchase_events = int(purchase.get("purchase_events_365d", 0) or 0)
            last_purchase_date = purchase.get("last_purchase_date")
            if purchase_events >= 2 and purchase.get("first_purchase_date") and last_purchase_date:
                purchase_span = (last_purchase_date - purchase["first_purchase_date"]).days
                purchase_cycle_days = Decimal(str(purchase_span)) / Decimal(
                    str(purchase_events - 1)
                )
            else:
                purchase_cycle_days = None
            last_purchase_quantity = purchase.get("last_purchase_quantity")
            median_purchase_quantity = purchase.get("median_purchase_quantity")
            if purchase_events >= 3 and median_purchase_quantity:
                purchase_lot_reference = median_purchase_quantity
                lot_reference_source = "mediana_365_dias"
            else:
                purchase_lot_reference = last_purchase_quantity
                lot_reference_source = "ultima_compra" if last_purchase_quantity else None
            if (
                purchase_events >= 3
                and last_purchase_date
                and (date.today() - last_purchase_date).days <= 180
            ):
                purchase_history_confidence = "alta"
            elif purchase_events >= 1:
                purchase_history_confidence = "media"
            else:
                purchase_history_confidence = "baja"
            item.update(
                {
                    "purchase_history_from": history_from,
                    "purchase_history_to": purchase_context.get("history_to"),
                    "purchase_events_365d": purchase_events,
                    "purchase_events_90d": int(purchase.get("purchase_events_90d", 0) or 0),
                    "first_purchase_date": purchase.get("first_purchase_date"),
                    "last_purchase_any_date": last_purchase_date,
                    "last_purchase_date": last_purchase_date,
                    "last_purchase_quantity": last_purchase_quantity,
                    "median_purchase_quantity": median_purchase_quantity,
                    "average_purchase_quantity": purchase.get("average_purchase_quantity"),
                    "purchase_cycle_days": purchase_cycle_days,
                    "purchase_lot_reference": purchase_lot_reference,
                    "lot_reference_source": lot_reference_source,
                    "purchase_history_confidence": purchase_history_confidence,
                }
            )
            preferred = preferred_rows.get(product_key)
            if preferred is not None:
                item["supplier_key"] = preferred["supplier_key"]
                item["preferred_supplier"] = preferred["supplier"]
                item["supplier_source"] = "politica_producto"
                item["supplier_confidence_pct"] = preferred.get("line_share_pct") or 0
                item["last_unit_cost"] = preferred.get("last_unit_cost")
                item["last_purchase_date"] = preferred.get("last_purchase_date")
                item["unit_cost"] = (
                    preferred.get("last_unit_cost")
                    or preferred.get("average_unit_cost")
                    or item.get("unit_cost")
                    or 0
                )
            supplier_key = item.get("supplier_key")
            supplier_key = int(supplier_key) if supplier_key is not None else None
            supplier_policy = suppliers.get(supplier_key) if supplier_key is not None else None
            product_policy = (
                products.get((product_key, supplier_key)) if supplier_key is not None else None
            )
            item["minimum_order_quantity"] = (
                product_policy.get("minimum_order_quantity") if product_policy is not None else None
            )
            item["pack_size"] = (
                product_policy.get("pack_size") if product_policy is not None else Decimal("1")
            )
            item["effective_lead_time_days"] = int(
                (
                    product_policy.get("lead_time_days")
                    if product_policy and product_policy.get("lead_time_days") is not None
                    else supplier_policy.get("default_lead_time_days")
                    if supplier_policy is not None
                    else lead_time_days
                )
                or lead_time_days
            )
            item["effective_max_wait_days"] = int(
                (
                    product_policy.get("max_wait_days")
                    if product_policy and product_policy.get("max_wait_days") is not None
                    else supplier_policy.get("max_wait_days")
                    if supplier_policy is not None
                    else 7
                )
                or 7
            )
            item["minimum_order_amount"] = (
                supplier_policy.get("minimum_order_amount") if supplier_policy is not None else None
            )
            item["shipping_cost"] = (
                supplier_policy.get("shipping_cost") or Decimal("0")
                if supplier_policy is not None
                else Decimal("0")
            )
            item["free_shipping_threshold"] = (
                supplier_policy.get("free_shipping_threshold")
                if supplier_policy is not None
                else None
            )
            item["policy_configured"] = bool(supplier_policy or product_policy)
            item["policy_source"] = (
                "producto" if product_policy else "proveedor" if supplier_policy else "estandar"
            )
            item["supplier_options"] = [
                self._decorate_supplier_option(option, product_key, suppliers, products)
                for option in (item.get("supplier_options") or [])
            ]
            if preferred is not None:
                preferred_option = {
                    "supplier_key": preferred["supplier_key"],
                    "supplier": preferred["supplier"],
                    "is_modal": False,
                    "is_preferred": True,
                    "confidence_pct": preferred.get("line_share_pct") or 0,
                    "unit_share_pct": preferred.get("unit_share_pct") or 0,
                    "purchase_lines": preferred.get("purchase_line_count") or 0,
                    "average_unit_cost": preferred.get("average_unit_cost"),
                    "last_unit_cost": preferred.get("last_unit_cost"),
                    "last_purchase_date": preferred.get("last_purchase_date"),
                }
                item["supplier_options"] = [
                    preferred_option,
                    *[
                        option
                        for option in item["supplier_options"]
                        if option.get("supplier_key") != preferred["supplier_key"]
                    ],
                ][:3]
            selected_option = next(
                (
                    option
                    for option in item["supplier_options"]
                    if option.get("supplier_key") == supplier_key
                ),
                None,
            )
            item["supplier_score"] = (
                selected_option.get("supplier_score")
                if selected_option is not None
                else item.get("supplier_confidence_pct") or 0
            )
            daily_velocity = Decimal(str(item.get("daily_velocity", 0) or 0))
            stock = Decimal(str(item.get("quantity_on_hand", 0) or 0))
            stock_for_replenishment = max(stock, Decimal("0"))
            stock_discrepancy = max(-stock, Decimal("0"))
            inventory_exception = (
                "stock_negativo" if stock < 0 else "stock_cero" if stock == 0 else "ninguna"
            )
            minimum = Decimal(str(item.get("minimum_order_quantity", 0) or 0))
            pack = Decimal(str(item.get("pack_size", 1) or 1))
            order_up_to_days = target_coverage_days + item["effective_lead_time_days"] + safety_days
            base_quantity = max(
                daily_velocity * order_up_to_days - stock_for_replenishment,
                Decimal("0"),
            )
            if base_quantity > 0:
                quantity = max(base_quantity, minimum)
                quantity = (quantity / pack).to_integral_value(rounding=ROUND_CEILING) * pack
            else:
                quantity = Decimal("0")
            item["order_up_to_days"] = order_up_to_days
            item["stock_for_replenishment"] = stock_for_replenishment
            item["stock_discrepancy_quantity"] = stock_discrepancy
            item["inventory_exception"] = inventory_exception
            item["base_recommended_quantity"] = base_quantity
            item["recommended_quantity"] = quantity
            lot_reference = Decimal(str(purchase_lot_reference or 0))
            if base_quantity > 0 and lot_reference > 0:
                lot_quantity = (base_quantity / lot_reference).to_integral_value(
                    rounding=ROUND_CEILING
                ) * lot_reference
            else:
                lot_quantity = Decimal("0")
            item["suggested_quantity_by_historical_lot"] = lot_quantity
            stock_confidence = (
                "alta"
                if snapshot_age_days is not None and snapshot_age_days <= 7
                else "media"
                if snapshot_age_days is not None and snapshot_age_days <= 30
                else "baja"
            )
            confidence_rank = {"baja": 1, "media": 2, "alta": 3}
            recommendation_confidence = min(
                (stock_confidence, purchase_history_confidence),
                key=lambda value: confidence_rank[value],
            )
            if stock < 0:
                recommendation_confidence = "baja"
            item["stock_confidence"] = stock_confidence
            item["recommendation_confidence"] = recommendation_confidence
            item["confidence_score"] = {
                "baja": 35,
                "media": 65,
                "alta": 95,
            }[recommendation_confidence]
            item["data_quality_flag"] = (
                "reconciliar_stock_negativo"
                if stock < 0
                else "historial_compra_insuficiente"
                if purchase_events == 0
                else "ok"
            )
            item["replenishment_warning"] = (
                "Reconciliar stock negativo antes de comprar" if stock < 0 else None
            )
            item["estimated_purchase_value"] = quantity * Decimal(
                str(item.get("unit_cost", 0) or 0)
            )
        return items

    def _decorate_supplier_option(
        self,
        option: dict[str, Any],
        product_key: int,
        suppliers: dict[int, dict[str, Any]],
        products: dict[tuple[int, int], dict[str, Any]],
    ) -> dict[str, Any]:
        result = dict(option)
        supplier_key = result.get("supplier_key")
        if supplier_key is None:
            return result
        supplier_key = int(supplier_key)
        supplier_policy = suppliers.get(supplier_key)
        product_policy = products.get((product_key, supplier_key))
        result["is_preferred"] = bool(
            result.get("is_preferred") or (product_policy and product_policy.get("is_preferred"))
        )
        result["policy_source"] = (
            "producto" if product_policy else "proveedor" if supplier_policy else "estandar"
        )
        result["minimum_order_quantity"] = (
            product_policy.get("minimum_order_quantity") if product_policy else None
        )
        result["pack_size"] = product_policy.get("pack_size") if product_policy else Decimal("1")
        result["lead_time_days"] = (
            product_policy.get("lead_time_days")
            if product_policy and product_policy.get("lead_time_days") is not None
            else supplier_policy.get("default_lead_time_days")
            if supplier_policy
            else None
        )
        result["max_wait_days"] = (
            product_policy.get("max_wait_days")
            if product_policy and product_policy.get("max_wait_days") is not None
            else supplier_policy.get("max_wait_days")
            if supplier_policy
            else None
        )
        result["minimum_order_amount"] = (
            supplier_policy.get("minimum_order_amount") if supplier_policy else None
        )
        result["shipping_cost"] = supplier_policy.get("shipping_cost") if supplier_policy else 0
        result["free_shipping_threshold"] = (
            supplier_policy.get("free_shipping_threshold") if supplier_policy else None
        )
        line_share = Decimal(str(result.get("confidence_pct", 0) or 0))
        recent = 25 if result.get("last_purchase_date") else 0
        history = 15 if int(result.get("purchase_lines", 0) or 0) >= 3 else 0
        modal = 15 if result.get("is_modal") else 0
        result["supplier_score"] = min(
            Decimal("100"), line_share * Decimal("0.45") + recent + history + modal
        )
        return result

    def _supplier_purchase_plans(
        self,
        items: list[dict[str, Any]],
        as_of: date,
    ) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for item in items:
            quantity = Decimal(str(item.get("recommended_quantity", 0) or 0))
            if quantity <= 0:
                continue
            supplier_key = item.get("supplier_key")
            group_key = str(supplier_key) if supplier_key is not None else "unassigned"
            group = grouped.setdefault(
                group_key,
                {
                    "supplier_key": supplier_key,
                    "supplier": item.get("preferred_supplier") or "Sin proveedor",
                    "currency_code": item.get("currency_code") or "COP",
                    "lines": 0,
                    "units": Decimal("0"),
                    "estimated_value": Decimal("0"),
                    "critical_lines": 0,
                    "high_lines": 0,
                    "inventory_exception_lines": 0,
                    "policy_configured": False,
                    "minimum_order_amount": item.get("minimum_order_amount"),
                    "shipping_cost": item.get("shipping_cost") or Decimal("0"),
                    "free_shipping_threshold": item.get("free_shipping_threshold"),
                    "max_wait_days": int(item.get("effective_max_wait_days") or 7),
                    "supplier_score": Decimal("0"),
                    "product_lines": [],
                },
            )
            group["lines"] += 1
            group["units"] += quantity
            group["estimated_value"] += item["estimated_purchase_value"]
            group["critical_lines"] += int(item.get("priority") == "critical")
            group["high_lines"] += int(item.get("priority") == "high")
            group["inventory_exception_lines"] += int(
                item.get("inventory_exception") == "stock_negativo"
            )
            group["policy_configured"] = group["policy_configured"] or bool(
                item.get("policy_configured")
            )
            group["supplier_score"] += Decimal(str(item.get("supplier_score", 0) or 0))
            group["product_lines"].append(
                {
                    "product_key": item["product_key"],
                    "name": item["name"],
                    "reference": item.get("reference"),
                    "family": item.get("family"),
                    "quantity": quantity,
                    "unit_cost": item.get("unit_cost"),
                    "estimated_value": item["estimated_purchase_value"],
                    "priority": item.get("priority"),
                    "coverage_days": item.get("coverage_days"),
                    "supplier_source": item.get("supplier_source"),
                    "last_purchase_quantity": item.get("last_purchase_quantity"),
                    "purchase_lot_reference": item.get("purchase_lot_reference"),
                    "purchase_events_365d": item.get("purchase_events_365d"),
                    "inventory_exception": item.get("inventory_exception"),
                    "recommendation_confidence": item.get("recommendation_confidence"),
                }
            )
        for group in grouped.values():
            minimum = Decimal(str(group["minimum_order_amount"] or 0))
            value = Decimal(str(group["estimated_value"] or 0))
            critical = group["critical_lines"] > 0
            if group["inventory_exception_lines"] > 0:
                decision = "review"
                reason = "Hay stock negativo; reconcilia el inventario antes de emitir el pedido."
            elif group["supplier_key"] is None:
                decision = "review"
                reason = "No hay un proveedor identificado con suficiente evidencia."
            elif critical:
                decision = "buy_now"
                reason = "Hay productos agotados o criticos con demanda reciente."
            elif minimum > 0 and value >= minimum:
                decision = "buy_now"
                reason = "El pedido alcanza el minimo del proveedor."
            elif group["free_shipping_threshold"] and value >= Decimal(
                str(group["free_shipping_threshold"])
            ):
                decision = "complete_order"
                reason = "El pedido alcanza el umbral de envio gratis."
            elif not group["policy_configured"]:
                decision = "review"
                reason = "Configura minimo, plazo y transporte para decidir con precision."
            else:
                decision = "accumulate"
                reason = "Acumular hasta completar el minimo o la proxima ventana."
            group["decision"] = decision
            group["decision_reason"] = reason
            group["amount_to_minimum"] = max(minimum - value, Decimal("0"))
            group["next_review_date"] = as_of + timedelta(days=group["max_wait_days"])
            group["estimated_total_with_shipping"] = value + Decimal(
                str(group["shipping_cost"] or 0)
            )
            group["supplier_score"] = group["supplier_score"] / max(group["lines"], 1)
        return sorted(
            grouped.values(),
            key=lambda group: (
                {"buy_now": 0, "complete_order": 1, "review": 2, "accumulate": 3}[
                    group["decision"]
                ],
                -float(group["estimated_value"]),
            ),
        )

    def replenishment_policies(self, currency_code: str = "COP") -> dict[str, list[dict[str, Any]]]:
        return {
            "supplier_policies": self._rows(
                """
                WITH stats AS (
                  SELECT supplier_key, count(DISTINCT product_key) AS products,
                         sum(purchased_amount) AS historical_amount
                  FROM supplier_product_stats
                  WHERE tenant_id = :tenant_id AND currency_code = :currency_code
                  GROUP BY supplier_key
                )
                SELECT stats.supplier_key, c.name AS supplier, :currency_code AS currency_code,
                       stats.products, stats.historical_amount,
                       p.minimum_order_amount, p.shipping_cost,
                       p.free_shipping_threshold, p.default_lead_time_days,
                       p.max_wait_days, p.priority, p.active, p.notes,
                       CASE WHEN p.supplier_key IS NULL THEN false ELSE true END AS configured
                FROM stats
                JOIN dim_contact c ON c.key = stats.supplier_key
                LEFT JOIN supplier_replenishment_policies p
                  ON p.tenant_id = :tenant_id
                 AND p.supplier_key = stats.supplier_key
                 AND p.currency_code = :currency_code
                WHERE c.tenant_id = :tenant_id AND c.is_deleted = false
                ORDER BY c.name
                LIMIT 500
                """,
                {"currency_code": currency_code},
            ),
            "product_policies": self._rows(
                """
                SELECT p.supplier_key, p.product_key, p.currency_code,
                       c.name AS supplier, d.name AS product,
                       p.minimum_order_quantity, p.pack_size,
                       p.lead_time_days, p.max_wait_days,
                       p.is_preferred, p.active, p.notes
                FROM supplier_product_policies p
                JOIN dim_contact c ON c.key = p.supplier_key
                JOIN dim_product d ON d.key = p.product_key
                WHERE p.tenant_id = :tenant_id
                  AND c.tenant_id = :tenant_id
                  AND d.tenant_id = :tenant_id
                  AND p.currency_code = :currency_code
                ORDER BY c.name, d.name
                LIMIT 2000
                """,
                {"currency_code": currency_code},
            ),
        }

    def update_supplier_replenishment_policy(
        self,
        *,
        supplier_key: int,
        currency_code: str,
        minimum_order_amount: Decimal | None,
        shipping_cost: Decimal,
        free_shipping_threshold: Decimal | None,
        default_lead_time_days: int,
        max_wait_days: int,
        priority: int,
        active: bool,
        notes: str | None,
    ) -> dict[str, Any]:
        exists = self._one(
            "SELECT key FROM dim_contact WHERE tenant_id=:tenant_id "
            "AND key=:supplier_key AND is_deleted=false",
            {"supplier_key": supplier_key},
        )
        if exists is None:
            raise LookupError("Supplier not found")
        self._session.execute(
            text(
                """
                INSERT INTO supplier_replenishment_policies
                  (tenant_id, supplier_key, currency_code, minimum_order_amount,
                   shipping_cost, free_shipping_threshold, default_lead_time_days,
                   max_wait_days, priority, active, notes, updated_at)
                VALUES
                  (:tenant_id, :supplier_key, :currency_code, :minimum_order_amount,
                   :shipping_cost, :free_shipping_threshold, :default_lead_time_days,
                   :max_wait_days, :priority, :active, :notes, now())
                ON CONFLICT (tenant_id, supplier_key, currency_code) DO UPDATE SET
                  minimum_order_amount=EXCLUDED.minimum_order_amount,
                  shipping_cost=EXCLUDED.shipping_cost,
                  free_shipping_threshold=EXCLUDED.free_shipping_threshold,
                  default_lead_time_days=EXCLUDED.default_lead_time_days,
                  max_wait_days=EXCLUDED.max_wait_days,
                  priority=EXCLUDED.priority,
                  active=EXCLUDED.active,
                  notes=EXCLUDED.notes,
                  updated_at=now()
                """
            ),
            {
                "tenant_id": self._tenant_id,
                "supplier_key": supplier_key,
                "currency_code": currency_code.upper(),
                "minimum_order_amount": minimum_order_amount,
                "shipping_cost": shipping_cost,
                "free_shipping_threshold": free_shipping_threshold,
                "default_lead_time_days": default_lead_time_days,
                "max_wait_days": max_wait_days,
                "priority": priority,
                "active": active,
                "notes": notes,
            },
        )
        self._session.commit()
        return {"supplier_key": supplier_key, "currency_code": currency_code.upper()}

    def update_supplier_product_policy(
        self,
        *,
        supplier_key: int,
        product_key: int,
        currency_code: str,
        minimum_order_quantity: Decimal | None,
        pack_size: Decimal,
        lead_time_days: int | None,
        max_wait_days: int | None,
        is_preferred: bool,
        active: bool,
        notes: str | None,
    ) -> dict[str, Any]:
        supplier_exists = self._one(
            "SELECT key FROM dim_contact WHERE tenant_id=:tenant_id "
            "AND key=:supplier_key AND is_deleted=false",
            {"supplier_key": supplier_key},
        )
        product_exists = self._one(
            "SELECT key FROM dim_product WHERE tenant_id=:tenant_id "
            "AND key=:product_key AND is_deleted=false",
            {"product_key": product_key},
        )
        if supplier_exists is None or product_exists is None:
            raise LookupError("Supplier or product not found")
        currency = currency_code.upper()
        if is_preferred:
            self._session.execute(
                text(
                    """
                    UPDATE supplier_product_policies
                    SET is_preferred=false, updated_at=now()
                    WHERE tenant_id=:tenant_id AND product_key=:product_key
                      AND currency_code=:currency_code AND supplier_key<>:supplier_key
                    """
                ),
                {
                    "tenant_id": self._tenant_id,
                    "product_key": product_key,
                    "currency_code": currency,
                    "supplier_key": supplier_key,
                },
            )
        self._session.execute(
            text(
                """
                INSERT INTO supplier_product_policies
                  (tenant_id, supplier_key, product_key, currency_code,
                   minimum_order_quantity, pack_size, lead_time_days, max_wait_days,
                   is_preferred, active, notes, updated_at)
                VALUES
                  (:tenant_id, :supplier_key, :product_key, :currency_code,
                   :minimum_order_quantity, :pack_size, :lead_time_days, :max_wait_days,
                   :is_preferred, :active, :notes, now())
                ON CONFLICT (tenant_id, supplier_key, product_key, currency_code) DO UPDATE SET
                  minimum_order_quantity=EXCLUDED.minimum_order_quantity,
                  pack_size=EXCLUDED.pack_size,
                  lead_time_days=EXCLUDED.lead_time_days,
                  max_wait_days=EXCLUDED.max_wait_days,
                  is_preferred=EXCLUDED.is_preferred,
                  active=EXCLUDED.active,
                  notes=EXCLUDED.notes,
                  updated_at=now()
                """
            ),
            {
                "tenant_id": self._tenant_id,
                "supplier_key": supplier_key,
                "product_key": product_key,
                "currency_code": currency,
                "minimum_order_quantity": minimum_order_quantity,
                "pack_size": pack_size,
                "lead_time_days": lead_time_days,
                "max_wait_days": max_wait_days,
                "is_preferred": is_preferred,
                "active": active,
                "notes": notes,
            },
        )
        self._session.commit()
        return {
            "supplier_key": supplier_key,
            "product_key": product_key,
            "currency_code": currency,
        }

    def _replenishment_opportunities(
        self,
        filters: AnalyticsFilters,
        snapshot_run_id: Any,
    ) -> dict[str, list[dict[str, Any]]]:
        demand_start = min(filters.from_date, filters.to_date - timedelta(days=89))
        demand_filters = replace(filters, from_date=demand_start)
        demand_where, params = self._fact_where(
            demand_filters,
            alias="s",
            allow_seller=True,
            allow_status=True,
            allow_warehouse=False,
        )
        params["snapshot_run_id"] = snapshot_run_id
        rows = self._rows(
            f"""
            WITH stock AS (
              SELECT f.product_key,
                     sum(f.quantity_on_hand) AS quantity_on_hand,
                     sum(f.inventory_value) AS inventory_value
              FROM fact_inventory_snapshot f
              WHERE f.tenant_id = :tenant_id
                AND f.snapshot_run_id = :snapshot_run_id
                AND f.product_key IS NOT NULL
              GROUP BY f.product_key
            ), demand AS (
              SELECT s.product_key, COALESCE(sum(s.quantity), 0) AS units_90d
              FROM fact_sales_line s
              JOIN dim_date d ON d.date_key = s.date_key
              WHERE {demand_where} AND s.product_key IS NOT NULL
              GROUP BY s.product_key
            ), opportunities AS (
              SELECT p.key AS product_key, p.name, p.reference,
                     COALESCE(p.family_name, 'SIN FAMILIA') AS family,
                     stock.quantity_on_hand,
                     GREATEST(COALESCE(demand.units_90d, 0), 0) AS units_90d,
                     CASE
                       WHEN GREATEST(COALESCE(demand.units_90d, 0), 0) > 0
                       THEN stock.quantity_on_hand /
                         (GREATEST(COALESCE(demand.units_90d, 0), 0) / 90)
                     END AS coverage_days,
                     stock.inventory_value,
                     p.current_cost,
                     CASE
                       WHEN COALESCE(demand.units_90d, 0) <= 0 THEN 'slow'
                       ELSE 'excess'
                     END AS category
              FROM stock
              JOIN dim_product p ON p.key = stock.product_key
              LEFT JOIN demand ON demand.product_key = stock.product_key
              WHERE p.tenant_id = :tenant_id
                AND p.is_deleted = false
                AND stock.quantity_on_hand > 0
                AND (
                  COALESCE(demand.units_90d, 0) <= 0
                  OR stock.quantity_on_hand /
                    NULLIF(GREATEST(COALESCE(demand.units_90d, 0), 0) / 90, 0) >= 120
                )
            )
            SELECT *
            FROM opportunities
            ORDER BY CASE WHEN category = 'slow' THEN 1 ELSE 2 END,
                     inventory_value DESC NULLS LAST
            LIMIT 200
            """,
            params,
        )
        return {
            "excess_items": [row for row in rows if row["category"] == "excess"],
            "slow_items": [row for row in rows if row["category"] == "slow"],
        }

    def update_replenishment_action(
        self,
        *,
        product_key: int,
        status: str,
        note: str | None = None,
        snoozed_until: date | None = None,
    ) -> dict[str, Any]:
        allowed = {"pending", "reviewed", "snoozed", "purchased", "discarded"}
        if status not in allowed:
            raise ValueError("Invalid replenishment status")
        exists = self._one(
            "SELECT key FROM dim_product WHERE tenant_id=:tenant_id AND key=:product_key "
            "AND is_deleted=false",
            {"product_key": product_key},
        )
        if exists is None:
            raise LookupError("Product not found")
        self._session.execute(
            text(
                """
                INSERT INTO replenishment_item_actions
                  (tenant_id, product_key, status, note, snoozed_until, updated_at)
                VALUES
                  (:tenant_id, :product_key, :status, :note, :snoozed_until, now())
                ON CONFLICT (tenant_id, product_key) DO UPDATE SET
                  status=EXCLUDED.status, note=EXCLUDED.note,
                  snoozed_until=EXCLUDED.snoozed_until, updated_at=now()
                """
            ),
            {
                "tenant_id": self._tenant_id,
                "product_key": product_key,
                "status": status,
                "note": note,
                "snoozed_until": snoozed_until,
            },
        )
        self._session.commit()
        return {
            "product_key": product_key,
            "status": status,
            "note": note,
            "snoozed_until": snoozed_until,
        }

    def alerts(self) -> dict[str, Any]:
        today = datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()
        attention = self.inventory_attention(AnalyticsFilters(today, today), as_of=today)
        stockouts = [row for row in attention if row["kind"] == "stockout"]
        negative = [row for row in attention if row["kind"] == "negative"]
        idle = [row for row in attention if row["kind"] == "idle"]
        return {
            "summary": [
                {"label": label, "count": rows[0]["total_rows"]}
                for label, rows in (
                    ("Agotados con venta reciente", stockouts),
                    ("Inventario negativo", negative),
                    ("Referencias con stock sin venta reciente", idle),
                )
                if rows
            ],
            "stockouts": [{**row, "label": row["name"]} for row in stockouts],
            "negative_stock": [{**row, "label": row["name"]} for row in negative],
            "slow_stock": [{**row, "label": row["name"]} for row in idle],
        }

    def _stock_coverage(self) -> list[dict[str, Any]]:
        run = self._one("""SELECT r.id FROM inventory_snapshot_runs r
            WHERE r.tenant_id=:tenant_id AND r.status='succeeded'
              AND EXISTS (SELECT 1 FROM fact_inventory_snapshot f
                          WHERE f.tenant_id=r.tenant_id AND f.snapshot_run_id=r.id)
            ORDER BY r.finished_at DESC LIMIT 1""")
        if run is None:
            return []
        return self._rows(
            """WITH stock AS (SELECT product_key,sum(quantity_on_hand) quantity FROM fact_inventory_snapshot WHERE tenant_id=:tenant_id AND snapshot_run_id=:run GROUP BY product_key),
          sales AS (SELECT product_key,sum(quantity) quantity FROM fact_sales_line f JOIN dim_date d ON d.date_key=f.date_key WHERE f.tenant_id=:tenant_id AND f.is_deleted=false AND d.calendar_date>=current_date-interval '30 days' GROUP BY product_key)
          SELECT COALESCE(p.name,'Sin producto') label,stock.quantity,round(stock.quantity/nullif(sales.quantity/30,0),1) AS coverage_days
          FROM stock JOIN sales ON sales.product_key=stock.product_key LEFT JOIN dim_product p ON p.key=stock.product_key WHERE stock.quantity>0 ORDER BY coverage_days ASC NULLS LAST LIMIT 30""",
            {"run": run["id"]},
        )

    def _sales_kpis(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        params["monthly_target_cop"] = self._monthly_sales_target_cop
        return self._rows(
            f"""
            SELECT f.currency_code,
                   COALESCE(sum(f.net_sales_amount), 0) AS net_sales,
                   COALESCE(sum(f.quantity), 0) AS units,
                   count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice') AS invoice_documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='credit_note') AS credit_note_documents,
                   sum(f.quantity) / NULLIF(count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice'),0) AS units_per_transaction,
                   sum(f.net_sales_amount) /
                     NULLIF(count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice'),0) AS average_ticket,
                   sum(f.net_sales_amount) / NULLIF(sum(f.quantity), 0) AS average_unit_sale,
                   sum(f.cogs_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS cogs,
                   sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS gross_margin,
                   sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) / NULLIF(sum(f.net_sales_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')), 0) * 100 AS gross_margin_pct,
                   COALESCE(count(*) FILTER (WHERE f.cost_status IN ('costed', 'estimated'))::numeric /
                     NULLIF(count(*), 0) * 100, 0) AS cost_coverage_pct,
                   count(*) FILTER (WHERE f.cost_status = 'partial') AS partial_cost_lines,
                   count(*) FILTER (WHERE f.cost_status = 'unavailable') AS unavailable_cost_lines,
                   COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'invoice'), 0) AS invoice_sales,
                   COALESCE(sum(abs(f.net_sales_amount)) FILTER (WHERE f.cost_status IN ('costed','estimated')),0)
                     /NULLIF(sum(abs(f.net_sales_amount)),0)*100 AS cost_coverage_value_pct,
                   abs(COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'credit_note'), 0)) AS credit_note_amount,
                   COALESCE(abs(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'credit_note')) /
                     NULLIF(sum(f.net_sales_amount) FILTER (WHERE f.document_type = 'invoice'), 0) * 100, 0) AS credit_note_rate,
                   CASE WHEN f.currency_code = 'COP' THEN CAST(:monthly_target_cop AS numeric) END AS monthly_sales_target,
                   COALESCE(sum(f.net_sales_amount) /
                     NULLIF(:to_date - :from_date + 1, 0), 0) AS average_daily_sales,
                   CASE WHEN f.currency_code = 'COP' AND :monthly_target_cop IS NOT NULL THEN
                     CAST(:monthly_target_cop AS numeric) / NULLIF(EXTRACT(DAY FROM
                       (date_trunc('month', CAST(:to_date AS date)) + interval '1 month - 1 day')), 0)
                   END AS target_daily_sales,
                   CASE WHEN f.currency_code = 'COP' AND :monthly_target_cop IS NOT NULL THEN
                     COALESCE(sum(f.net_sales_amount) /
                       NULLIF(:to_date - :from_date + 1, 0), 0) /
                     NULLIF(CAST(:monthly_target_cop AS numeric) / NULLIF(EXTRACT(DAY FROM
                       (date_trunc('month', CAST(:to_date AS date)) + interval '1 month - 1 day')), 0), 0) * 100
                   END AS sales_pace_vs_target_pct
            FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
            WHERE {where}
            GROUP BY f.currency_code ORDER BY f.currency_code
            """,
            params,
        )

    def _customer_kpis(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            WITH filtered_documents AS (
              SELECT f.currency_code, f.contact_key, f.document_type, f.document_alegra_id,
                     min(d.calendar_date) AS document_date, sum(f.net_sales_amount) AS amount
              FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
              WHERE {where} AND f.contact_key IS NOT NULL
              GROUP BY f.currency_code, f.contact_key, f.document_type, f.document_alegra_id
            ), customer_period AS (
              SELECT currency_code, contact_key, count(*) AS documents, sum(amount) AS amount
              FROM filtered_documents
              GROUP BY currency_code, contact_key
            ), first_invoice AS (
              SELECT f.currency_code, f.contact_key, min(d.calendar_date) AS first_purchase_date
              FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
              WHERE f.tenant_id = :tenant_id AND f.is_deleted = false
                AND f.document_type = 'invoice' AND f.contact_key IS NOT NULL
              GROUP BY f.currency_code, f.contact_key
            ), ranked AS (
              SELECT cp.*, fi.first_purchase_date,
                     row_number() OVER (PARTITION BY cp.currency_code ORDER BY cp.amount DESC) AS customer_rank
              FROM customer_period cp
              LEFT JOIN first_invoice fi ON fi.currency_code = cp.currency_code AND fi.contact_key = cp.contact_key
            )
            SELECT currency_code, count(*) AS active_customers,
                   count(*) FILTER (WHERE documents >= 2) AS repeat_customers,
                   COALESCE(count(*) FILTER (WHERE documents >= 2)::numeric / NULLIF(count(*), 0) * 100, 0) AS repeat_customer_rate,
                   count(*) FILTER (WHERE first_purchase_date BETWEEN :from_date AND :to_date) AS new_customers,
                   COALESCE(sum(amount) FILTER (WHERE customer_rank <= 5) / NULLIF(sum(amount), 0) * 100, 0) AS top_5_customer_concentration
            FROM ranked
            GROUP BY currency_code ORDER BY currency_code
            """,
            params,
        )

    def _purchase_kpis(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=False, allow_status=True)
        return self._rows(
            f"""
            WITH filtered AS (
              SELECT f.currency_code, f.provider_key, f.document_alegra_id, f.quantity, f.purchase_amount
              FROM fact_purchase_line f JOIN dim_date d ON d.date_key = f.date_key
              WHERE {where}
            ), summary AS (
              SELECT currency_code, sum(purchase_amount) AS purchase_amount, sum(quantity) AS units,
                     count(DISTINCT document_alegra_id) AS documents, count(DISTINCT provider_key) AS suppliers
              FROM filtered GROUP BY currency_code
            ), supplier_spend AS (
              SELECT currency_code, provider_key, sum(purchase_amount) AS amount
              FROM filtered WHERE provider_key IS NOT NULL GROUP BY currency_code, provider_key
            ), ranked_suppliers AS (
              SELECT *, row_number() OVER (PARTITION BY currency_code ORDER BY amount DESC) AS supplier_rank
              FROM supplier_spend
            )
            SELECT s.currency_code, s.purchase_amount, s.units, s.documents, s.suppliers,
                   COALESCE(s.purchase_amount / NULLIF(s.documents, 0), 0) AS average_purchase_ticket,
                   COALESCE(s.purchase_amount / NULLIF(s.units, 0), 0) AS average_unit_cost,
                   COALESCE(sum(rs.amount) FILTER (WHERE rs.supplier_rank <= 5) /
                     NULLIF(s.purchase_amount, 0) * 100, 0) AS top_5_supplier_concentration
            FROM summary s LEFT JOIN ranked_suppliers rs ON rs.currency_code = s.currency_code
            GROUP BY s.currency_code, s.purchase_amount, s.units, s.documents, s.suppliers
            ORDER BY s.currency_code
            """,
            params,
        )

    def _inventory_kpis(self, filters: AnalyticsFilters) -> dict[str, list[dict[str, Any]]]:
        run = self._one(
            """SELECT r.id FROM inventory_snapshot_runs r
            WHERE r.tenant_id=:tenant_id AND r.status='succeeded'
              AND EXISTS (SELECT 1 FROM fact_inventory_snapshot f
                          WHERE f.tenant_id=r.tenant_id AND f.snapshot_run_id=r.id)
            ORDER BY r.finished_at DESC LIMIT 1"""
        )
        empty = {"inventory": [], "low_coverage": [], "excess_coverage": [], "slow_inventory": []}
        if run is None:
            return empty
        stock_clauses = [
            "f.tenant_id = :tenant_id",
            "f.snapshot_run_id = :snapshot_run_id",
            "f.product_key IS NOT NULL",
        ]
        params: dict[str, Any] = {
            "snapshot_run_id": run["id"],
            "from_date": filters.from_date,
            "to_date": filters.to_date,
        }
        if filters.product_key is not None:
            stock_clauses.append("f.product_key = :product_key")
            params["product_key"] = filters.product_key
        if filters.warehouse_key is not None:
            stock_clauses.append("f.warehouse_key = :warehouse_key")
            params["warehouse_key"] = filters.warehouse_key
        stock_where = " AND ".join(stock_clauses)
        demand_where, demand_params = self._fact_where(
            filters, alias="s", allow_seller=True, allow_status=True, allow_warehouse=False
        )
        params.update(demand_params)
        base = f"""
            WITH stock AS (
              SELECT f.product_key, sum(f.quantity_on_hand) AS quantity_on_hand,
                     sum(f.inventory_value) AS inventory_value
              FROM fact_inventory_snapshot f WHERE {stock_where}
              GROUP BY f.product_key
            ), demand AS (
              SELECT s.product_key, sum(s.quantity) AS units_sold
              FROM fact_sales_line s JOIN dim_date d ON d.date_key = s.date_key
              WHERE {demand_where} AND s.product_key IS NOT NULL
              GROUP BY s.product_key
            ), coverage AS (
              SELECT stock.product_key, stock.quantity_on_hand, stock.inventory_value,
                     COALESCE(demand.units_sold, 0) AS period_units_sold,
                     CASE WHEN COALESCE(demand.units_sold, 0) > 0
                       THEN round(stock.quantity_on_hand /
                         (demand.units_sold / (:to_date - :from_date + 1)), 1) END AS coverage_days
              FROM stock LEFT JOIN demand ON demand.product_key = stock.product_key
            )
        """
        return {
            "inventory": self._rows(
                base
                + """
                SELECT count(*) AS products, COALESCE(sum(quantity_on_hand), 0) AS units,
                       COALESCE(sum(inventory_value), 0) AS inventory_value,
                       count(*) FILTER (WHERE quantity_on_hand <= 0) AS unavailable_products,
                       count(*) FILTER (WHERE quantity_on_hand < 0) AS negative_products,
                       count(*) FILTER (WHERE coverage_days > 0 AND coverage_days < 14) AS low_coverage_products,
                       count(*) FILTER (WHERE coverage_days >= 120) AS excess_coverage_products,
                       count(*) FILTER (WHERE quantity_on_hand > 0 AND period_units_sold <= 0) AS no_demand_products,
                       COALESCE(sum(inventory_value) FILTER (WHERE quantity_on_hand > 0 AND period_units_sold <= 0), 0) AS no_demand_value
                FROM coverage
                """,
                params,
            ),
            "low_coverage": self._rows(
                base
                + """
                SELECT COALESCE(p.name, 'Sin producto') AS label, coverage.quantity_on_hand,
                       coverage.period_units_sold, coverage.coverage_days, coverage.inventory_value
                FROM coverage LEFT JOIN dim_product p ON p.key = coverage.product_key
                WHERE coverage.coverage_days > 0 AND coverage.coverage_days < 14
                ORDER BY coverage.coverage_days ASC, coverage.period_units_sold DESC LIMIT 30
                """,
                params,
            ),
            "excess_coverage": self._rows(
                base
                + """
                SELECT COALESCE(p.name, 'Sin producto') AS label, coverage.quantity_on_hand,
                       coverage.period_units_sold, coverage.coverage_days, coverage.inventory_value
                FROM coverage LEFT JOIN dim_product p ON p.key = coverage.product_key
                WHERE coverage.coverage_days >= 120
                ORDER BY coverage.inventory_value DESC NULLS LAST LIMIT 30
                """,
                params,
            ),
            "slow_inventory": self._rows(
                base
                + """
                SELECT COALESCE(p.name, 'Sin producto') AS label, coverage.quantity_on_hand,
                       coverage.period_units_sold, coverage.inventory_value
                FROM coverage LEFT JOIN dim_product p ON p.key = coverage.product_key
                WHERE coverage.quantity_on_hand > 0 AND coverage.period_units_sold <= 0
                ORDER BY coverage.inventory_value DESC NULLS LAST LIMIT 30
                """,
                params,
            ),
        }

    def _inventory_snapshot(self, filters: AnalyticsFilters) -> dict[str, Any]:
        run = self._one(
            """
            SELECT r.id, r.finished_at FROM inventory_snapshot_runs r
            WHERE r.tenant_id = :tenant_id AND r.status = 'succeeded'
              AND EXISTS (SELECT 1 FROM fact_inventory_snapshot f
                          WHERE f.tenant_id=r.tenant_id AND f.snapshot_run_id=r.id)
            ORDER BY r.finished_at DESC LIMIT 1
            """
        )
        if run is None:
            return {
                "captured_at": None,
                "summary": [],
                "by_product": [],
                "by_warehouse": [],
                "items": [],
            }
        clauses = ["f.tenant_id = :tenant_id", "f.snapshot_run_id = :snapshot_run_id"]
        params: dict[str, Any] = {"snapshot_run_id": run["id"]}
        if filters.product_key is not None:
            clauses.append("f.product_key = :product_key")
            params["product_key"] = filters.product_key
        if filters.warehouse_key is not None:
            clauses.append("f.warehouse_key = :warehouse_key")
            params["warehouse_key"] = filters.warehouse_key
        if filters.family is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM dim_product p WHERE p.key=f.product_key "
                "AND p.tenant_id=f.tenant_id AND COALESCE(p.family_name,'SIN FAMILIA')=:family)"
            )
            params["family"] = filters.family
        where = " AND ".join(clauses)
        return {
            "captured_at": run["finished_at"],
            "summary": self._rows(
                f"""
                SELECT count(DISTINCT f.product_key) AS products,
                       COALESCE(sum(f.quantity_on_hand), 0) AS units,
                       sum(f.inventory_value) AS inventory_value,
                       count(*) FILTER (WHERE f.unit_cost IS NULL) AS observations_without_cost
                FROM fact_inventory_snapshot f WHERE {where}
                HAVING count(*) > 0
                """,
                params,
            ),
            "by_product": self._rows(
                f"""
                SELECT COALESCE(p.name, 'Sin producto') AS label, COALESCE(sum(f.quantity_on_hand), 0) AS quantity,
                       COALESCE(sum(f.inventory_value), 0) AS inventory_value
                FROM fact_inventory_snapshot f
                LEFT JOIN dim_product p ON p.key = f.product_key
                WHERE {where} GROUP BY label ORDER BY quantity DESC LIMIT 50
                """,
                params,
            ),
            "by_warehouse": self._rows(
                f"""
                SELECT COALESCE(w.name, 'Sin bodega') AS label, COALESCE(sum(f.quantity_on_hand), 0) AS quantity,
                       COALESCE(sum(f.inventory_value), 0) AS inventory_value
                FROM fact_inventory_snapshot f
                LEFT JOIN dim_warehouse w ON w.key = f.warehouse_key
                WHERE {where} GROUP BY label ORDER BY quantity DESC
                """,
                params,
            ),
            "items": self._rows(
                f"""
                SELECT f.product_key,p.reference,COALESCE(p.name, 'Sin producto') AS product,
                       COALESCE(w.name, 'Sin bodega') AS warehouse,
                       f.quantity_on_hand, f.unit_cost, f.inventory_value
                FROM fact_inventory_snapshot f
                LEFT JOIN dim_product p ON p.key = f.product_key
                LEFT JOIN dim_warehouse w ON w.key = f.warehouse_key
                WHERE {where} ORDER BY f.quantity_on_hand ASC, product LIMIT 100
                """,
                params,
            ),
        }

    def refresh_status(self) -> dict[str, Any]:
        result = self._one(
            """
            SELECT mart.id, mart.status, mart.started_at, mart.finished_at,
                   mart.records_written, mart.error_message,
                   cost.id AS cost_run_id, cost.status AS cost_status,
                   cost.finished_at AS cost_finished_at
            FROM mart_refresh_runs mart
            LEFT JOIN LATERAL (
              SELECT cost_run.id, cost_run.status, cost_run.finished_at
              FROM sales_cost_allocation_runs cost_run
              WHERE cost_run.tenant_id = mart.tenant_id
              ORDER BY cost_run.started_at DESC LIMIT 1
            ) cost ON true
            WHERE mart.tenant_id = :tenant_id AND mart.status = 'succeeded'
            ORDER BY mart.started_at DESC LIMIT 1
            """
        )
        if result is None:
            return {"status": "never_run", "is_stale": True}
        return {
            **result,
            "is_stale": nightly_data_is_stale(result["finished_at"]),
            "cost_is_stale": result["cost_status"] not in {"succeeded", "skipped"}
            or nightly_data_is_stale(result["cost_finished_at"]),
        }

    def _sales_metrics(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            SELECT f.currency_code, COALESCE(sum(f.net_sales_amount), 0) AS net_sales,
                   COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type='invoice'), 0) AS invoice_sales,
                   abs(COALESCE(sum(f.net_sales_amount) FILTER (WHERE f.document_type='credit_note'), 0)) AS credit_note_amount,
                   COALESCE(sum(f.quantity), 0) AS units,
                   count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice') AS invoice_documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='credit_note') AS credit_note_documents,
                   sum(f.net_sales_amount) /
                     NULLIF(count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice'),0) AS average_ticket,
                   sum(f.cogs_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS cogs,
                   sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS gross_margin,
                   sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) / NULLIF(sum(f.net_sales_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')), 0) * 100 AS gross_margin_pct,
                   count(*) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS costed_lines,
                   count(*) FILTER (WHERE f.cost_status = 'partial') AS partial_cost_lines,
                   count(*) FILTER (WHERE f.cost_status = 'unavailable') AS unavailable_cost_lines,
                   COALESCE(count(*) FILTER (WHERE f.cost_status IN ('costed', 'estimated'))::numeric /
                     NULLIF(count(*), 0) * 100, 0) AS cost_coverage_pct,
                   COALESCE(sum(abs(f.net_sales_amount)) FILTER (WHERE f.cost_status IN ('costed','estimated')),0)
                     /NULLIF(sum(abs(f.net_sales_amount)),0)*100 AS cost_coverage_value_pct
            FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
            WHERE {where} GROUP BY f.currency_code ORDER BY f.currency_code
            """,
            params,
        )

    def _sales_series(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        granularity = "month" if (filters.to_date - filters.from_date).days > 92 else "day"
        period = (
            "date_trunc('month', d.calendar_date)::date"
            if granularity == "month"
            else "d.calendar_date"
        )
        return self._rows(
            f"""
            SELECT {period} AS period, f.currency_code,
                   COALESCE(sum(f.net_sales_amount), 0) AS amount,
                   sum(f.cogs_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS cogs,
                   sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS gross_margin
            FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
            WHERE {where} GROUP BY period, f.currency_code ORDER BY period, f.currency_code
            """,
            params,
        )

    def _sales_by_hour(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            WITH business_hours AS (
                SELECT generate_series({BUSINESS_OPEN_HOUR}, {BUSINESS_CLOSE_HOUR - 1}) AS hour
            ),
            currencies AS (
                SELECT DISTINCT f.currency_code
                FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} AND f.currency_code IS NOT NULL
            ),
            hourly AS (
                SELECT f.sale_hour_local AS hour,
                       f.currency_code,
                       COALESCE(sum(f.net_sales_amount), 0) AS amount,
                       COALESCE(sum(f.quantity), 0) AS units,
                       count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents
                FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where}
                  AND f.issued_at IS NOT NULL
                  AND f.sale_hour_local >= {BUSINESS_OPEN_HOUR}
                  AND f.sale_hour_local < {BUSINESS_CLOSE_HOUR}
                GROUP BY f.sale_hour_local, f.currency_code
            )
            SELECT business_hours.hour,
                   lpad(business_hours.hour::text, 2, '0') || chr(58) || '00' AS period,
                   currencies.currency_code,
                   COALESCE(hourly.amount, 0) AS amount,
                   COALESCE(hourly.units, 0) AS units,
                   COALESCE(hourly.documents, 0) AS documents
            FROM business_hours CROSS JOIN currencies
            LEFT JOIN hourly
              ON hourly.hour = business_hours.hour
             AND hourly.currency_code = currencies.currency_code
            ORDER BY business_hours.hour, currencies.currency_code
            """,
            params,
        )

    def _sales_by_weekday(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            WITH weekdays AS (
                SELECT generate_series(1, 7) AS weekday_number
            ),
            currencies AS (
                SELECT DISTINCT f.currency_code
                FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} AND f.currency_code IS NOT NULL
            ),
            daily AS (
                SELECT d.day_of_week AS weekday_number,
                       f.currency_code,
                       COALESCE(sum(f.net_sales_amount), 0) AS amount,
                       COALESCE(sum(f.quantity), 0) AS units,
                       count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents
                FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where}
                  AND f.issued_at IS NOT NULL
                  AND f.sale_hour_local >= {BUSINESS_OPEN_HOUR}
                  AND f.sale_hour_local < {BUSINESS_CLOSE_HOUR}
                GROUP BY d.day_of_week, f.currency_code
            )
            SELECT weekdays.weekday_number,
                   CASE weekdays.weekday_number
                     WHEN 1 THEN 'lunes'
                     WHEN 2 THEN 'martes'
                     WHEN 3 THEN 'miercoles'
                     WHEN 4 THEN 'jueves'
                     WHEN 5 THEN 'viernes'
                     WHEN 6 THEN 'sabado'
                     WHEN 7 THEN 'domingo'
                   END AS weekday,
                   currencies.currency_code,
                   COALESCE(daily.amount, 0) AS amount,
                   COALESCE(daily.units, 0) AS units,
                   COALESCE(daily.documents, 0) AS documents
            FROM weekdays CROSS JOIN currencies
            LEFT JOIN daily
              ON daily.weekday_number = weekdays.weekday_number
             AND daily.currency_code = currencies.currency_code
            ORDER BY weekdays.weekday_number, currencies.currency_code
            """,
            params,
        )

    def _sales_by_weekday_hour(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            WITH weekdays AS (
                SELECT generate_series(1, 7) AS weekday_number
            ),
            business_hours AS (
                SELECT generate_series({BUSINESS_OPEN_HOUR}, {BUSINESS_CLOSE_HOUR - 1}) AS hour
            ),
            currencies AS (
                SELECT DISTINCT f.currency_code
                FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where} AND f.currency_code IS NOT NULL
            ),
            hourly AS (
                SELECT d.day_of_week AS weekday_number,
                       f.sale_hour_local AS hour,
                       f.currency_code,
                       COALESCE(sum(f.net_sales_amount), 0) AS amount,
                       COALESCE(sum(f.quantity), 0) AS units,
                       count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents
                FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
                WHERE {where}
                  AND f.issued_at IS NOT NULL
                  AND f.sale_hour_local >= {BUSINESS_OPEN_HOUR}
                  AND f.sale_hour_local < {BUSINESS_CLOSE_HOUR}
                GROUP BY d.day_of_week, f.sale_hour_local, f.currency_code
            )
            SELECT weekdays.weekday_number,
                   CASE weekdays.weekday_number
                     WHEN 1 THEN 'lunes'
                     WHEN 2 THEN 'martes'
                     WHEN 3 THEN 'miercoles'
                     WHEN 4 THEN 'jueves'
                     WHEN 5 THEN 'viernes'
                     WHEN 6 THEN 'sabado'
                     WHEN 7 THEN 'domingo'
                   END AS weekday,
                   business_hours.hour,
                   lpad(business_hours.hour::text, 2, '0') || chr(58) || '00' AS period,
                   currencies.currency_code,
                   COALESCE(hourly.amount, 0) AS amount,
                   COALESCE(hourly.units, 0) AS units,
                   COALESCE(hourly.documents, 0) AS documents
            FROM weekdays CROSS JOIN business_hours CROSS JOIN currencies
            LEFT JOIN hourly
              ON hourly.weekday_number = weekdays.weekday_number
             AND hourly.hour = business_hours.hour
             AND hourly.currency_code = currencies.currency_code
            ORDER BY weekdays.weekday_number, business_hours.hour, currencies.currency_code
            """,
            params,
        )

    def _sales_time_coverage(self, filters: AnalyticsFilters) -> list[dict[str, Any]]:
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            SELECT f.currency_code,
                   count(*) AS lines,
                   count(*) FILTER (WHERE f.issued_at IS NOT NULL) AS lines_with_time,
                   count(*) FILTER (WHERE f.issued_at IS NULL) AS lines_without_time,
                   count(DISTINCT (f.document_type, f.document_alegra_id)) AS documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='invoice') AS invoice_documents,
                   count(DISTINCT f.document_alegra_id) FILTER (WHERE f.document_type='credit_note') AS credit_note_documents,
                   count(DISTINCT (f.document_type, f.document_alegra_id))
                     FILTER (WHERE f.issued_at IS NOT NULL) AS documents_with_time,
                   count(*) FILTER (
                     WHERE f.issued_at IS NOT NULL
                       AND (f.sale_hour_local < {BUSINESS_OPEN_HOUR}
                            OR f.sale_hour_local >= {BUSINESS_CLOSE_HOUR})
                   ) AS lines_outside_business_hours,
                   count(DISTINCT (f.document_type, f.document_alegra_id)) FILTER (
                     WHERE f.issued_at IS NOT NULL
                       AND (f.sale_hour_local < {BUSINESS_OPEN_HOUR}
                            OR f.sale_hour_local >= {BUSINESS_CLOSE_HOUR})
                   ) AS documents_outside_business_hours,
                   COALESCE(sum(f.net_sales_amount) FILTER (
                     WHERE f.issued_at IS NOT NULL
                       AND (f.sale_hour_local < {BUSINESS_OPEN_HOUR}
                            OR f.sale_hour_local >= {BUSINESS_CLOSE_HOUR})
                   ), 0) AS amount_outside_business_hours
            FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
            WHERE {where}
            GROUP BY f.currency_code
            ORDER BY f.currency_code
            """,
            params,
        )

    def _sales_breakdown(self, filters: AnalyticsFilters, kind: str) -> list[dict[str, Any]]:
        columns = {
            "product": (
                "LEFT JOIN dim_product dimension ON dimension.key = f.product_key",
                "dimension.name",
            ),
            "seller": (
                "LEFT JOIN dim_seller dimension ON dimension.key = f.seller_key",
                "dimension.name",
            ),
            "warehouse": (
                "LEFT JOIN dim_warehouse dimension ON dimension.key = f.warehouse_key",
                "dimension.name",
            ),
            "customer": (
                "LEFT JOIN dim_contact dimension ON dimension.key = f.contact_key",
                "dimension.name",
            ),
            "status": ("", "f.document_status"),
        }
        join, label = columns[kind]
        where, params = self._fact_where(filters, alias="f", allow_seller=True, allow_status=True)
        return self._rows(
            f"""
            SELECT COALESCE({label}, 'Sin dato') AS label, f.currency_code,
                   COALESCE(sum(f.net_sales_amount), 0) AS amount,
                   COALESCE(sum(f.quantity), 0) AS quantity,
                   sum(f.cogs_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS cogs,
                   sum(f.margin_amount) FILTER (WHERE f.cost_status IN ('costed', 'estimated')) AS gross_margin
            FROM fact_sales_line f JOIN dim_date d ON d.date_key = f.date_key
            {join}
            WHERE {where} GROUP BY label, f.currency_code
            ORDER BY amount DESC LIMIT 15
            """,
            params,
        )

    def _fact_where(
        self,
        filters: AnalyticsFilters,
        *,
        alias: str,
        allow_seller: bool,
        allow_status: bool,
        allow_currency: bool = True,
        allow_product: bool = True,
        allow_warehouse: bool = True,
        allow_provider: bool = False,
        allow_family: bool = True,
    ) -> tuple[str, dict[str, Any]]:
        clauses = [
            f"{alias}.tenant_id = :tenant_id",
            f"{alias}.is_deleted = false",
            "d.calendar_date >= :from_date",
            "d.calendar_date <= :to_date",
        ]
        params: dict[str, Any] = {
            "tenant_id": self._tenant_id,
            "from_date": filters.from_date,
            "to_date": filters.to_date,
        }
        if allow_status and filters.metric_scope == "commercial":
            clauses.append(f"{alias}.document_status IN ('open','closed')")
        for column, value, allowed in (
            ("currency_code", filters.currency, allow_currency),
            ("product_key", filters.product_key, allow_product),
            ("seller_key", filters.seller_key, allow_seller),
            ("warehouse_key", filters.warehouse_key, allow_warehouse),
            ("document_status", filters.document_status, allow_status),
            ("provider_key", filters.provider_key, allow_provider),
        ):
            if value is not None and allowed:
                parameter = column
                clauses.append(f"{alias}.{column} = :{parameter}")
                params[parameter] = value
        if filters.family is not None and allow_family:
            clauses.append(
                f"EXISTS (SELECT 1 FROM dim_product family_product "
                f"WHERE family_product.key = {alias}.product_key "
                "AND family_product.tenant_id = :tenant_id "
                "AND COALESCE(family_product.family_name, 'SIN FAMILIA') = :family)"
            )
            params["family"] = filters.family
        return " AND ".join(clauses), params

    def _dimension_options(self, table: str) -> list[dict[str, Any]]:
        return self._rows(
            f"""
            SELECT key AS value, name AS label FROM {table}
            WHERE tenant_id = :tenant_id AND is_deleted = false ORDER BY name LIMIT 500
            """
        )

    def _rows(self, statement: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        values = {"tenant_id": self._tenant_id} | (params or {})
        return [dict(row) for row in self._session.execute(text(statement), values).mappings()]

    def _one(self, statement: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        rows = self._rows(statement, params)
        return rows[0] if rows else None


def _filter_period_summary(filters: AnalyticsFilters) -> dict[str, Any]:
    return {
        "from_date": filters.from_date,
        "to_date": filters.to_date,
        "days": (filters.to_date - filters.from_date).days + 1,
        "currency": filters.currency,
    }
