from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_operations_postgres as fixtures
from app.api.analytics import router
from app.api.dashboard import require_dashboard_session
from app.core.business_time import business_today
from app.db.models import InventorySnapshot, InventorySnapshotRun
from app.db.session import get_db_session
from app.domain.batch_repository import persist_resource_batch
from app.services.analytics_mart import AnalyticsMartService

db = fixtures.db


def test_attention_api_paginates_same_ranking_and_searches_full_catalog(db):
    session, tenant = db
    now = datetime.now(UTC)
    yesterday = (business_today() - timedelta(days=1)).isoformat()
    products = [
        {"id": str(i), "name": f"Artículo {i:02d}", "reference": f"REF-{i:02d}"}
        for i in range(1, 36)
    ]
    persist_resource_batch(session, tenant_id=tenant, resource="item", payloads=products)
    persist_resource_batch(
        session, tenant_id=tenant, resource="warehouse", payloads=[{"id": "W", "name": "Bodega"}],
    )
    persist_resource_batch(
        session, tenant_id=tenant, resource="invoice", payloads=[{
            "id": "S", "date": yesterday, "status": "open", "currency": {"code": "COP"},
            "items": [
                {"id": str(i), "name": f"Artículo {i:02d}", "quantity": 36-i, "price": 100}
                for i in range(1, 36)
            ],
        }],
    )
    run = InventorySnapshotRun(
        tenant_id=tenant, status="succeeded", records_written=35, finished_at=now,
    )
    session.add(run)
    session.flush()
    session.add_all([
        InventorySnapshot(
            tenant_id=tenant, snapshot_run_id=run.id, captured_at=now,
            warehouse_alegra_id="W", item_alegra_id=item["id"], item_name=item["name"],
            quantity_on_hand=0, unit_cost=100, payload={"id": item["id"]},
        )
        for item in products
    ])
    session.commit()
    AnalyticsMartService(session=session).refresh(tenant_id=tenant)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_dashboard_session] = lambda: tenant
    app.dependency_overrides[get_db_session] = lambda: session
    root = "/api/v1/analytics/inventory"
    with TestClient(app) as client:
        preview = client.get(root).json()["attention"]
        assert len(preview) == 15
        assert preview[0]["total_rows"] == 35
        first = client.get(root + "/attention", params={"kind": "stockout"}).json()
        second = client.get(
            root + "/attention", params={"kind": "stockout", "offset": 30}
        ).json()
        assert first["total"] == second["total"] == 35
        assert len(first["items"]) == 30 and len(second["items"]) == 5
        assert first["items"][:15] == preview
        assert len({r["product_key"] for r in first["items"] + second["items"]}) == 35
        for term in ("ref-35", "artículo 35"):
            match = client.get(
                root + "/attention", params={"kind": "stockout", "search": term}
            ).json()
            assert match["total"] == 1
            assert match["items"][0]["reference"] == "REF-35"
        assert client.get(
            root + "/attention", params={"kind": "stockout", "search": "%"}
        ).json()["total"] == 0
        assert client.get(
            root + "/attention", params={"kind": "negative"}
        ).json()["total"] == 0
        assert client.get(
            root + "/attention", params={"kind": "stockout", "limit": 101}
        ).status_code == 422
