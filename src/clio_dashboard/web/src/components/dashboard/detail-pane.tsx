import { Trans, useLingui } from "@lingui/react/macro";
import { ExternalLink } from "lucide-react";
import type {
  CapabilityUsageRow,
  CohortUsageRow,
  FailureHotspotRow,
  FleetClientRow,
  ModelUsageRow,
  TelemetryScope,
} from "@/api/contracts";
import {
  formatBytes,
  formatCompact,
  formatDurationMs,
  formatInt,
  formatPercent,
  formatTimestamp,
  formatUsd,
} from "@/api/format";
import {
  Timeline,
  TimelineContent,
  TimelineDate,
  TimelineHeader,
  TimelineIndicator,
  TimelineItem,
  TimelineSeparator,
  TimelineTitle,
} from "@/components/reui/timeline";
import {
  KeyValueGrid,
  type KeyValueItem,
} from "@/components/shared/key-value-grid";
import { StatusIndicator } from "@/components/shared/status-indicator";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";

export type DetailSelection =
  | { kind: "model"; row: ModelUsageRow }
  | { kind: "cohort"; row: CohortUsageRow }
  | { kind: "capability"; row: CapabilityUsageRow }
  | { kind: "failure"; row: FailureHotspotRow }
  | { kind: "client"; row: FleetClientRow };

interface DetailPaneProps {
  scope: TelemetryScope;
  selection: DetailSelection | null;
  onClose: () => void;
  locale: string;
}

export function DetailPane({
  scope,
  selection,
  onClose,
  locale,
}: DetailPaneProps) {
  const { t } = useLingui();

  let heading = "";
  let subtitle = "";
  let items: KeyValueItem[] = [];

  if (selection?.kind === "model") {
    const r = selection.row;
    heading = r.model_id;
    subtitle = r.org_unit
      ? `${r.provider_id} (${r.org_unit})`
      : r.provider_id;
    items = [
      { label: t`Provider`, value: r.provider_id, mono: true },
      { label: t`Requests`, value: formatInt(r.request_count, locale) },
      { label: t`Estimated spend`, value: formatUsd(r.estimated_cost_usd, locale) },
      { label: t`Cache hit ratio`, value: formatPercent(r.cache_hit_ratio, locale) },
      { label: t`Input tokens`, value: formatInt(r.input_tokens, locale) },
      { label: t`Output tokens`, value: formatInt(r.output_tokens, locale) },
      { label: t`Cache read tokens`, value: formatInt(r.cache_read_tokens, locale) },
      { label: t`Cache write tokens`, value: formatInt(r.cache_creation_tokens, locale) },
      { label: t`Reasoning tokens`, value: formatInt(r.reasoning_tokens, locale) },
      { label: t`Errors`, value: formatInt(r.error_count, locale) },
      { label: t`P50 latency`, value: formatDurationMs(r.latency_p50_ms, locale) },
      { label: t`P95 latency`, value: formatDurationMs(r.latency_p95_ms, locale) },
    ];
  } else if (selection?.kind === "cohort") {
    const r = selection.row;
    heading = r.org_unit || t`Unassigned cohort`;
    subtitle = t`Organizational cohort rollup`;
    items = [
      { label: t`Active seats`, value: formatInt(r.active_seats, locale) },
      { label: t`Turns`, value: formatInt(r.turns, locale) },
      { label: t`Failed turns`, value: formatInt(r.failed_turns, locale) },
      { label: t`Success rate`, value: formatPercent(r.success_rate, locale) },
      { label: t`Total tokens`, value: formatCompact(r.total_tokens, locale) },
      { label: t`Estimated spend`, value: formatUsd(r.estimated_cost_usd, locale) },
      {
        label: t`Cache hit ratio`,
        value:
          r.cache_hit_ratio !== null
            ? formatPercent(r.cache_hit_ratio, locale)
            : "—",
      },
      {
        label: t`P95 latency`,
        value:
          r.turn_latency_p95_ms !== null
            ? formatDurationMs(r.turn_latency_p95_ms, locale)
            : "—",
      },
    ];
  } else if (selection?.kind === "capability") {
    const r = selection.row;
    heading = r.capability_name;
    subtitle = r.tool_family || r.capability_kind;
    items = [
      { label: t`Category`, value: r.capability_kind },
      { label: t`Family`, value: r.tool_family || "—" },
      { label: t`Invocations`, value: formatInt(r.invocations, locale) },
      { label: t`Succeeded`, value: formatInt(r.success_count, locale) },
      { label: t`Failed`, value: formatInt(r.failure_count, locale) },
      { label: t`Success rate`, value: formatPercent(r.success_rate, locale) },
      { label: t`P50 duration`, value: formatDurationMs(r.duration_p50_ms, locale) },
      { label: t`P95 duration`, value: formatDurationMs(r.duration_p95_ms, locale) },
      ...(scope === "organization"
        ? [{ label: t`Active seats`, value: formatInt(r.active_seats, locale) }]
        : []),
    ];
  } else if (selection?.kind === "failure") {
    const r = selection.row;
    heading = r.error_code;
    subtitle = r.operation_name || t`Operational failure signature`;
    items = [
      { label: t`Operation`, value: r.operation_name || "—" },
      { label: t`Occurrences`, value: formatInt(r.occurrences, locale) },
      { label: t`Provider`, value: r.provider_id || "—", mono: true },
      { label: t`Model`, value: r.model_id || "—", mono: true },
      { label: t`Capability`, value: r.capability_name || "—", mono: true },
      { label: t`P99 latency`, value: formatDurationMs(r.latency_p99_ms, locale) },
      ...(scope === "organization"
        ? [
            { label: t`Cohort`, value: r.org_unit || "—" },
            { label: t`Affected seats`, value: formatInt(r.affected_seats, locale) },
          ]
        : []),
    ];
  } else if (selection?.kind === "client") {
    const r = selection.row;
    heading = r.seat_id;
    subtitle = r.org_unit
      ? `${r.org_unit} (${r.client_version})`
      : r.client_version;
    items = [
      { label: t`Rollout ring`, value: r.rollout_ring },
      { label: t`Operating system`, value: `${r.os_type} ${r.host_arch}`.trim() },
      { label: t`Policy profile`, value: r.policy_profile_id || "—", mono: true },
      { label: t`Policy version`, value: r.policy_version || "—", mono: true },
      {
        label: t`Policy alignment`,
        value: (
          <StatusIndicator
            tone={r.policy_drift ? "degraded" : "healthy"}
            label={r.policy_drift ? t`Drifted` : t`Aligned`}
          />
        ),
      },
      {
        label: t`Sandbox posture`,
        value: (
          <StatusIndicator
            tone={r.sandbox_posture}
            label={r.sandbox_posture}
          />
        ),
      },
      {
        label: t`Storage posture`,
        value: (
          <StatusIndicator
            tone={r.clio_core_posture}
            label={r.clio_core_posture}
          />
        ),
      },
      {
        label: t`Queue posture`,
        value: (
          <StatusIndicator
            tone={r.provenance_queue_posture}
            label={r.provenance_queue_posture}
          />
        ),
      },
      { label: t`Queued OTLP spool`, value: formatBytes(r.spool_queued_bytes, locale) },
      { label: t`Turns in window`, value: formatInt(r.turns_in_window, locale) },
    ];
  }

  const localSessionId =
    scope === "local" && selection?.kind === "failure"
      ? selection.row.sample_session_id
      : null;

  return (
    <Sheet open={selection !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full sm:max-w-md overflow-y-auto">
        {selection ? (
          <div className="flex flex-col gap-5 p-2">
            <SheetHeader className="text-left">
              <SheetTitle className="font-mono text-h3 text-foreground break-all">
                {heading}
              </SheetTitle>
              <SheetDescription className="text-meta text-muted-foreground">
                {subtitle}
              </SheetDescription>
            </SheetHeader>

            <KeyValueGrid items={items} />

            {selection.kind === "failure" ? (
              <>
                <Separator />
                <div className="flex flex-col gap-3">
                  <p className="text-label font-medium text-muted-foreground">
                    <Trans>Observation window</Trans>
                  </p>
                  <Timeline defaultValue={2}>
                    <TimelineItem step={1}>
                      <TimelineHeader>
                        <TimelineSeparator />
                        <TimelineDate>
                          {formatTimestamp(selection.row.first_seen_at, locale)}
                        </TimelineDate>
                        <TimelineTitle className="text-meta">
                          <Trans>First seen in window</Trans>
                        </TimelineTitle>
                        <TimelineIndicator />
                      </TimelineHeader>
                      <TimelineContent className="text-caption">
                        <Trans>
                          Typed operational error recorded without prompt or
                          payload content.
                        </Trans>
                      </TimelineContent>
                    </TimelineItem>
                    <TimelineItem step={2}>
                      <TimelineHeader>
                        <TimelineDate>
                          {formatTimestamp(selection.row.last_seen_at, locale)}
                        </TimelineDate>
                        <TimelineTitle className="text-meta">
                          <Trans>Most recent occurrence</Trans>
                        </TimelineTitle>
                        <TimelineIndicator />
                      </TimelineHeader>
                      <TimelineContent className="text-caption">
                        {t`P99 duration ${formatDurationMs(selection.row.latency_p99_ms, locale)}`}
                      </TimelineContent>
                    </TimelineItem>
                  </Timeline>
                </div>

                {localSessionId ? (
                  <>
                    <Separator />
                    <div className="flex flex-col gap-2">
                      <p className="text-caption text-muted-foreground">
                        <Trans>
                          Inspect the full execution timeline and evidence in
                          CLIO without leaving your local workspace.
                        </Trans>
                      </p>
                      <Button asChild variant="outline" size="sm" className="w-fit">
                        <a
                          href={`/?session=${encodeURIComponent(localSessionId)}`}
                          className="cursor-pointer inline-flex items-center gap-1.5"
                        >
                          <span>
                            <Trans>Open session in CLIO</Trans>
                          </span>
                          <ExternalLink className="size-3.5" aria-hidden="true" />
                        </a>
                      </Button>
                    </div>
                  </>
                ) : null}
              </>
            ) : null}

            {selection.kind === "client" ? (
              <>
                <Separator />
                <Timeline defaultValue={1}>
                  <TimelineItem step={1}>
                    <TimelineHeader>
                      <TimelineDate>
                        {formatTimestamp(selection.row.last_seen_at, locale)}
                      </TimelineDate>
                      <TimelineTitle className="text-meta">
                        <Trans>Latest telemetry heartbeat</Trans>
                      </TimelineTitle>
                      <TimelineIndicator />
                    </TimelineHeader>
                    <TimelineContent className="text-caption">
                      <Trans>
                        Seat reported metadata-only operational metrics to the
                        Hub.
                      </Trans>
                    </TimelineContent>
                  </TimelineItem>
                </Timeline>
              </>
            ) : null}
          </div>
        ) : null}
      </SheetContent>
    </Sheet>
  );
}
