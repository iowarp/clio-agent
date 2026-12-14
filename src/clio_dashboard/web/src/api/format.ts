export function formatInt(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(
    Number.isFinite(value) ? value : 0,
  );
}

export function formatCompact(value: number, locale: string): string {
  const safe = Number.isFinite(value) ? value : 0;
  if (Math.abs(safe) < 1000) {
    return formatInt(safe, locale);
  }
  return new Intl.NumberFormat(locale, {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(safe);
}

export function formatUsd(value: number, locale: string): string {
  const safe = Number.isFinite(value) ? value : 0;
  const digits = safe > 0 && safe < 0.01 ? 4 : safe < 1 ? 3 : 2;
  return new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: Math.min(digits, 2),
    maximumFractionDigits: digits,
  }).format(safe);
}

export function formatPercent(ratio: number, locale: string): string {
  const safe = Number.isFinite(ratio) ? Math.max(0, Math.min(1, ratio)) : 0;
  return new Intl.NumberFormat(locale, {
    style: "percent",
    maximumFractionDigits: 1,
  }).format(safe);
}

export function formatDurationMs(ms: number, locale: string): string {
  const safe = Number.isFinite(ms) ? Math.max(0, ms) : 0;
  if (safe < 1000) {
    return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(safe)} ms`;
  }
  if (safe < 60_000) {
    return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(safe / 1000)} s`;
  }
  const minutes = Math.floor(safe / 60_000);
  const seconds = Math.round((safe % 60_000) / 1000);
  return `${minutes}m ${seconds}s`;
}

export function formatBytes(bytes: number, locale: string): string {
  const safe = Number.isFinite(bytes) ? Math.max(0, bytes) : 0;
  if (safe < 1024) return `${formatInt(safe, locale)} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = safe / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(value)} ${units[idx]}`;
}

export function formatTimestamp(iso: string, locale: string): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

export function formatShortBucket(iso: string, locale: string, is24h: boolean): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(
    locale,
    is24h
      ? { hour: "2-digit", minute: "2-digit" }
      : { month: "short", day: "numeric" },
  ).format(date);
}
