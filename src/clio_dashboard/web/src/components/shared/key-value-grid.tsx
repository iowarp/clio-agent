import * as React from "react";
import { cn } from "@/lib/utils";

export interface KeyValueItem {
  label: string;
  value: React.ReactNode;
  mono?: boolean;
}

interface KeyValueGridProps {
  items: KeyValueItem[];
  className?: string;
}

export function KeyValueGrid({ items, className }: KeyValueGridProps) {
  return (
    <dl className={cn("grid grid-cols-2 gap-x-4 gap-y-3", className)}>
      {items.map((item) => (
        <div key={item.label} className="min-w-0">
          <dt className="text-caption text-muted-foreground truncate">
            {item.label}
          </dt>
          <dd
            className={cn(
              "mt-0.5 text-ui text-foreground truncate",
              item.mono && "font-mono text-meta",
            )}
          >
            {item.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}
