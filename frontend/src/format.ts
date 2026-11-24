export function money(value: number | string | null | undefined, currency?: string | null): string {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  const amount = Number(value ?? 0);
  return new Intl.NumberFormat("es-CO", {
    style: "currency",
    currency: currency || "COP",
    maximumFractionDigits: 0,
  }).format(amount);
}

export function number(value: number | string | null | undefined): string {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return new Intl.NumberFormat("es-CO", { maximumFractionDigits: 2 }).format(Number(value ?? 0));
}

export function percent(value: number | string | null | undefined): string {
  return value == null || !Number.isFinite(Number(value)) ? "—" : `${number(value)}%`;
}

export function cutDateTime(value: unknown): string {
  if (typeof value !== "string" || !Number.isFinite(Date.parse(value))) return "fecha no disponible";
  return new Intl.DateTimeFormat("es-CO", {
    timeZone: "America/Bogota", dateStyle: "long", timeStyle: "short",
  }).format(new Date(value));
}

export function shortDate(value: unknown): string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return "—";
  const date = new Date(value + "T00:00:00Z");
  if (!Number.isFinite(date.getTime())) return "—";
  return new Intl.DateTimeFormat("es-CO", {
    timeZone: "UTC", day: "numeric", month: "short", year: "numeric",
  }).format(date);
}
