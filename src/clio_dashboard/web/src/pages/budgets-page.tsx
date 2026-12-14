import { useEffect, useState } from "react";
import { useLingui } from "@lingui/react/macro";
import { Check, Save } from "lucide-react";
import type {
  ConsoleBudgetsConfig,
  TeamBudgetConfig,
  TelemetryTimeseriesPoint,
  TimeWindowPreset,
} from "@/api/contracts";
import { saveConsoleBudgets } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatCurrency } from "@/lib/format";
import { type EnrichedTeamRow, forecastMonthlySpend } from "@/lib/org-metrics";
import { cn } from "@/lib/utils";

interface BudgetsPageProps {
  budgets: ConsoleBudgetsConfig;
  teams: EnrichedTeamRow[];
  totalSpend: number;
  timeseries: TelemetryTimeseriesPoint[];
  window: TimeWindowPreset;
  onBudgetsSaved: (updated: ConsoleBudgetsConfig) => void;
}

export function BudgetsPage({
  budgets,
  teams,
  totalSpend,
  timeseries,
  window,
  onBudgetsSaved,
}: BudgetsPageProps) {
  const { t } = useLingui();
  const [draft, setDraft] = useState<ConsoleBudgetsConfig>(budgets);
  const [saving, setSaving] = useState(false);
  const [savedFlag, setSavedFlag] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    const existing = new Map(budgets.teams.map((row) => [row.org_unit, row]));
    const mergedTeams: TeamBudgetConfig[] = teams.map((team) => {
      const cfg = existing.get(team.org_unit);
      return (
        cfg ?? {
          org_unit: team.org_unit,
          monthly_budget_usd: Math.max(25, Math.ceil(team.estimated_cost_usd * 1.2)),
          licensed_seats: Math.max(team.active_seats, 5),
          alert_threshold_pct: budgets.default_alert_threshold_pct || 85,
        }
      );
    });
    for (const cfg of budgets.teams) {
      if (!mergedTeams.some((m) => m.org_unit === cfg.org_unit)) {
        mergedTeams.push(cfg);
      }
    }
    setDraft({ ...budgets, teams: mergedTeams });
  }, [budgets, teams]);

  const spendByTeam = new Map(
    teams.map((row) => [row.org_unit, row.estimated_cost_usd]),
  );

  const totalBudget = draft.teams.reduce(
    (acc, row) => acc + (Number(row.monthly_budget_usd) || 0),
    0,
  );
  const totalSeats = draft.teams.reduce(
    (acc, row) => acc + (Number(row.licensed_seats) || 0),
    0,
  );
  const projectedTotal = forecastMonthlySpend(totalSpend, timeseries, window);
  const overBudgetCount = draft.teams.filter((row) => {
    const spent = spendByTeam.get(row.org_unit) ?? 0;
    return row.monthly_budget_usd > 0 && spent >= row.monthly_budget_usd;
  }).length;

  const updateTeamField = (
    orgUnit: string,
    field: keyof TeamBudgetConfig,
    value: number,
  ) => {
    setSavedFlag(false);
    setDraft((prev) => ({
      ...prev,
      teams: prev.teams.map((row) =>
        row.org_unit === orgUnit ? { ...row, [field]: value } : row,
      ),
    }));
  };

  const handleSave = async () => {
    setSaving(true);
    setErrorMsg(null);
    try {
      const payload: ConsoleBudgetsConfig = {
        ...draft,
        org_monthly_budget_usd: totalBudget,
        org_licensed_seats: totalSeats,
      };
      const saved = await saveConsoleBudgets(payload);
      onBudgetsSaved(saved);
      setSavedFlag(true);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : t`Failed to save budget configuration.`,
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex flex-col gap-5">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-4">
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-caption font-medium text-muted-foreground">
              {t`Org monthly budget`}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-2xl font-semibold tabular-nums text-foreground">
            {formatCurrency(totalBudget)}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-caption font-medium text-muted-foreground">
              {t`Spend in window`}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-2xl font-semibold tabular-nums text-foreground">
            {formatCurrency(totalSpend)}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-caption font-medium text-muted-foreground">
              {t`Projected 30d spend`}
            </CardTitle>
          </CardHeader>
          <CardContent className="text-2xl font-semibold tabular-nums text-foreground">
            {formatCurrency(projectedTotal)}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-caption font-medium text-muted-foreground">
              {t`Teams over budget`}
            </CardTitle>
          </CardHeader>
          <CardContent
            className={cn(
              "text-2xl font-semibold tabular-nums",
              overBudgetCount > 0 ? "text-status-error" : "text-status-ok",
            )}
          >
            {overBudgetCount}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle className="text-heading font-semibold text-foreground">
                {t`Team budget caps & alert thresholds`}
              </CardTitle>
              <p className="text-caption text-muted-foreground">
                {t`Persisted in console storage and used to compute utilization and Needs Attention alerts.`}
              </p>
            </div>
            <div className="flex items-center gap-2">
              {savedFlag ? (
                <span className="inline-flex items-center gap-1 text-caption font-medium text-status-ok">
                  <Check className="size-3.5" aria-hidden="true" />
                  {t`Saved`}
                </span>
              ) : null}
              <Button
                type="button"
                size="sm"
                onClick={handleSave}
                disabled={saving}
              >
                <Save className="size-3.5" aria-hidden="true" />
                <span>{saving ? t`Saving...` : t`Save budgets`}</span>
              </Button>
            </div>
          </div>
          {errorMsg ? (
            <p className="text-caption text-status-error">{errorMsg}</p>
          ) : null}
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-ui">
              <thead>
                <tr className="border-b border-border text-caption font-medium text-muted-foreground">
                  <th className="py-2.5 px-3">{t`Team`}</th>
                  <th className="py-2.5 px-3 text-right">{t`Actual spend`}</th>
                  <th className="py-2.5 px-3 text-right">{t`Monthly budget (USD)`}</th>
                  <th className="py-2.5 px-3 text-right">{t`Licensed seats`}</th>
                  <th className="py-2.5 px-3 text-right">{t`Alert threshold (%)`}</th>
                  <th className="py-2.5 px-3 text-right">{t`Utilization`}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {draft.teams.map((row) => {
                  const spent = spendByTeam.get(row.org_unit) ?? 0;
                  const pct =
                    row.monthly_budget_usd > 0
                      ? (spent / row.monthly_budget_usd) * 100
                      : 0;
                  return (
                    <tr key={row.org_unit}>
                      <td className="py-2.5 px-3 font-medium text-foreground">
                        {row.org_unit}
                      </td>
                      <td className="py-2.5 px-3 text-right tabular-nums">
                        {formatCurrency(spent)}
                      </td>
                      <td className="py-2.5 px-3 text-right">
                        <input
                          type="number"
                          min={0}
                          step={10}
                          aria-label={t`Monthly budget for ${row.org_unit}`}
                          value={row.monthly_budget_usd}
                          onChange={(e) =>
                            updateTeamField(
                              row.org_unit,
                              "monthly_budget_usd",
                              Math.max(0, Number(e.target.value) || 0),
                            )
                          }
                          className="h-8 w-24 rounded-md border border-border bg-background px-2 text-right tabular-nums text-foreground"
                        />
                      </td>
                      <td className="py-2.5 px-3 text-right">
                        <input
                          type="number"
                          min={0}
                          step={1}
                          aria-label={t`Licensed seats for ${row.org_unit}`}
                          value={row.licensed_seats}
                          onChange={(e) =>
                            updateTeamField(
                              row.org_unit,
                              "licensed_seats",
                              Math.max(0, Number(e.target.value) || 0),
                            )
                          }
                          className="h-8 w-20 rounded-md border border-border bg-background px-2 text-right tabular-nums text-foreground"
                        />
                      </td>
                      <td className="py-2.5 px-3 text-right">
                        <input
                          type="number"
                          min={10}
                          max={200}
                          step={5}
                          aria-label={t`Alert threshold for ${row.org_unit}`}
                          value={row.alert_threshold_pct}
                          onChange={(e) =>
                            updateTeamField(
                              row.org_unit,
                              "alert_threshold_pct",
                              Math.max(10, Number(e.target.value) || 85),
                            )
                          }
                          className="h-8 w-20 rounded-md border border-border bg-background px-2 text-right tabular-nums text-foreground"
                        />
                      </td>
                      <td className="py-2.5 px-3 text-right tabular-nums">
                        <span
                          className={cn(
                            "font-semibold",
                            pct >= 100
                              ? "text-status-error"
                              : pct >= row.alert_threshold_pct
                                ? "text-status-warn"
                                : "text-status-ok",
                          )}
                        >
                          {Math.round(pct)}%
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
