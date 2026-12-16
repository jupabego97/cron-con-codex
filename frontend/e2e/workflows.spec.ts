import { expect, test } from "@playwright/test";

test("acceso inválido, API caída, recuperación y catálogo vacío", async ({
  page,
}) => {
  await page.goto("/?tab=purchase-recommendations");
  await page.getByLabel("Contraseña").fill("wrong");
  await page.getByRole("button", { name: "Ingresar", exact: true }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByLabel("Contraseña").fill("browser-test-password");
  await page.getByRole("button", { name: "Ingresar", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Reponer", exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Fecha de corte")).toBeVisible();
  await expect(page.getByLabel("Vendedor", { exact: true })).toHaveCount(0);
  await page.route("**/api/v1/operations/products?*", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: "Fallo controlado de prueba" }),
    }),
  );
  await page.getByRole("button", { name: "Existencias", exact: true }).click();
  await page.getByRole("button", { name: "Productos", exact: true }).click();
  await expect(page.getByRole("alert")).toHaveText(
    "Fallo controlado de prueba",
  );
  await page.unroute("**/api/v1/operations/products?*");
  await page
    .getByLabel("Buscar nombre o referencia")
    .fill("no-such-product-zzzz");
  await expect(
    page.getByText("Sin registros para este criterio.", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("login → consultas reales → captura auditada de los módulos", async ({
  page,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("response", (response) => {
    if (response.url().includes("/api/v1/") && response.status() >= 500)
      errors.push(`${response.status()} ${response.url()}`);
  });
  await page.goto("/?tab=today");
  await page.getByLabel("Contraseña").fill("browser-test-password");
  await page.getByRole("button", { name: "Ingresar", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Pulso del negocio" }),
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: "Cómo va el mes" })).toBeVisible();
  await page.getByRole("button", { name: "Existencias", exact: true }).click();
  await page.getByRole("button", { name: "Productos", exact: true }).click();
  await page
    .getByRole("button", { name: "Computador de prueba", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Indicadores", exact: true }),
  ).toBeVisible();
  await page
    .getByText("Ciclo comercial y primera disponibilidad", { exact: true })
    .click();
  await page.getByLabel("Ciclo", { exact: true }).selectOption("on_request");
  await page
    .getByRole("button", { name: "Guardar perfil", exact: true })
    .click();
  await expect(
    page.getByText("Guardado correctamente.", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Abastecimiento", exact: true }).click();
  await page.getByLabel("Buscar proveedor").fill("sin compras");
  await expect(page.getByRole("button", { name: "Proveedor de prueba", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Proveedor sin compras", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Qué comprar" })).toBeVisible();
  await expect(page.getByText("Sin referencias vinculadas en esta moneda.")).toBeVisible();
  await page.getByRole("button", { name: "Todos los proveedores" }).click();
  await page.getByRole("button", { name: "Proveedor de prueba", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Qué comprar" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Tiempo entre pedidos" })).toBeVisible();
  await expect(page.getByLabel("Alcance de ventas")).toBeVisible();
  await page.getByText("Comparar las dos recomendaciones con ventas históricas").click();
  await expect(page.getByText(/Faltan capturas históricas/)).toBeVisible();
  await page.getByText(/^Pedido PO ·/).click();
  await expect(page.getByText("Computador de prueba ·")).toContainText("4 u.");
  await page.getByRole("button", { name: "Historial del proveedor" }).click();
  await expect(page.getByRole("heading", {
    name: "Referencias compradas a este proveedor",
  })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Último costo" })).toBeVisible();
  await page.getByRole("button", { name: "Pedidos", exact: true }).click();
  await expect(page.getByRole("button", { name: "Pendientes de recibir" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "PO", exact: true }).click();
  await page.getByLabel("Estado", { exact: true }).selectOption("confirmed");
  await page.getByRole("button", { name: "Guardar seguimiento" }).click();
  await expect(
    page.getByText("Guardado correctamente.", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Finanzas", exact: true }).click();
  await page.getByText("Certificar saldo de cierre", { exact: true }).click();
  const today = new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Bogota",
  }).format(new Date());
  await page.getByLabel("Fecha de cierre", { exact: true }).fill(today);
  await page
    .getByLabel("Saldo real al cierre", { exact: false })
    .fill("5000000");
  await page
    .getByRole("button", { name: "Certificar saldo", exact: true })
    .click();
  await expect(
    page.getByText("Guardado correctamente.", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Operación", exact: true }).click();
  await page
    .getByText("Recibir equipo / registrar garantía", { exact: true })
    .click();
  await page.getByLabel("Cliente", { exact: true }).fill("Cliente navegador");
  const device = `Equipo ${testInfo.project.name} ${Date.now()}`;
  await page.getByLabel("Equipo / modelo", { exact: true }).fill(device);
  await page.getByLabel("Falla reportada", { exact: true }).fill("No enciende");
  await page.getByLabel("Recibido el", { exact: true }).fill(today);
  await page
    .getByRole("button", { name: "Recibir equipo", exact: true })
    .click();
  await page.getByRole("button", { name: device, exact: true }).click();
  await expect(
    page.getByText("Falla: No enciende", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Estado de datos", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Estado y recuperación" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Comercial", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Ventas", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".error")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("los filtros y detalles siguen la vista seleccionada", async ({ page }) => {
  await page.goto("/?tab=payments&seller_key=999&warehouse_key=777&product_key=555");
  await page.getByLabel("Contraseña").fill("browser-test-password");
  const payment = page.waitForResponse((r) => r.url().includes("/api/v1/analytics/payments?"));
  await page.getByRole("button", { name: "Ingresar", exact: true }).click();
  const request = new URL((await payment).url());
  expect(request.searchParams.has("seller_key")).toBe(false);
  expect(request.searchParams.has("warehouse_key")).toBe(false);
  expect(request.searchParams.has("product_key")).toBe(false);
  await expect(page.getByRole("heading", { name: "Pagos registrados", exact: true })).toBeVisible();
  await expect(page.getByLabel("Moneda", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Vendedor", { exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: "Comercial", exact: true }).click();
  const salesViews = page.getByRole("navigation", { name: "Vistas de ventas" });
  await expect(salesViews.getByRole("button", { name: "Panorama" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("heading", { name: "Ventas por día y hora comercial" })).toHaveCount(0);
  await salesViews.getByRole("button", { name: "Proveedor", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Ventas por proveedor habitual de compra" }).first()).toBeVisible();
  await page.getByRole("button", { name: "Margen FIFO", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Margen atribuido por proveedor (FIFO)" })).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("button", { name: "Proveedor habitual de compra" })).toHaveAttribute("aria-pressed", "true");

  await page.getByRole("button", { name: "Existencias", exact: true }).click();
  await expect(page.getByLabel("Desde", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Movimientos", exact: true }).click();
  await expect(page.getByLabel("Desde", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Últimos movimientos" })).toBeVisible();
});
