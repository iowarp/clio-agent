import { useLingui } from "@lingui/react/macro";
import type { RuntimePosture } from "@/api/contracts";
import { StatusIndicator } from "@/components/shared/status-indicator";

interface PostureBadgeProps {
  posture: RuntimePosture;
  className?: string;
}

export function PostureBadge({ posture, className }: PostureBadgeProps) {
  const { t } = useLingui();
  const label =
    posture === "error"
      ? t`Error`
      : posture === "degraded"
        ? t`Degraded`
        : t`Healthy`;
  return <StatusIndicator tone={posture} label={label} className={className} />;
}
