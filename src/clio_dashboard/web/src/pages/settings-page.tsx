import { useState } from "react";
import { useLingui } from "@lingui/react/macro";
import { AlertTriangle, Check, Copy, Lock, ShieldCheck } from "lucide-react";
import type { ConsoleSettings } from "@/api/contracts";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatCompactNumber, formatRelativeTime } from "@/lib/format";

interface SettingsPageProps {
  settings: ConsoleSettings | null;
}

export function SettingsPage({ settings }: SettingsPageProps) {
  const { t } = useLingui();
  const [copied, setCopied] = useState(false);

  const origin =
    typeof window !== "undefined" && window.location.origin
      ? window.location.origin
      : "http://clio-console.internal:18400";

  const collectorYaml = `exporters:
  otlphttp/clio_console:
    endpoint: ${origin}/v1/otel
    headers:
      Authorization: "Bearer \${env:CLIO_CONSOLE_INGEST_TOKEN}"

service:
  pipelines:
    traces:
      exporters: [otlphttp/clio_console]
    metrics:
      exporters: [otlphttp/clio_console]
    logs:
      exporters: [otlphttp/clio_console]`;

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(collectorYaml);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard unavailable.
    }
  };

  if (!settings) {
    return (
      <EmptyState
        heading={t`Console settings unavailable`}
        description={t`The server did not expose /v1/org/console/settings.`}
      />
    );
  }

  return (
    <div className="flex flex-col gap-5">
      {/* Data source overview */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <Card className="lg:col-span-7">
          <CardHeader className="pb-2">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`Where data comes from`}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <dl className="grid grid-cols-1 gap-3 text-caption sm:grid-cols-2">
              <div className="rounded-lg border border-border p-3">
                <dt className="text-muted-foreground">{t`Traces endpoint`}</dt>
                <dd className="mt-0.5 font-mono text-foreground break-all">
                  POST {settings.otlp_endpoints.traces}
                </dd>
              </div>
              <div className="rounded-lg border border-border p-3">
                <dt className="text-muted-foreground">{t`Metrics endpoint`}</dt>
                <dd className="mt-0.5 font-mono text-foreground break-all">
                  POST {settings.otlp_endpoints.metrics}
                </dd>
              </div>
              <div className="rounded-lg border border-border p-3">
                <dt className="text-muted-foreground">{t`Last signal received`}</dt>
                <dd className="mt-0.5 font-medium text-foreground">
                  {settings.last_received_at
                    ? formatRelativeTime(settings.last_received_at)
                    : t`No signals received yet`}
                </dd>
              </div>
              <div className="rounded-lg border border-border p-3">
                <dt className="text-muted-foreground">{t`Ingest authentication`}</dt>
                <dd className="mt-0.5 flex items-center gap-1.5 font-medium">
                  {settings.ingest_auth_required ? (
                    <>
                      <Lock className="size-3.5 text-status-ok" aria-hidden="true" />
                      <span className="text-foreground">
                        {t`Bearer token required`}
                      </span>
                    </>
                  ) : (
                    <>
                      <AlertTriangle
                        className="size-3.5 text-status-warn shrink-0"
                        aria-hidden="true"
                      />
                      <span className="text-status-warn">
                        {t`No token set (warning)`}
                      </span>
                    </>
                  )}
                </dd>
              </div>
            </dl>

            <dl className="grid grid-cols-2 gap-3 text-caption sm:grid-cols-4">
              <div className="rounded-md bg-muted/40 p-2.5">
                <dt className="text-muted-foreground">{t`Batches`}</dt>
                <dd className="mt-0.5 text-meta font-semibold tabular-nums text-foreground">
                  {formatCompactNumber(settings.totals.batches)}
                </dd>
              </div>
              <div className="rounded-md bg-muted/40 p-2.5">
                <dt className="text-muted-foreground">{t`Spans received`}</dt>
                <dd className="mt-0.5 text-meta font-semibold tabular-nums text-foreground">
                  {formatCompactNumber(settings.totals.spans)}
                </dd>
              </div>
              <div className="rounded-md bg-muted/40 p-2.5">
                <dt className="text-muted-foreground">{t`Metrics received`}</dt>
                <dd className="mt-0.5 text-meta font-semibold tabular-nums text-foreground">
                  {formatCompactNumber(settings.totals.metrics)}
                </dd>
              </div>
              <div className="rounded-md bg-muted/40 p-2.5">
                <dt className="text-muted-foreground">{t`Fields removed for privacy`}</dt>
                <dd className="mt-0.5 text-meta font-semibold tabular-nums text-status-warn">
                  {formatCompactNumber(settings.totals.stripped_forbidden_attributes)}
                </dd>
              </div>
            </dl>
          </CardContent>
        </Card>

        {/* Privacy & retention */}
        <Card className="lg:col-span-5">
          <CardHeader className="pb-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="size-4 text-status-ok" aria-hidden="true" />
              <CardTitle className="text-heading font-semibold text-foreground">
                {t`Privacy & retention`}
              </CardTitle>
            </div>
          </CardHeader>
          <CardContent className="space-y-3 text-caption">
            <p className="text-muted-foreground">
              {t`Operational metadata only. Prompts, responses, tool arguments, file paths, and PII are dropped at ingest and never persisted.`}
            </p>
            <dl className="grid grid-cols-2 gap-2">
              <div className="rounded-md border border-border p-2">
                <dt className="text-muted-foreground">{t`Retention`}</dt>
                <dd className="mt-0.5 font-semibold text-foreground">
                  {settings.retention_days} {t`days`}
                </dd>
              </div>
              <div className="rounded-md border border-border p-2">
                <dt className="text-muted-foreground">{t`Bind address`}</dt>
                <dd className="mt-0.5 font-mono text-foreground truncate">
                  {settings.bind_address}
                </dd>
              </div>
            </dl>
            <div className="space-y-1.5">
              <div className="font-medium text-foreground">
                {t`Blocked attributes stripped at ingest`}
              </div>
              <div className="flex flex-wrap gap-1">
                {settings.forbidden_attributes_blocked.map((attr) => (
                  <span
                    key={attr}
                    className="rounded border border-border bg-muted/40 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
                  >
                    {attr}
                  </span>
                ))}
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Active collectors / senders */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-heading font-semibold text-foreground">
            {t`Connected OTel collectors & senders`}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {settings.collectors.length === 0 ? (
            <EmptyState
              heading={t`No collectors have sent signals yet`}
              description={t`Point your organization's OTel Collector at POST /v1/otel/v1/traces to begin streaming.`}
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-ui">
                <thead>
                  <tr className="border-b border-border text-caption font-medium text-muted-foreground">
                    <th className="py-2 px-3">{t`Source host`}</th>
                    <th className="py-2 px-3">{t`Collector / agent`}</th>
                    <th className="py-2 px-3 text-right">{t`Batches`}</th>
                    <th className="py-2 px-3 text-right">{t`Records received`}</th>
                    <th className="py-2 px-3 text-right">{t`Fields removed for privacy`}</th>
                    <th className="py-2 px-3 text-right">{t`Last seen`}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/70">
                  {settings.collectors.map((c) => (
                    <tr key={`${c.source}-${c.user_agent}`}>
                      <td className="py-2 px-3 font-mono text-foreground">{c.source}</td>
                      <td className="py-2 px-3 text-muted-foreground">{c.user_agent}</td>
                      <td className="py-2 px-3 text-right tabular-nums">{c.batches}</td>
                      <td className="py-2 px-3 text-right tabular-nums">
                        {formatCompactNumber(c.accepted_items)}
                      </td>
                      <td className="py-2 px-3 text-right tabular-nums text-status-warn">
                        {c.stripped_attributes}
                      </td>
                      <td className="py-2 px-3 text-right tabular-nums text-muted-foreground">
                        {formatRelativeTime(c.last_seen_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {/* OTel Collector YAML snippet */}
      <Card>
        <CardHeader className="pb-2">
          <div className="flex items-center justify-between gap-2">
            <CardTitle className="text-heading font-semibold text-foreground">
              {t`OTel Collector exporter configuration`}
            </CardTitle>
            <Button type="button" variant="outline" size="sm" onClick={handleCopy}>
              {copied ? (
                <Check className="size-3.5 text-status-ok" aria-hidden="true" />
              ) : (
                <Copy className="size-3.5" aria-hidden="true" />
              )}
              <span>{copied ? t`Copied` : t`Copy YAML`}</span>
            </Button>
          </div>
        </CardHeader>
        <CardContent>
          <pre className="overflow-x-auto rounded-lg border border-border bg-muted/40 p-3 font-mono text-caption text-foreground">
            {collectorYaml}
          </pre>
        </CardContent>
      </Card>
    </div>
  );
}
