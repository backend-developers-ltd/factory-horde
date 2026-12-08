import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { DeliveryPage } from "./features/delivery/DeliveryPage";
import { SubnetPage } from "./features/subnet/SubnetPage";
import { WizardPage } from "./features/wizard/WizardPage";
import { DASHBOARD_PATH, WIZARD_PATH } from "./paths";

/** The facilitator's pages; Django serves the same `index.html` for each of them. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path={DASHBOARD_PATH} element={<SubnetPage />} />
      <Route path={WIZARD_PATH} element={<WizardPage />} />
      <Route path="/b/:shareToken" element={<DeliveryPage />} />
      <Route path="*" element={<Navigate to={DASHBOARD_PATH} replace />} />
    </Routes>
  );
}

export function App({ queryClient }: { queryClient: QueryClient }) {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
