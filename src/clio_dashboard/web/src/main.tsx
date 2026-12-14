import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { I18nProvider } from "@lingui/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { App } from "@/App";
import { TooltipProvider } from "@/components/ui/tooltip";
import {
  activateLocale,
  type DashboardLocale,
  i18n,
  resolveInitialLocale,
} from "@/i18n";
import "@/index.css";

const initialLocale = resolveInitialLocale();
activateLocale(initialLocale);

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

function Root() {
  const [locale, setLocale] = useState<DashboardLocale>(initialLocale);

  const handleLocaleChange = (next: DashboardLocale) => {
    activateLocale(next);
    setLocale(next);
  };

  return (
    <QueryClientProvider client={queryClient}>
      <I18nProvider i18n={i18n}>
        <TooltipProvider delayDuration={200}>
          <App locale={locale} onLocaleChange={handleLocaleChange} />
        </TooltipProvider>
      </I18nProvider>
    </QueryClientProvider>
  );
}

const container = document.getElementById("root");
if (!container) {
  throw new Error("Root element #root not found");
}

createRoot(container).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
