import { useState } from "react";
import { cutDateTime, money, number, shortDate } from "../format";

type Amount = string | number;
type Decision =
  | "buy_now" | "buy_weekly" | "deferred_budget" | "alternative" | "alternative_over_budget"
  | "reconcile" | "review_stock" | "review_cost" | "blocked_data";

type Supplier = {
  supplier_key: number;
  supplier: string;
  linked_products: number;
  opportunity_count: number;
  review_count: number;
};

type Opportunity = {
  product_key: number;
  name: string;
  reference: string | null;
  decision: Decision;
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
  suppliers: Supplier[];
  lines: Opportunity[];
};

const decisionLabels: Record<Decision, string> = {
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
  "buy_now", "buy_weekly", "deferred_budget", "alternative", "alternative_over_budget",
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
  const { ready, warnings, snapshot_at: snapshotAt } = data.data_quality;
  const supplier = selected ? data.suppliers[0] : undefined;
  const term = normalize(search);
  const suppliers = data.suppliers.filter((item) => normalize(item.supplier).includes(term));
  const lines = data.lines.filter((item) =>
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
            <p className="muted">
              Las alternativas usan el plazo, empaque y costo de este proveedor. El presupuesto
              se asigna a una sola opción por producto en el plan general.
            </p>
            {data.lines.length > 0 && <label>
              Buscar producto
              <input type="search" value={search} onChange={(event) => setSearch(event.target.value)}
                placeholder="Nombre o referencia" />
            </label>}
            {lines.length > 0 ? (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th scope="col">Producto</th>
                      <th scope="col">Stock / en tránsito</th>
                      <th scope="col">Demanda prevista</th>
                      <th scope="col">Cantidad sugerida</th>
                      <th scope="col">Costo unitario</th>
                      <th scope="col">Subtotal</th>
                      <th scope="col">Decisión</th>
                    </tr>
                  </thead>
                  <tbody>
                    {lines.map((line) => <OpportunityRow key={line.product_key} line={line} currency={data.currency_code} />)}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">
              {term ? "No hay productos que coincidan con la búsqueda."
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
      </th>
      <td>{line.decision === "review_stock" ? "—" : number(line.quantity_on_hand)} / {number(line.quantity_in_transit)}</td>
      <td>{number(line.explanation.expected_horizon_demand)} u. / {line.forecast_horizon_days} días</td>
      <td>
        <strong>{Number(line.recommended_quantity) > 0 ? number(line.recommended_quantity) : "—"}</strong>
        {quantityForReview && Number(line.recommended_quantity) > 0 &&
          <small className="table-subtitle">Por validar</small>}
      </td>
      <td>
        {hasCost ? money(line.unit_cost, currency) : "—"}
        {hasCost && <small className="table-subtitle">
          {line.supplier_cost_source === "last_purchase" ? "Último costo registrado" : "Promedio histórico"}
          {line.supplier_cost_date && ` · ${shortDate(line.supplier_cost_date)}`}
        </small>}
      </td>
      <td>{hasCost && Number(line.recommended_quantity) > 0 ? money(line.estimated_value, currency) : "—"}</td>
      <td>
        <strong>{decisionLabels[line.decision]}</strong>
        {line.preferred_supplier && <small className="table-subtitle">Primera opción: {line.preferred_supplier}</small>}
        <details>
          <summary>Ver cálculo</summary>
          <div>
            {line.explanation.lead_time_days} días de entrega + {line.explanation.review_cycle_days} de revisión.
            Reserva de {number(line.explanation.safety_stock)} u.
          </div>
          <div>Mínimo {number(line.minimum_order_quantity)} u. · Empaque {number(line.pack_size)} u.</div>
          <div>Confianza {line.confidence}.</div>
        </details>
      </td>
    </tr>
  );
}
