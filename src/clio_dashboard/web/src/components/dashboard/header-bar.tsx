import { Trans, useLingui } from "@lingui/react/macro";
import {
  Activity,
  Building2,
  Globe,
  Laptop,
  Moon,
  RefreshCw,
  ShieldCheck,
  Sun,
} from "lucide-react";
import type { TelemetryScope, TelemetryStorageStatus } from "@/api/contracts";
import { formatBytes } from "@/api/format";
import { HintTooltip } from "@/components/shared/hint-tooltip";
import { StatusIndicator } from "@/components/shared/status-indicator";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  type DashboardLocale,
  LOCALE_LABELS,
  SUPPORTED_LOCALES,
} from "@/i18n";
import { cn } from "@/lib/utils";
import type { DashboardTheme } from "@/theme/use-theme";

interface HeaderBarProps {
  scope: TelemetryScope;
  onScopeChange: (scope: TelemetryScope) => void;
  orgAvailable: boolean;
  theme: DashboardTheme;
  onToggleTheme: () => void;
  locale: DashboardLocale;
  onLocaleChange: (locale: DashboardLocale) => void;
  onRefresh: () => void;
  isRefreshing: boolean;
  localStatus?: TelemetryStorageStatus;
}

export function HeaderBar({
  scope,
  onScopeChange,
  orgAvailable,
  theme,
  onToggleTheme,
  locale,
  onLocaleChange,
  onRefresh,
  isRefreshing,
  localStatus,
}: HeaderBarProps) {
  const { t } = useLingui();

  const spoolBytes = localStatus?.otel_spool_queued_bytes ?? 0;
  const failedBatches = localStatus?.otel_spool_failed_batches ?? 0;

  return (
    <header className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between pb-4 border-b border-border">
      <div className="flex items-start gap-3 min-w-0">
        <div
          className="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-lg border border-border bg-card shadow-xs"
          style={{
            color: "var(--chart-1)",
            backgroundColor:
              "color-mix(in srgb, var(--chart-1) 12%, var(--card))",
            borderColor:
              "color-mix(in srgb, var(--chart-1) 28%, var(--border))",
          }}
          aria-hidden="true"
        >
          <Activity className="size-4" />
        </div>
        <div className="flex flex-col gap-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <h1 className="text-title font-heading font-semibold tracking-tight text-foreground truncate">
              <Trans>CLIO Telemetry</Trans>
            </h1>
            {scope === "local" && localStatus ? (
              <HintTooltip
                label={
                  localStatus.otel_enabled
                    ? t`Remote OTLP export active. Queued spool: ${formatBytes(spoolBytes, locale)}`
                    : t`Local rollup only. Remote OTLP export is off.`
                }
              >
                <span className="inline-flex cursor-default items-center rounded-full border border-border bg-card px-2 py-0.5">
                  <StatusIndicator
                    tone={
                      failedBatches > 0
                        ? "degraded"
                        : localStatus.otel_enabled
                          ? "healthy"
                          : "info"
                    }
                    label={
                      failedBatches > 0
                        ? t`Spool retrying`
                        : localStatus.otel_enabled
                          ? t`Export active`
                          : t`Local only`
                    }
                  />
                </span>
              </HintTooltip>
            ) : scope === "organization" && orgAvailable ? (
              <HintTooltip
                label={t`Connected to the Organization Hub aggregating metadata-only OTLP rollups`}
              >
                <span className="inline-flex cursor-default items-center rounded-full border border-border bg-card px-2 py-0.5">
                  <StatusIndicator tone="healthy" label={t`Hub connected`} />
                </span>
              </HintTooltip>
            ) : null}
            <HintTooltip
              label={t`Zero prompts, tool outputs, file paths, or personal data are collected or stored.`}
            >
              <span className="inline-flex cursor-default items-center gap-1 rounded-full border border-border bg-secondary px-2 py-0.5 text-caption font-medium text-muted-foreground">
                <ShieldCheck className="size-3 shrink-0" aria-hidden="true" />
                <span>
                  <Trans>Metadata only</Trans>
                </span>
              </span>
            </HintTooltip>
          </div>
          <p className="text-meta text-muted-foreground truncate">
            <Trans>
              Operational cost, latency, capability adoption, and fleet health
            </Trans>
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2 shrink-0">
        {/* Scope segmented control */}
        <div
          role="tablist"
          aria-label={t`Telemetry scope`}
          className="inline-flex items-center rounded-md border border-border bg-secondary p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={scope === "local"}
            onClick={() => onScopeChange("local")}
            className={cn(
              "inline-flex cursor-pointer items-center gap-1.5 rounded-sm px-2.5 py-1 text-menu font-medium transition-colors",
              scope === "local"
                ? "bg-card text-foreground shadow-xs"
                : "text-muted-foreground hover:text-foreground hover:bg-hover",
            )}
          >
            <Laptop className="size-3.5 shrink-0" aria-hidden="true" />
            <span>
              <Trans>This CLIO</Trans>
            </span>
          </button>

          <HintTooltip
            label={
              orgAvailable
                ? t`View institution-wide Hub rollups across enrolled seats`
                : t`Organization rollups require a CLIO Hub instance`
            }
          >
            <button
              type="button"
              role="tab"
              aria-selected={scope === "organization"}
              onClick={() => onScopeChange("organization")}
              className={cn(
                "inline-flex cursor-pointer items-center gap-1.5 rounded-sm px-2.5 py-1 text-menu font-medium transition-colors",
                scope === "organization"
                  ? "bg-card text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground hover:bg-hover",
              )}
            >
              <Building2 className="size-3.5 shrink-0" aria-hidden="true" />
              <span>
                <Trans>Organization</Trans>
              </span>
            </button>
          </HintTooltip>
        </div>

        {/* Refresh */}
        <HintTooltip label={t`Refresh telemetry data`}>
          <Button
            type="button"
            variant="outline"
            size="icon-sm"
            onClick={onRefresh}
            aria-label={t`Refresh telemetry data`}
            className="cursor-pointer"
          >
            <RefreshCw
              className={cn("size-3.5", isRefreshing && "animate-spin")}
              aria-hidden="true"
            />
          </Button>
        </HintTooltip>

        {/* Locale menu */}
        <DropdownMenu>
          <HintTooltip label={t`Language`}>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="outline"
                size="sm"
                aria-label={t`Language`}
                className="cursor-pointer gap-1.5 px-2.5 text-menu"
              >
                <Globe className="size-3.5 shrink-0" aria-hidden="true" />
                <span className="uppercase">{locale}</span>
              </Button>
            </DropdownMenuTrigger>
          </HintTooltip>
          <DropdownMenuContent align="end">
            {SUPPORTED_LOCALES.map((code) => (
              <DropdownMenuItem
                key={code}
                onClick={() => onLocaleChange(code)}
                className={cn(
                  "cursor-pointer justify-between gap-4 text-menu",
                  locale === code && "bg-accent text-accent-foreground font-medium",
                )}
              >
                <span>{LOCALE_LABELS[code]}</span>
                <span className="text-caption text-muted-foreground uppercase">
                  {code}
                </span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        {/* Theme toggle */}
        <HintTooltip
          label={
            theme === "dark"
              ? t`Switch to Light theme`
              : t`Switch to Dark theme`
          }
        >
          <Button
            type="button"
            variant="outline"
            size="icon-sm"
            onClick={onToggleTheme}
            aria-label={
              theme === "dark"
                ? t`Switch to Light theme`
                : t`Switch to Dark theme`
            }
            className="cursor-pointer"
          >
            {theme === "dark" ? (
              <Sun className="size-3.5" aria-hidden="true" />
            ) : (
              <Moon className="size-3.5" aria-hidden="true" />
            )}
          </Button>
        </HintTooltip>
      </div>
    </header>
  );
}
