import { useCallback, useEffect, useState } from "react";

export type DashboardTheme = "light" | "dark";

const STORAGE_KEY = "clio-dashboard-theme";

function readInitialTheme(): DashboardTheme {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("theme");
    if (fromQuery === "light" || fromQuery === "dark") {
      return fromQuery;
    }
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "light" || stored === "dark") {
      return stored;
    }
  } catch {
    // Ignore storage access errors.
  }
  return "dark";
}

export function useTheme() {
  const [theme, setThemeState] = useState<DashboardTheme>(readInitialTheme);

  useEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-theme", theme);
    if (theme === "dark") {
      root.classList.add("dark");
    } else {
      root.classList.remove("dark");
    }
    try {
      window.localStorage.setItem(STORAGE_KEY, theme);
    } catch {
      // Ignore storage access errors.
    }
  }, [theme]);

  const setTheme = useCallback((next: DashboardTheme) => {
    setThemeState(next);
  }, []);

  const toggleTheme = useCallback(() => {
    setThemeState((prev) => (prev === "dark" ? "light" : "dark"));
  }, []);

  return { theme, setTheme, toggleTheme };
}
