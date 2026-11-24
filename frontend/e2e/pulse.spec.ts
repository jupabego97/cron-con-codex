import { expect, test } from "@playwright/test";

const reader = "http://127.0.0.1:8892";

test.use({ httpCredentials: { username: "reponer", password: "browser-test-password" } });

test("Pulso carga el corte en el lector, sin consultas al API operativo", async ({ page }) => {
  const seen: string[] = [];
  page.on("request", (request) => seen.push(request.url()));
  const response = await page.goto(reader + "/pulso");
  expect(response?.ok()).toBeTruthy();
  await expect(page.getByRole("heading", { name: "Pulso del negocio" })).toBeVisible();
  await expect(page.getByText("Venta neta", { exact: true })).toBeVisible();
  await expect(page.getByText("Pedidos vencidos sin recibir")).toBeVisible();
  await expect(page.getByRole("link", { name: "Reponer", exact: true })).toHaveAttribute("href", "/");
  expect(seen.every((url) => url.startsWith(reader + "/"))).toBeTruthy();
  expect(seen).toContain(reader + "/pulse.json");
  expect(seen.some((url) => url.includes("/api/v1/"))).toBeFalsy();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    page.viewportSize()!.width,
  );
});
