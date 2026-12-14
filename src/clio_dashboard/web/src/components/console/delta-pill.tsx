import { TrendingDown, TrendingUp } from "lucide-react";
import { HintTooltip } from "@/components/shared/hint-tooltip";
import { cn } from "@/lib/utils";

interface DeltaPillProps {
  value: number | null;
  suffix?: "%" | " pts";
  invertGood?: boolean;
  hint?: string;
}

export function DeltaPill({
  value,
  suffix = "%",
  invertGood = false,
  hint,
}: DeltaPillProps) {
  if (value === null || !Number.isFinite(value)) {
    return null;
  }

  const rounded = Math.abs(value) >= 10 ? value.toFixed(0) : value.toFixed(1);
  const isUp = value > 0;
  const isNeutral = Math.abs(value) < 0.1;
  const isPositiveOutcome = isNeutral ? true : invertGood ? !isUp : isUp;

  const badge = (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-caption font-medium tabular-nums",
        isNeutral
          ? "bg-muted text-muted-foreground"
          : isPositiveOutcome
            ? "bg-status-ok/15 text-status-ok"
            : "bg-status-error/15 text-status-error",
      )}
    >
      {!isNeutral ? (
        isUp ? (
          <TrendingUp className="size-3 shrink-0" aria-hidden="true" />
        ) : (
          <TrendingDown className="size-3 shrink-0" aria-hidden="true" />
        )
      ) : null}
      <span>
        {isUp ? "+" : ""}
        {rounded}
        {suffix}
      </span>
    </span>
  );

  if (!hint) return badge;
  return <HintTooltip label={hint}>{badge}</HintTooltip>;
}
