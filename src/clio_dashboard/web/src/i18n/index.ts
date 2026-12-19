import { i18n } from "@lingui/core";
import { messages as enMessages } from "./locales/en/messages.po";
import { messages as esMessages } from "./locales/es/messages.po";
import { messages as jaMessages } from "./locales/ja/messages.po";
import { messages as elMessages } from "./locales/el/messages.po";

export const SUPPORTED_LOCALES = ["en", "es", "ja", "el"] as const;
export type DashboardLocale = (typeof SUPPORTED_LOCALES)[number];

export const LOCALE_LABELS: Record<DashboardLocale, string> = {
  en: "English",
  es: "Español",
  ja: "日本語",
  el: "Ελληνικά",
};

const CATALOGS: Record<DashboardLocale, typeof enMessages> = {
  en: enMessages,
  es: esMessages,
  ja: jaMessages,
  el: elMessages,
};

const STORAGE_KEY = "clio-dashboard-locale";

export function resolveInitialLocale(): DashboardLocale {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = (params.get("locale") ?? params.get("lang"))?.toLowerCase();
    if (fromQuery && (SUPPORTED_LOCALES as readonly string[]).includes(fromQuery)) {
      return fromQuery as DashboardLocale;
    }
    const stored = window.localStorage.getItem(STORAGE_KEY)?.toLowerCase();
    if (stored && (SUPPORTED_LOCALES as readonly string[]).includes(stored)) {
      return stored as DashboardLocale;
    }
  } catch {
    // Ignore storage/URL access errors.
  }
  return "en";
}

export function activateLocale(locale: DashboardLocale): void {
  i18n.loadAndActivate({ locale, messages: CATALOGS[locale] });
  document.documentElement.lang = locale;
  try {
    window.localStorage.setItem(STORAGE_KEY, locale);
  } catch {
    // Ignore storage errors.
  }
}

export { i18n };
