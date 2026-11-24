import { cutDateTime, money, number, percent, shortDate } from "../format";
import type { Navigate } from "../dashboardNavigation";
import { State, useResource } from "./Shared";

type Value = string | number | null;
type Pulse = {
  data_at: string | null;
  is_stale: boolean;
  period_from: string;
  period_to: string;
  previous_from: string;
  previous_to: string;
  sales: Array<{
    currency_code: string;
    net_sales: Value;
    previous_net_sales: Value;
    invoices: number | null;
    average_ticket: Value;
    gross_margin_pct: Value;
    cost_coverage_value_pct: Value;
  }>;
  attention: Record<"overdue_orders" | "overdue_repairs" | "stockouts" | "negative_stock" | "idle_stock", number>;
};

const actions = [
  ["overdue_orders", "Pedidos vencidos sin recibir", "receiving", "overdue"],
  ["overdue_repairs", "Equipos atrasados", "repairs", "overdue"],
  ["stockouts", "Agotados con demanda", "inventory", "stockout"],
  ["negative_stock", "Referencias con stock negativo", "inventory", "negative"],
  ["idle_stock", "Referencias con stock sin venta reciente", "inventory", "idle"],
] as const;

function Metric({ title, value, note }: { title: string; value: string; note?: string }) {
  return <article className="metric-card">
    <p>{title}</p>
    <strong>{value}</strong>
    {note && <small>{note}</small>}
  </article>;
}

export default function Today({
  navigate,
  dailyUrl,
}: {
  navigate: Navigate;
  dailyUrl?: string;
}) {
  const resource = useResource<Pulse>("/operations/pulse");
  const data = resource.data;
  const pending = data && actions.filter(([key]) => data.attention[key] > 0);
  return <>
    <div className="section-heading pulse-heading">
      <div>
        <p className="eyebrow">PANORAMA DIARIO</p>
        <h2>Pulso del negocio</h2>
        {data?.data_at && <p className="muted">Datos al {cutDateTime(data.data_at)} · Colombia</p>}
      </div>
      {dailyUrl && <a className="secondary-link" href={new URL("pulso", dailyUrl).href}>Abrir Pulso ligero</a>}
    </div>
    <State {...resource} />
    {resource.error && <button onClick={resource.refresh}>Reintentar</button>}
    {data && <>
      {data.is_stale && <p className="warning">Falta el corte nocturno esperado. Estás viendo los datos disponibles.</p>}
      <div className="section-heading">
        <div>
          <h3>Cómo va el mes</h3>
          <p className="muted">
            {shortDate(data.period_from)} al {shortDate(data.period_to)} · Comparación:
            {" "}{shortDate(data.previous_from)} al {shortDate(data.previous_to)}
          </p>
        </div>
        <button type="button" onClick={() => navigate("sales", undefined, "", {
          from_date: data.period_from, to_date: data.period_to,
        })}>Explorar ventas</button>
      </div>
      {!data.sales.length && <p className="muted">Sin ventas registradas en los cortes comparados.</p>}
      {data.sales.map((row) => {
        const currency = row.currency_code;
        const baseline = Number(row.previous_net_sales);
        const comparable = data.period_to.slice(-2) === data.previous_to.slice(-2);
        const delta = comparable && baseline > 0 && row.net_sales != null
          ? (Number(row.net_sales) - baseline) / baseline * 100 : null;
        return <section key={currency} aria-label={`Venta en ${currency}`}>
          <p className="muted">{currency}</p>
          <div className="cards pulse-cards">
            <Metric title="Venta neta" value={money(row.net_sales, currency)} note={
              delta == null ? "Sin base comparable" : `${delta > 0 ? "+" : ""}${percent(delta)} frente al corte anterior`
            } />
            <Metric title="Margen bruto con costo" value={percent(row.gross_margin_pct)}
              note={`Cobertura por valor: ${percent(row.cost_coverage_value_pct)}`} />
            <Metric title="Facturas" value={number(row.invoices)} />
            <Metric title="Ticket promedio" value={money(row.average_ticket, currency)} />
          </div>
        </section>;
      })}
      <h3>Qué necesita atención</h3>
      <p className="muted">Pendientes actuales y señales de inventario de los últimos 90 días.</p>
      {pending?.length ? <ul className="pulse-actions">
        {pending.map(([key, label, tab, view]) =>
          <li key={key}>
            <span><strong>{number(data.attention[key])}</strong> · {label}</span>
            <button type="button" onClick={() => navigate(tab, undefined, view)}
              aria-label={`Ver detalle: ${label}`}>Ver detalle</button>
          </li>
        )}
      </ul> : <p className="muted">No hay pendientes en estas categorías.</p>}
    </>}
  </>;
}
