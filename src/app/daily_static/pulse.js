const el = (id) => document.getElementById(id);
const date = (value) => new Intl.DateTimeFormat("es-CO", {
  timeZone: "UTC", day: "numeric", month: "short", year: "numeric",
}).format(new Date(value + "T00:00:00Z"));
const number = (value) => value == null ? "—" : new Intl.NumberFormat("es-CO", {
  maximumFractionDigits: 1,
}).format(Number(value));
const money = (value, currency) => value == null ? "—" : new Intl.NumberFormat("es-CO", {
  style: "currency", currency, maximumFractionDigits: 0,
}).format(Number(value));
const percent = (value) => value == null ? "—" : number(value) + " %";
const formatCut = new Intl.DateTimeFormat("es-CO", {
  timeZone: "America/Bogota", dateStyle: "long", timeStyle: "short",
});
function node(tag, text, css) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (css) element.className = css;
  return element;
}
function metric(title, value, hint) {
  const card = node("article", "", "metric");
  card.append(node("p", title), node("strong", value));
  if (hint) card.append(node("small", hint));
  return card;
}
function isStale(asOf, now = new Date()) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Bogota", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(now).map(({ type, value }) => [type, value]));
  const expected = new Date(Date.UTC(+parts.year, +parts.month - 1, +parts.day));
  if (Number(parts.hour) * 60 + Number(parts.minute) < 390) {
    expected.setUTCDate(expected.getUTCDate() - 1);
  }
  return asOf < expected.toISOString().slice(0, 10);
}
async function load() {
  const response = await fetch("/pulse.json");
  if (response.status === 404) {
    el("cutoff").textContent = "El primer Pulso se publicará con el próximo corte nocturno.";
    return;
  }
  if (!response.ok) throw new Error("No fue posible abrir el Pulso.");
  const report = await response.json();
  el("cutoff").textContent = "Datos al " + formatCut.format(new Date(report.data_at || report.generated_at)) + " · Colombia";
  el("period").textContent = date(report.period_from) + " al " + date(report.period_to)
    + " · Comparación: " + date(report.previous_from) + " al " + date(report.previous_to);
  if (report.is_stale || isStale(report.as_of_date)) {
    el("warning").textContent = "Falta el corte nocturno esperado. Este es el último corte disponible.";
    el("warning").hidden = false;
  }
  const operations = report.dashboard_url ? new URL(report.dashboard_url) : null;
  if (operations?.protocol === "https:") {
    el("operations").href = operations.href;
    el("operations").hidden = false;
    const detail = new URL(operations);
    detail.searchParams.set("tab", "sales");
    detail.searchParams.set("from_date", report.period_from);
    detail.searchParams.set("to_date", report.period_to);
    el("sales-detail").href = detail.href;
    el("sales-detail").hidden = false;
  }
  for (const row of report.sales) {
    const currency = row.currency_code;
    const before = Number(row.previous_net_sales);
    const comparable = report.period_to.slice(-2) === report.previous_to.slice(-2);
    const variation = comparable && before > 0 && row.net_sales != null
      ? percent((Number(row.net_sales) - before) / before * 100) + " frente al corte anterior"
      : "Sin base comparable";
    const cards = node("div", "", "cards");
    cards.append(
      metric("Venta neta", money(row.net_sales, currency), variation),
      metric("Margen bruto con costo", percent(row.gross_margin_pct),
        "Cobertura por valor: " + percent(row.cost_coverage_value_pct)),
      metric("Facturas", number(row.invoices)),
      metric("Ticket promedio", money(row.average_ticket, currency)),
    );
    el("sales").append(node("h3", currency), cards);
  }
  if (!report.sales.length) el("sales").append(node("p", "Sin ventas registradas en los cortes comparados."));
  const actions = [
    ["overdue_orders", "Pedidos vencidos sin recibir", "receiving", "overdue"],
    ["overdue_repairs", "Equipos atrasados", "repairs", "overdue"],
    ["stockouts", "Agotados con demanda", "inventory", "stockout"],
    ["negative_stock", "Referencias con stock negativo", "inventory", "negative"],
    ["idle_stock", "Referencias con stock sin venta reciente", "inventory", "idle"],
  ];
  for (const [key, label, tab, view] of actions) {
    const count = report.attention[key];
    if (!count) continue;
    const item = node("li");
    item.append(node("span", number(count) + " · " + label));
    if (operations?.protocol === "https:") {
      const link = node("a", "Ver detalle");
      const target = new URL(operations);
      target.searchParams.set("tab", tab);
      target.searchParams.set("view", view);
      link.href = target.href;
      link.setAttribute("aria-label", "Ver detalle: " + label);
      item.append(link);
    }
    el("attention").append(item);
  }
  if (!el("attention").children.length) el("attention").append(node("li", "No hay pendientes en estas categorías."));
  el("report").hidden = false;
}
load().catch(() => {
  el("cutoff").textContent = "No fue posible abrir el Pulso. Recarga la página para reintentar.";
});
