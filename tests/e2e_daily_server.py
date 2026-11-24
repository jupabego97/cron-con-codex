"""Isolated SQLite reader for browser tests; uses no database or provider settings."""

import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from fastapi.testclient import TestClient

from app.core.business_time import business_today
from app.daily_report import create_app


def main():
    if os.environ.get("APP_ENV") != "test":
        raise RuntimeError("The reader browser fixture requires APP_ENV=test")
    with TemporaryDirectory(prefix="retail-pulse-test-") as directory:
        token = "test-pulse-publisher-token-" * 2
        app = create_app(
            state_path=Path(directory) / "reader.sqlite",
            password="browser-test-password",
            publish_token=token,
            webhook_token="test-webhook-credential",
            tenant_slug="shop",
        )
        stamp = datetime.now(UTC).isoformat()
        with TestClient(app) as client:
            response = client.put(
                "/internal/pulse",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "as_of_date": business_today().isoformat(),
                    "generated_at": stamp,
                    "data_at": stamp,
                    "period_from": "2026-11-01",
                    "period_to": "2026-11-22",
                    "previous_from": "2026-10-01",
                    "previous_to": "2026-10-22",
                    "sales": [{
                        "currency_code": "COP", "net_sales": "3000000",
                        "previous_net_sales": "2500000", "invoices": 12,
                        "average_ticket": "250000", "gross_margin_pct": "16.5",
                        "cost_coverage_value_pct": "91",
                    }],
                    "attention": {
                        "overdue_orders": 3, "overdue_repairs": 0, "stockouts": 0,
                        "negative_stock": 0, "idle_stock": 0,
                    },
                },
            )
            response.raise_for_status()
        uvicorn.run(app, host="127.0.0.1", port=8892, access_log=False)


if __name__ == "__main__":
    main()
