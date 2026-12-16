import { useState } from "react";
import { query } from "../api";
import { State, useResource } from "./Shared";
import { cutDateTime, money, number, percent, shortDate } from "../format";

type Amount = string | number;
type Decision =
  | "buy_now" | "buy_weekly" | "deferred_budget" | "alternative" | "alternative_over_budget"
  | "review_demand" | "no_reorder" | "covered" | "reconcile" | "review_stock" | "review_cost" | "blocked_data";

type Supplier = {
  supplier_key: number;
  supplier: string;
  linked_products: number;
  opportunity_count: number;
  review_count: number;
  out_count: number;
  low_count: number;
  cycle: { next_date?: string; shortest?: number; longest?: number; days: number; source: "orders" | "bills" | "fallback"; intervals: number };
};

type Opportunity = {
  product_key: number;
  name: string;
  reference: string | null;
  decision: Decision;
  supply: { bridge: Amount; counted: Amount; late: Amount; uncertain: Amount; shortage: Amount };
  inactive_days: number;
  margin_per_cost: Amount | null;
  empirical_reserve: boolean;
  cycle_variation: Amount;
  lead_variation: Amount | null;
  sales: {
    period: Amount; windows: Record<string, Amount>; change: Amount | null;
    purchased: Amount | null; purchase_date: string | null; sold: Amount; returned: Amount;
    stockout_days: number; lost_estimate: Amount;
  };
  stock_status: "out" | "low" | "available" | "unknown";
  lead_time_source: "policy" | "receipts" | "fallback";
  supplier_last_order_date: string | null;
  supplier_last_order_quantity: Amount | null;
  supplier_last_bill_date: string | null;
  coverage_days: Amount | null;
  quantity_on_hand: Amount;
  quantity_in_transit: Amount;
  recommended_quantity: Amount;
  forecast_horizon_days: number;
  confidence: string;
  unit_cost: Amount;
  estimated_value: Amount;
  minimum_order_quantity: Amount;
  pack_size: Amount;
  supplier_cost_date: string | null;
  supplier_cost_source: "last_purchase" | "purchase_average" | null;
  preferred_supplier?: string;
  explanation: {
    expected_horizon_demand: Amount;
    safety_stock: Amount;
    lead_time_days: number;
    review_cycle_days: number;
  };
};

export type SupplierWorkspaceData = {
  as_of_date: string;
  currency_code: string;
  weekly_budget: Amount;
  review_cycle_days: number;
  data_quality: { ready: boolean; snapshot_at: string | null; warnings: string[] };
  recent_documents: {
    alegra_id: string;
    document_number: string | null;
    source: "order" | "bill";
    document_date: string;
    lines: { name: string; quantity: Amount | null }[];
  }[];
  suppliers: Supplier[];
  lines: Opportunity[];
};

const decisionLabels: Record<Decision, string> = {
  review_demand: "Revisar rotación",
  no_reorder: "Sin demanda reciente",
  covered: "Sin compra adicional",
  buy_now: "Comprar hoy",
  buy_weekly: "Comprar esta semana",
  deferred_budget: "Fuera de presupuesto",
  alternative: "Proveedor alternativo",
  alternative_over_budget: "Alternativa fuera de presupuesto",
  reconcile: "Revisar stock negativo",
  review_stock: "Falta stock en el corte",
  review_cost: "Falta costo del proveedor",
  blocked_data: "Datos pendientes de actualizar",
};

const calculatedDecisions = new Set<Decision>([
  "covered", "buy_now", "buy_weekly", "deferred_budget", "alternative", "alternative_over_budget",
]);
const normalize = (value: string) =>
  value.toLocaleLowerCase("es").normalize("NFD").replace(/\p{Diacritic}/gu, "").trim();

export default function SupplierWorkspace({
  data, selected, selectSupplier, openHistory,
}: {
  data: SupplierWorkspaceData;
  selected: boolean;
  selectSupplier: (key?: string) => void;
  openHistory: () => void;
}) {
  const [compare, setCompare] = useState(false);
  const [search, setSearch] = useState("");
  const [stockFilter, setStockFilter] = useState("attention");
  const { ready, warnings, snapshot_at: snapshotAt } = data.data_quality;
  const supplier = selected ? data.suppliers[0] : undefined;
  const term = normalize(search);
  const suppliers = data.suppliers.filter((item) => normalize(item.supplier).includes(term));
  const proposals = data.lines.filter((item) => ["buy_now", "buy_weekly"].includes(item.decision));
  const investment = proposals.reduce((total, item) => total + Number(item.estimated_value), 0);
  const matches = data.lines.filter((item) =>
    normalize(`${item.name} ${item.reference ?? ""}`).includes(term));
  const groups = [
    { key: "attention", label: "Prioridad", rows: matches.filter((line) =>
      !["covered", "no_reorder"].includes(line.decision) || line.stock_status === "low" || line.stock_status === "out") },
    { key: "buy", label: "Compra sugerida", rows: matches.filter((line) => ["buy_now", "buy_weekly"].includes(line.decision)) },
    { key: "out", label: "Agotados", rows: matches.filter((line) => line.stock_status === "out") },
    { key: "low", label: "Por agotarse", rows: matches.filter((line) => line.stock_status === "low") },
    { key: "all", label: "Todos", rows: matches },
  ];
  const active = stockFilter;
  const lines = groups.find((group) => group.key === active)!.rows;

  return (
    <>
      <div className="section-heading">
        <div>
          <h2>{supplier ? "Qué comprar" : "Proveedores"}</h2>
          {supplier && <p><strong>{supplier.supplier}</strong></p>}
          <p className="muted">
            Análisis al {shortDate(data.as_of_date)} · Presupuesto semanal {money(data.weekly_budget, data.currency_code)}
          </p>
          <p className="muted">Inventario al {cutDateTime(snapshotAt)}</p>
        </div>
        <div className="operation-actions">
          {supplier && <button onClick={() => selectSupplier()}>Todos los proveedores</button>}
          <button onClick={openHistory}>{supplier ? "Historial del proveedor" : "Historial de compras"}</button>
        </div>
      </div>
      {!ready && (
        <div className="warning" role="status">
          <strong>Faltan datos para recomendar compras con confianza.</strong>
          {warnings.length > 0 && <ul>{warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>}
        </div>
      )}
      <section className="table-card supplier-directory">
        {supplier ? (
          <>
            <div className="supplier-context">
              <div>
                <h3>Compra sugerida</h3>
                <strong className="supplier-cycle">{ready ? money(investment, data.currency_code) : "Por validar"}</strong>
                <p>{number(proposals.length)} referencias dentro del presupuesto · sin flete</p>
                <h3>Tiempo entre pedidos</h3>
                <strong className="supplier-cycle">{number(supplier.cycle.days)} días</strong>
                {supplier.cycle.next_date && <p>Rango observado de {supplier.cycle.shortest} a {supplier.cycle.longest} días.
                  Próxima fecha según el ciclo{supplier.cycle.next_date < data.as_of_date ? " (ya pasó)" : ""} · {shortDate(supplier.cycle.next_date)}</p>}
                <p className="muted">{supplier.cycle.source === "fallback"
                  ? "Ciclo de referencia. Faltan fechas para estimar el ritmo de este proveedor."
                  : `Mediana de ${supplier.cycle.intervals} intervalos entre ${supplier.cycle.source === "orders"
                    ? "pedidos" : "compras facturadas (estimación)"} del último año.`}
                </p>
              </div>
              <div>
                <h3>{data.recent_documents[0]?.source === "bill" ? "Últimas compras facturadas" : "Pedidos a este proveedor"}</h3>
                {data.recent_documents[0]?.source === "bill" && <small>Sin órdenes de compra registradas en esta moneda.</small>}
                {data.recent_documents.length === 0
                  ? <p className="muted">Sin pedidos ni compras facturadas en esta moneda.</p>
                  : data.recent_documents.map((order) => <details key={order.alegra_id} className="supplier-order">
                    <summary>{order.source === "order" ? "Pedido" : "Factura"} {order.document_number || order.alegra_id} · {shortDate(order.document_date)}</summary>
                    {order.lines.length ? <ul>{order.lines.map((line, index) =>
                      <li key={index}>{line.name} · <strong>{number(line.quantity)} u.</strong></li>
                    )}</ul> : <p>Sin detalle de productos.</p>}
                  </details>)}
                {data.recent_documents.length === 5 && <small>Se muestran los cinco documentos más recientes.</small>}
              </div>
            </div>
            <details className="supplier-order" onToggle={(event) => setCompare(event.currentTarget.open)}>
              <summary>Comparar las dos recomendaciones con ventas históricas</summary>
              {compare && <Comparison supplier={supplier.supplier_key} currency={data.currency_code} cycle={data.review_cycle_days} />}
            </details>
            <h3>Productos para revisar</h3>
            {data.lines.length > 0 && <div className="supplier-filters" role="group" aria-label="Filtrar por existencias">
              {groups.map(({key, label, rows}) =>
                <button key={key} aria-pressed={active === key} onClick={() => setStockFilter(key)}>
                  {label} ({rows.length})
                </button>
              )}
            </div>}
            {data.lines.length > 0 && <label>
              Buscar producto
              <input type="search" value={search} onChange={(event) => {
                setSearch(event.target.value);
                if (stockFilter === "attention" && event.target.value) setStockFilter("all");
              }}
                placeholder="Nombre o referencia" />
            </label>}
            {lines.length > 0 ? (
              <div className="table-scroll">
                <table className="supplier-products">
                  <thead>
                    <tr>
                      <th scope="col">Producto</th>
                      <th scope="col">Ventas del período</th>
                      <th scope="col">Existencias</th>
                      <th scope="col">Cantidad sugerida</th>
                      <th scope="col">Importe estimado</th>
                    </tr>
                  </thead>
                  <tbody>
                    {lines.map((line) => <OpportunityRow key={line.product_key} line={line} currency={data.currency_code} />)}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">
              {term ? "No hay productos que coincidan con la búsqueda."
                : stockFilter === "attention" && data.lines.length ? "Sin prioridades. Abre Todos para consultar el catálogo."
                : stockFilter !== "all" && data.lines.length ? "Sin productos con este estado."
                : supplier.linked_products === 0 ? "Sin referencias vinculadas en esta moneda."
                : ready ? "Sin necesidad de reposición para este proveedor."
                : "Las recomendaciones estarán disponibles cuando se actualicen los datos."}
            </p>}
          </>
        ) : (
          <>
            <label>
              Buscar proveedor
              <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} />
            </label>
            <p className="muted">{number(suppliers.length)} de {number(data.suppliers.length)} proveedores</p>
            {suppliers.length > 0 ? (
              <div className="table-scroll">
                <table className="supplier-list">
                  <thead><tr><th scope="col">Proveedor</th><th scope="col">Agotados</th><th scope="col">Por agotarse</th><th scope="col">Oportunidades</th><th scope="col">Por revisar</th></tr></thead>
                  <tbody>
                    {suppliers.map((item) => (
                      <tr key={item.supplier_key}>
                        <th scope="row">
                          <button className="detail-link" onClick={() => selectSupplier(String(item.supplier_key))}>
                            {item.supplier}
                          </button>
                        </th>
                        <td data-label="Agotados">{number(item.out_count)}</td>
                        <td data-label="Por agotarse">{number(item.low_count)}</td>
                        <td data-label="Oportunidades">{number(item.opportunity_count)}</td>
                        <td data-label="Por revisar">{number(item.review_count)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">{term ? "No hay proveedores que coincidan con la búsqueda." : "No hay proveedores registrados."}</p>}
          </>
        )}
      </section>
    </>
  );
}

function OpportunityRow({ line, currency }: { line: Opportunity; currency: string }) {
  const hasCost = line.supplier_cost_source !== null && Number(line.unit_cost) > 0;
  const quantityForReview = !calculatedDecisions.has(line.decision);
  return (
    <tr>
      <th scope="row">
        {line.name}
        {line.reference && <small className="table-subtitle">{line.reference}</small>}
        <small className="table-subtitle">
          {line.supplier_last_order_date
            ? `Último pedido: ${number(line.supplier_last_order_quantity)} u. · ${shortDate(line.supplier_last_order_date)}`
            : line.supplier_last_bill_date ? `Última compra facturada: ${shortDate(line.supplier_last_bill_date)}`
            : "Sin compras registradas a este proveedor"}
        </small>
      </th>
      <td data-label="Ventas del período">
        <strong>{number(line.sales.period)} u.</strong>
        <small className="table-subtitle">{line.sales.change == null ? "Sin base previa" :
          `${Number(line.sales.change) > 0 ? "+" : ""}${percent(line.sales.change)} en 30 días frente a los 30 anteriores`}</small>
        <details>
          <summary>Ver rotación</summary>
          {Object.entries(line.sales.windows).map(([days, units]) =>
            <div key={days}>Últimos {days} días · {number(units)} u.</div>)}
          {line.sales.purchase_date && <p>El {shortDate(line.sales.purchase_date)} se facturaron {number(line.sales.purchased)} u. de este proveedor.
            Desde el día siguiente se vendieron {number(line.sales.sold)} u. y se devolvieron {number(line.sales.returned)} u. de todos los lotes.</p>}
          {line.sales.stockout_days > 0 && <p>{line.sales.stockout_days} días sin stock excluidos.
            Demanda potencial sin atender ≈ {number(line.sales.lost_estimate)} u. al ritmo previsto.</p>}
          {line.margin_per_cost != null && <p>Margen histórico por unidad sobre costo de compra · {percent(Number(line.margin_per_cost) * 100)}</p>}
        </details>
      </td>
      <td data-label="Existencias">
        <strong className={`stock-${line.stock_status}`}>{
          {out: "Agotado", low: "Por agotarse", available: "Disponible", unknown: "Por verificar"}[line.stock_status]
        }</strong>
        <small className="table-subtitle">
          {line.stock_status === "unknown" && Number(line.quantity_on_hand) >= 0 ? "Sin saldo verificado"
            : `${number(line.quantity_on_hand)} u. en stock`}
          {Number(line.quantity_in_transit) > 0 && ` · ${number(line.quantity_in_transit)} u. en camino (todos los proveedores)`}
        </small>
        {Number(line.supply.shortage) > 0 && <small className="table-subtitle stock-out">
          Riesgo antes de la entrega · faltan ≈ {number(line.supply.shortage)} u. con las fechas conocidas
        </small>}
        {Number(line.supply.late) > 0 && <small className="table-subtitle stock-low">{number(line.supply.late)} u. llegan fuera del período. Revisar antes de duplicar el pedido.</small>}
        {Number(line.supply.uncertain) > 0 && <small className="table-subtitle stock-low">Confirmar fecha de {number(line.supply.uncertain)} u. descontadas.</small>}
        {line.stock_status === "low" && <small className="table-subtitle">
          Quedan ≈ {number(line.coverage_days)} días al ritmo de venta previsto
        </small>}
      </td>
      <td data-label="Cantidad sugerida">
        <strong>{quantityForReview ? decisionLabels[line.decision] : `${number(line.recommended_quantity)} u.`}</strong>
        {!quantityForReview && <small className="table-subtitle">{decisionLabels[line.decision]}</small>}
        {line.decision === "review_demand" && <small className="table-subtitle">{line.inactive_days} días con disponibilidad observada sin venta.</small>}
        {line.decision === "review_cost" && <small className="table-subtitle">{number(line.recommended_quantity)} u. por validar</small>}
        {line.preferred_supplier && <small className="table-subtitle">Primera opción: {line.preferred_supplier}</small>}
        <small className="table-subtitle">Entrega en {line.explanation.lead_time_days} días ({
          {policy: "configurada", receipts: "según recepciones", fallback: "estimada por defecto"}[line.lead_time_source]
        })</small>
        <details>
          <summary>Ver cálculo</summary>
          <div>{line.explanation.review_cycle_days} días entre pedidos + {line.explanation.lead_time_days} días de entrega
            = {line.forecast_horizon_days} días de cobertura objetivo.</div>
          <div>Demanda prevista {number(line.explanation.expected_horizon_demand)} u. + reserva {number(line.explanation.safety_stock)} u.</div>
          <div>Reserva según {line.empirical_reserve ? "errores históricos del pronóstico" : "demanda prevista"}. Se descuentan existencias y {number(line.supply.counted)} u. en camino. Mínimo {number(line.minimum_order_quantity)} u. y múltiplos de {number(line.pack_size)} u.</div>
          {Number(line.supply.bridge) > 0 && <div>Faltan {number(line.supply.bridge)} u. hasta que llegue un pedido posterior.</div>}
          {Number(line.cycle_variation) > 0 && <div>Variación del ciclo usada en la reserva · {number(line.cycle_variation)} días.</div>}
          {Number(line.lead_variation) > 0 && <div>Variación de entrega · {number(line.lead_variation)} días.</div>}
          <div>Confianza {line.confidence}.</div>
        </details>
      </td>
      <td data-label="Importe estimado">
        {hasCost && !quantityForReview ? money(line.estimated_value, currency) : "—"}
        {hasCost && <small className="table-subtitle">
          {money(line.unit_cost, currency)}/u. · {line.supplier_cost_source === "last_purchase" ? "Último costo" : "Costo promedio"}
          {line.supplier_cost_date && ` · ${shortDate(line.supplier_cost_date)}`}
        </small>}
      </td>
    </tr>
  );
}

type Outcome = {
  products: number;
  missing: Amount;
  gaps: number;
  investment: Amount;
  average_capital: Amount;
  remaining: Amount;
  coverage: Amount | null;
  margin_return: Amount | null;
};

function Comparison({supplier, currency, cycle}: {supplier: number; currency: string; cycle: number}) {
  const path = "/procurement/supplier-comparison" + query({}, {
    provider_key: supplier, currency_code: currency, review_cycle_days: cycle,
  });
  const { data, loading, error } = useResource<{
    cuts: { cut: string; cycle: number; previous: Outcome; current: Outcome }[];
  }>(path);
  return <>
    <State loading={loading} error={error} />
    {data && !data.cuts.length && <p>Faltan capturas históricas con costos y períodos de venta completos para comparar.</p>}
    {data && data.cuts.length > 0 && <>
      <p>Cada corte simula un pedido independiente con el inventario registrado, las políticas actuales y las ventas posteriores.
        Se excluyen tránsito histórico, presupuesto y demanda perdida sin registrar. Las fechas pueden tener períodos superpuestos.</p>
      {data.cuts.map(({cut, cycle, previous, current}) => <div className="table-scroll" key={cut}>
        <table className="comparison-table">
          <caption>{shortDate(cut)} · {current.products} referencias · ciclo de {cycle} días</caption>
          <thead><tr><th>Indicador simulado</th><th>Anterior</th><th>Nuevo</th></tr></thead>
          <tbody>
            {[
              ["Inversión", money(previous.investment, currency), money(current.investment, currency)],
              ["Unidades sin atender", number(previous.missing), number(current.missing)],
              ["Días con faltante por referencia (suma)", number(previous.gaps), number(current.gaps)],
              ["Capital medio en inventario", money(previous.average_capital, currency), money(current.average_capital, currency)],
              ["Unidades al cierre", number(previous.remaining), number(current.remaining)],
              ["Cobertura final en días", number(previous.coverage), number(current.coverage)],
              ["Margen sobre capital medio", ...[previous, current].map((result) =>
                result.margin_return == null ? "—" : percent(Number(result.margin_return) * 100))],
            ].map(([label, before, after]) =>
              <tr key={label}><th scope="row">{label}</th><td>{before}</td><td>{after}</td></tr>)}
          </tbody>
        </table>
      </div>)}
    </>}
  </>;
}
