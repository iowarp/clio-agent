import * as React from "react";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";

interface HintTooltipProps {
  label: string;
  children: React.ReactElement;
  side?: "top" | "right" | "bottom" | "left";
}

/**
 * Single shared tooltip primitive for all hints and icon labels.
 * Avoid browser-native tooltip attributes across the dashboard.
 */
export function HintTooltip({ label, children, side = "top" }: HintTooltipProps) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      <TooltipContent
        side={side}
        className="bg-tooltip text-tooltip-foreground text-caption px-2 py-1 rounded-sm shadow-sm"
      >
        {label}
      </TooltipContent>
    </Tooltip>
  );
}
