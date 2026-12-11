import { useState } from "react";
import { cutDateTime, money, number, shortDate } from "../format";

type Amount = string | number;
type Decision =
  | "buy_now" | "buy_weekly" | "deferred_budget" | "alternative" | "alternative_over_budget"
  | "covered" | "reconcile" | "review_stock" | "review_cost" | "blocked_data";

type Supplier = {
  supplier_key: number;
  supplier: string;
  linked_products: number;
  opportunity_count: number;
  review_count: number;
  cycle: { days: number; source: "orders" | "bills" | "fallback"; intervals: number };
};

type Opportunity = {
  product_key: number;
  name: string;
  reference: string | null;
  decision: Decision;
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
  const [search, setSearch] = useState("");
  const [stockFilter, setStockFilter] = useState<"all" | "out" | "low">("all");
  const { ready, warnings, snapshot_at: snapshotAt } = data.data_quality;
  const supplier = selected ? data.suppliers[0] : undefined;
  const term = normalize(search);
  const suppliers = data.suppliers.filter((item) => normalize(item.supplier).includes(term));
  const lines = data.lines.filter((item) =>
    (stockFilter === "all" || item.stock_status === stockFilter) &&
    normalize(`${item.name} ${item.reference ?? ""}`).includes(term),
  );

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
                <h3>Tiempo entre pedidos</h3>
                <strong className="supplier-cycle">{number(supplier.cycle.days)} días</strong>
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
            <h3>Productos para revisar</h3>
            {data.lines.length > 0 && <div className="supplier-filters" role="group" aria-label="Filtrar por existencias">
              {([["all", "Todos"], ["out", "Agotados"], ["low", "Por agotarse"]] as const).map(([key, label]) =>
                <button key={key} aria-pressed={stockFilter === key} onClick={() => setStockFilter(key)}>
                  {label} ({key === "all" ? data.lines.length : data.lines.filter((line) => line.stock_status === key).length})
                </button>
              )}
            </div>}
            {data.lines.length > 0 && <label>
              Buscar producto
              <input type="search" value={search} onChange={(event) => setSearch(event.target.value)}
                placeholder="Nombre o referencia" />
            </label>}
            {lines.length > 0 ? (
              <div className="table-scroll">
                <table className="supplier-products">
                  <thead>
                    <tr>
                      <th scope="col">Producto</th>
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
                : stockFilter !== "all" ? "Sin productos con este estado."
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
                <table>
                  <thead><tr><th scope="col">Proveedor</th><th scope="col">Oportunidades</th><th scope="col">Por revisar</th></tr></thead>
                  <tbody>
                    {suppliers.map((item) => (
                      <tr key={item.supplier_key}>
                        <th scope="row">
                          <button className="detail-link" onClick={() => selectSupplier(String(item.supplier_key))}>
                            {item.supplier}
                          </button>
                        </th>
                        <td>{number(item.opportunity_count)}</td>
                        <td>{number(item.review_count)}</td>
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
      <td data-label="Existencias">
        <strong className={`stock-${line.stock_status}`}>{
          {out: "Agotado", low: "Por agotarse", available: "Disponible", unknown: "Por verificar"}[line.stock_status]
        }</strong>
        <small className="table-subtitle">
          {line.stock_status === "unknown" && Number(line.quantity_on_hand) >= 0 ? "Sin saldo verificado"
            : `${number(line.quantity_on_hand)} u. en stock`}
          {Number(line.quantity_in_transit) > 0 && ` · ${number(line.quantity_in_transit)} u. en camino (todos los proveedores)`}
        </small>
        {line.stock_status === "low" && <small className="table-subtitle">
          Quedan ≈ {number(line.coverage_days)} días al ritmo de venta previsto
        </small>}
      </td>
      <td data-label="Cantidad sugerida">
        <strong>{quantityForReview ? decisionLabels[line.decision] : `${number(line.recommended_quantity)} u.`}</strong>
        {!quantityForReview && <small className="table-subtitle">{decisionLabels[line.decision]}</small>}
        {line.preferred_supplier && <small className="table-subtitle">Primera opción: {line.preferred_supplier}</small>}
        <small className="table-subtitle">Entrega en {line.explanation.lead_time_days} días ({
          {policy: "configurada", receipts: "según recepciones", fallback: "estimada por defecto"}[line.lead_time_source]
        })</small>
        <details>
          <summary>Ver cálculo</summary>
          <div>{line.explanation.review_cycle_days} días entre pedidos + {line.explanation.lead_time_days} días de entrega
            = {line.forecast_horizon_days} días de cobertura objetivo.</div>
          <div>Demanda prevista {number(line.explanation.expected_horizon_demand)} u. + reserva {number(line.explanation.safety_stock)} u.</div>
          <div>Se descuentan las existencias y las unidades en camino. Mínimo {number(line.minimum_order_quantity)} u. y múltiplos de {number(line.pack_size)} u.</div>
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
