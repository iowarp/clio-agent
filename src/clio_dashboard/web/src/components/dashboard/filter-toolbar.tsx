import { Trans, useLingui } from "@lingui/react/macro";
import { Calendar, Filter, RotateCcw } from "lucide-react";
import type {
  CapabilityKind,
  RolloutRing,
  TelemetryQueryFilters,
  TelemetryScope,
  TimeWindowPreset,
} from "@/api/contracts";
import { HintTooltip } from "@/components/shared/hint-tooltip";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";

interface FilterOptions {
  providers: string[];
  models: string[];
  cohorts: string[];
  errorCodes: string[];
}

interface FilterToolbarProps {
  scope: TelemetryScope;
  filters: TelemetryQueryFilters;
  options: FilterOptions;
  onChange: (next: TelemetryQueryFilters) => void;
  onReset: () => void;
}

const WINDOW_PRESETS: TimeWindowPreset[] = ["24h", "7d", "30d", "90d"];
const ALL_VALUE = "__all__";

export function FilterToolbar({
  scope,
  filters,
  options,
  onChange,
  onReset,
}: FilterToolbarProps) {
  const { t } = useLingui();

  const hasFacetFilters = Boolean(
    filters.orgUnit ||
      filters.providerId ||
      filters.modelId ||
      filters.capabilityKind ||
      filters.rolloutRing ||
      filters.errorCode ||
      filters.window === "custom",
  );

  const windowLabel = (preset: TimeWindowPreset): string => {
    switch (preset) {
      case "24h":
        return t`24h`;
      case "7d":
        return t`7d`;
      case "30d":
        return t`30d`;
      case "90d":
        return t`90d`;
      case "custom":
        return t`Custom`;
    }
  };

  return (
    <section
      aria-label={t`Telemetry filters`}
      className="flex flex-wrap items-center gap-2 py-3"
    >
      {/* Window preset switcher */}
      <div className="inline-flex items-center rounded-md border border-border bg-card p-0.5">
        {WINDOW_PRESETS.map((preset) => (
          <button
            key={preset}
            type="button"
            onClick={() =>
              onChange({
                ...filters,
                window: preset,
                startIso: undefined,
                endIso: undefined,
              })
            }
            className={cn(
              "cursor-pointer rounded-sm px-2.5 py-1 text-meta font-medium transition-colors",
              filters.window === preset
                ? "bg-accent text-accent-foreground"
                : "text-muted-foreground hover:text-foreground hover:bg-hover",
            )}
          >
            {windowLabel(preset)}
          </button>
        ))}

        {/* Custom range popover */}
        <Popover>
          <HintTooltip label={t`Choose custom UTC date range`}>
            <PopoverTrigger asChild>
              <button
                type="button"
                className={cn(
                  "inline-flex cursor-pointer items-center gap-1 rounded-sm px-2 py-1 text-meta font-medium transition-colors",
                  filters.window === "custom"
                    ? "bg-accent text-accent-foreground"
                    : "text-muted-foreground hover:text-foreground hover:bg-hover",
                )}
              >
                <Calendar className="size-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">
                  <Trans>Custom</Trans>
                </span>
              </button>
            </PopoverTrigger>
          </HintTooltip>
          <PopoverContent align="start" className="w-72 p-3">
            <div className="flex flex-col gap-2.5">
              <p className="text-menu font-medium text-foreground">
                <Trans>Custom time range</Trans>
              </p>
              <label className="flex flex-col gap-1 text-caption text-muted-foreground">
                <span>
                  <Trans>Start</Trans>
                </span>
                <input
                  type="datetime-local"
                  value={
                    filters.startIso ? filters.startIso.slice(0, 16) : ""
                  }
                  onChange={(e) => {
                    const val = e.target.value;
                    if (!val) return;
                    onChange({
                      ...filters,
                      window: "custom",
                      startIso: new Date(val).toISOString(),
                      endIso: filters.endIso ?? new Date().toISOString(),
                    });
                  }}
                  className="rounded-sm border border-input bg-background px-2 py-1 text-meta text-foreground"
                />
              </label>
              <label className="flex flex-col gap-1 text-caption text-muted-foreground">
                <span>
                  <Trans>End</Trans>
                </span>
                <input
                  type="datetime-local"
                  value={filters.endIso ? filters.endIso.slice(0, 16) : ""}
                  onChange={(e) => {
                    const val = e.target.value;
                    if (!val) return;
                    onChange({
                      ...filters,
                      window: "custom",
                      startIso:
                        filters.startIso ??
                        new Date(Date.now() - 24 * 3600 * 1000).toISOString(),
                      endIso: new Date(val).toISOString(),
                    });
                  }}
                  className="rounded-sm border border-input bg-background px-2 py-1 text-meta text-foreground"
                />
              </label>
            </div>
          </PopoverContent>
        </Popover>
      </div>

      <div className="inline-flex items-center gap-1.5 text-caption text-muted-foreground ml-1">
        <Filter className="size-3.5" aria-hidden="true" />
      </div>

      {/* Provider filter */}
      <Select
        value={filters.providerId || ALL_VALUE}
        onValueChange={(val) =>
          onChange({
            ...filters,
            providerId: val === ALL_VALUE ? undefined : val,
          })
        }
      >
        <SelectTrigger
          size="sm"
          aria-label={t`Provider`}
          className="h-8 w-auto min-w-[120px] cursor-pointer bg-card text-meta"
        >
          <SelectValue placeholder={t`All providers`} />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL_VALUE} className="cursor-pointer text-meta">
            <Trans>All providers</Trans>
          </SelectItem>
          {options.providers.map((p) => (
            <SelectItem key={p} value={p} className="cursor-pointer text-meta">
              {p}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      {/* Model filter */}
      <Select
        value={filters.modelId || ALL_VALUE}
        onValueChange={(val) =>
          onChange({
            ...filters,
            modelId: val === ALL_VALUE ? undefined : val,
          })
        }
      >
        <SelectTrigger
          size="sm"
          aria-label={t`Model`}
          className="h-8 w-auto min-w-[130px] max-w-[220px] cursor-pointer bg-card text-meta"
        >
          <SelectValue placeholder={t`All models`} />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL_VALUE} className="cursor-pointer text-meta">
            <Trans>All models</Trans>
          </SelectItem>
          {options.models.map((m) => (
            <SelectItem key={m} value={m} className="cursor-pointer text-meta">
              {m}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      {/* Capability kind filter */}
      <Select
        value={filters.capabilityKind || ALL_VALUE}
        onValueChange={(val) =>
          onChange({
            ...filters,
            capabilityKind:
              val === ALL_VALUE ? "" : (val as CapabilityKind),
          })
        }
      >
        <SelectTrigger
          size="sm"
          aria-label={t`Capability kind`}
          className="h-8 w-auto min-w-[130px] cursor-pointer bg-card text-meta"
        >
          <SelectValue placeholder={t`All capabilities`} />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL_VALUE} className="cursor-pointer text-meta">
            <Trans>All capabilities</Trans>
          </SelectItem>
          <SelectItem value="tool" className="cursor-pointer text-meta">
            <Trans>Tools</Trans>
          </SelectItem>
          <SelectItem value="skill" className="cursor-pointer text-meta">
            <Trans>Skills</Trans>
          </SelectItem>
          <SelectItem value="viewer" className="cursor-pointer text-meta">
            <Trans>Viewers</Trans>
          </SelectItem>
          <SelectItem
            value="compute_adapter"
            className="cursor-pointer text-meta"
          >
            <Trans>Compute adapters</Trans>
          </SelectItem>
        </SelectContent>
      </Select>

      {/* Organization-only Cohort & Rollout Ring filters */}
      {scope === "organization" ? (
        <>
          <Select
            value={filters.orgUnit || ALL_VALUE}
            onValueChange={(val) =>
              onChange({
                ...filters,
                orgUnit: val === ALL_VALUE ? undefined : val,
              })
            }
          >
            <SelectTrigger
              size="sm"
              aria-label={t`Cohort`}
              className="h-8 w-auto min-w-[120px] cursor-pointer bg-card text-meta"
            >
              <SelectValue placeholder={t`All cohorts`} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL_VALUE} className="cursor-pointer text-meta">
                <Trans>All cohorts</Trans>
              </SelectItem>
              {options.cohorts.map((c) => (
                <SelectItem
                  key={c}
                  value={c}
                  className="cursor-pointer text-meta"
                >
                  {c}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Select
            value={filters.rolloutRing || ALL_VALUE}
            onValueChange={(val) =>
              onChange({
                ...filters,
                rolloutRing: val === ALL_VALUE ? "" : (val as RolloutRing),
              })
            }
          >
            <SelectTrigger
              size="sm"
              aria-label={t`Rollout ring`}
              className="h-8 w-auto min-w-[115px] cursor-pointer bg-card text-meta"
            >
              <SelectValue placeholder={t`All rings`} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL_VALUE} className="cursor-pointer text-meta">
                <Trans>All rings</Trans>
              </SelectItem>
              <SelectItem value="canary" className="cursor-pointer text-meta">
                <Trans>Canary</Trans>
              </SelectItem>
              <SelectItem value="pilot" className="cursor-pointer text-meta">
                <Trans>Pilot</Trans>
              </SelectItem>
              <SelectItem value="general" className="cursor-pointer text-meta">
                <Trans>General</Trans>
              </SelectItem>
            </SelectContent>
          </Select>
        </>
      ) : null}

      {/* Error code filter when errors exist */}
      {options.errorCodes.length > 0 ? (
        <Select
          value={filters.errorCode || ALL_VALUE}
          onValueChange={(val) =>
            onChange({
              ...filters,
              errorCode: val === ALL_VALUE ? undefined : val,
            })
          }
        >
          <SelectTrigger
            size="sm"
            aria-label={t`Error code`}
            className="h-8 w-auto min-w-[125px] cursor-pointer bg-card text-meta"
          >
            <SelectValue placeholder={t`All errors`} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL_VALUE} className="cursor-pointer text-meta">
              <Trans>All errors</Trans>
            </SelectItem>
            {options.errorCodes.map((code) => (
              <SelectItem
                key={code}
                value={code}
                className="cursor-pointer font-mono text-caption"
              >
                {code}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : null}

      {hasFacetFilters ? (
        <HintTooltip label={t`Reset all filters`}>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onReset}
            className="h-8 cursor-pointer gap-1 px-2 text-meta text-muted-foreground hover:text-foreground"
          >
            <RotateCcw className="size-3.5" aria-hidden="true" />
            <span>
              <Trans>Reset</Trans>
            </span>
          </Button>
        </HintTooltip>
      ) : null}
    </section>
  );
}
