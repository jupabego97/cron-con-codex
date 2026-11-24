import { lazy, Suspense } from "react";
import { Filters } from "../api";
import type { Navigate } from "../dashboardNavigation";

const Today = lazy(() => import("./Today"));
const Products = lazy(() => import("./Products"));
const Receiving = lazy(() => import("./Receiving"));
const Treasury = lazy(() => import("./Treasury"));
const Repairs = lazy(() => import("./Repairs"));
const System = lazy(() => import("./System"));

export default function Workspace({
  tab,
  view,
  filters,
  selectedProduct,
  navigate,
  dailyUrl,
}: {
  tab: string;
  view: string;
  filters: Filters;
  selectedProduct?: string;
  navigate: Navigate;
  dailyUrl?: string;
}) {
  return (
    <Suspense fallback={<p>Cargando módulo…</p>}>
      {tab === "today" && <Today navigate={navigate} dailyUrl={dailyUrl} />}
      {tab === "product-workspace" && (
        <Products
          filters={filters}
          selected={selectedProduct}
          navigate={navigate}
        />
      )}
      {tab === "receiving" && <Receiving key={view} view={view} changeView={(next) => navigate("receiving", undefined, next)} />}
      {tab === "treasury" && <Treasury currency={filters.currency || "COP"} />}
      {tab === "repairs" && <Repairs key={view} filters={filters} view={view} changeView={(next) => navigate("repairs", undefined, next)} />}
      {tab === "system" && <System />}
    </Suspense>
  );
}
