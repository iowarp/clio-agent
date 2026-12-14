import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";

export type StatusTone = "healthy" | "degraded" | "error" | "info";

interface StatusIndicatorProps {
  tone: StatusTone;
  label: string;
  className?: string;
}

const TONE_CONFIG: Record<
  StatusTone,
  { icon: typeof CheckCircle2; colorClass: string }
> = {
  healthy: { icon: CheckCircle2, colorClass: "text-success" },
  degraded: { icon: AlertTriangle, colorClass: "text-warning" },
  error: { icon: XCircle, colorClass: "text-destructive-text" },
  info: { icon: Info, colorClass: "text-info" },
};

/**
 * CLIO shared status indicator: icon plus translated label, never color alone
 * and never a tinted status pill.
 */
export function StatusIndicator({ tone, label, className }: StatusIndicatorProps) {
  const { icon: Icon, colorClass } = TONE_CONFIG[tone];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 text-meta font-medium whitespace-nowrap",
        className,
      )}
    >
      <Icon className={cn("size-3.5 shrink-0", colorClass)} aria-hidden="true" />
      <span className="truncate">{label}</span>
    </span>
  );
}
