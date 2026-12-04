import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { DeliveryPage } from "./features/delivery/DeliveryPage";
import { WizardPage } from "./features/wizard/WizardPage";

/** The facilitator's pages; Django serves the same `index.html` for each of them. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<WizardPage />} />
      <Route path="/b/:shareToken" element={<DeliveryPage />} />
      <Route path="*" element={<Navigate to="/" replace />} />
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
