import { expect, test } from "@playwright/test";

test("abre, pagina y busca en los agotados fuera de los prioritarios", async ({ page }) => {
  const rows = Array.from({ length: 35 }, (_, index) => ({
    kind: "stockout",
    total_rows: 35,
    product_key: index + 1,
    name: `Producto de prueba ${index + 1}`,
    reference: `INV-${index + 1}`,
    quantity: 0,
    units_90d: 35 - index,
    inventory_value: 0,
  }));
  let fullRequests = 0;
  await page.route(/\/api\/v1\/analytics\/inventory(?:\?.*)?$/, (route) =>
    route.fulfill({ json: {
      snapshot: { captured_at: "2026-11-25T07:21:00Z" },
      attention: rows.slice(0, 15),
    }}),
  );
  await page.route("**/api/v1/analytics/inventory/attention?*", (route) => {
    fullRequests += 1;
    const params = new URL(route.request().url()).searchParams;
    expect(params.get("kind")).toBe("stockout");
    const offset = Number(params.get("offset"));
    const search = params.get("search")?.toLowerCase();
    const matches = rows.filter((row) => !search || row.reference.toLowerCase().includes(search));
    return route.fulfill({ json: {
      items: matches.slice(offset, offset + 30), total: matches.length, offset, limit: 30,
    }});
  });
  await page.goto("/?tab=inventory&view=stockout");
  await page.getByLabel("Contraseña").fill("browser-test-password");
  await page.getByRole("button", { name: "Ingresar", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Agotados con demanda · hasta 15 prioritarios" })).toBeVisible();
  expect(fullRequests).toBe(0);
  await page.getByRole("button", { name: "Ver los 35", exact: true }).click();
  await expect(page.getByText("Mostrando 1–30 de 35")).toBeVisible();
  await page.getByRole("button", { name: "Siguiente", exact: true }).click();
  await expect(page.getByText("Mostrando 31–35 de 35")).toBeVisible();
  await page.getByLabel("Buscar por nombre o referencia").fill("inv-35");
  await page.getByRole("button", { name: "Buscar", exact: true }).click();
  await expect(page.getByText("Mostrando 1–1 de 1")).toBeVisible();
  await expect(page.getByRole("button", { name: "Producto de prueba 35", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Volver a prioritarios", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Agotados con demanda · hasta 15 prioritarios" })).toBeVisible();
});
