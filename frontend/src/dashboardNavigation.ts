import type { Filters } from "./api";

export const labels = {
  today: "Pulso",
  overview: "Resumen por período",
  sales: "Ventas",
  purchases: "Compras",
  suppliers: "Compras y proveedores",
  payments: "Pagos registrados",
  customers: "Clientes",
  "product-workspace": "Productos",
  products: "Rotación",
  kpis: "Indicadores",
  "purchase-recommendations": "Reponer",
  inventory: "Inventario",
  alerts: "Alertas",
  assistant: "Asistente IA",
  receiving: "Pedidos",
  treasury: "Caja",
  repairs: "Servicio técnico",
  system: "Estado de datos",
} as const;

export type Tab = keyof typeof labels;
export type Navigate = (tab: string, product?: string, view?: string, context?: Partial<Filters>) => void;

export const groups: Array<{ label: string; tabs: Tab[]; hidden?: Tab[] }> = [
  { label: "Pulso", tabs: ["today"] },
  { label: "Comercial", tabs: ["sales", "customers", "overview", "kpis"] },
  { label: "Abastecimiento", tabs: ["suppliers", "receiving"], hidden: ["purchases"] },
  { label: "Existencias", tabs: ["inventory", "product-workspace", "products"], hidden: ["alerts"] },
  { label: "Finanzas", tabs: ["treasury", "payments"] },
  { label: "Operación", tabs: ["repairs", "assistant", "system"] },
];

export function isTab(value: string | null): value is Tab {
  return value !== null && Object.hasOwn(labels, value);
}

const salesFilters: Array<keyof Filters> = [
  "currency", "product_key", "family", "warehouse_key", "seller_key",
  "metric_scope", "document_status",
];
const purchasingFilters: Array<keyof Filters> = [
  "currency", "product_key", "family", "warehouse_key", "provider_key",
  "metric_scope", "document_status",
];

export function filterFields(tab: Tab): Array<keyof Filters> {
  if (["sales", "overview", "customers", "products"].includes(tab)) return salesFilters;
  if (tab === "suppliers" || tab === "purchases") return purchasingFilters;
  if (tab === "inventory") return ["product_key", "family", "warehouse_key"];
  if (tab === "purchase-recommendations") return ["currency", "product_key", "family", "provider_key"];
  if (tab === "product-workspace") return ["currency", "warehouse_key", "seller_key", "metric_scope", "document_status"];
  if (tab === "kpis") return ["metric_scope"];
  if (tab === "assistant" || tab === "treasury" || tab === "repairs" || tab === "payments") return ["currency"];
  return [];
}

export function scopeFilters(tab: Tab, filters: Filters): Filters {
  const fields = new Set<keyof Filters>([...filterFields(tab), "from_date", "to_date"]);
  return Object.fromEntries(
    Object.entries(filters).filter(([key]) => fields.has(key as keyof Filters)),
  ) as Filters;
}
