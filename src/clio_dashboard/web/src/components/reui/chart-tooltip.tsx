interface TooltipEntry {
  name?: string;
  value?: number;
  color?: string;
}

interface ChartTooltipProps {
  active?: boolean;
  label?: string;
  payload?: TooltipEntry[];
  valueFormatter?: (value: number, name: string) => string;
}

export function ChartTooltip({
  active,
  label,
  payload,
  valueFormatter,
}: ChartTooltipProps) {
  if (!active || !payload || payload.length === 0) {
    return null;
  }

  return (
    <div className="rounded-md border border-border bg-popover px-3 py-2 text-caption text-popover-foreground shadow-md">
      {label ? (
        <div className="mb-1 font-medium text-foreground">{label}</div>
      ) : null}
      <div className="space-y-1">
        {payload.map((entry, idx) => {
          const val = Number(entry.value ?? 0);
          const name = String(entry.name ?? "");
          const formatted = valueFormatter
            ? valueFormatter(val, name)
            : val.toLocaleString();
          return (
            <div
              key={`${name}-${idx}`}
              className="flex items-center justify-between gap-4"
            >
              <span className="flex items-center gap-1.5 text-muted-foreground">
                {entry.color ? (
                  <span
                    className="size-2 rounded-full shrink-0"
                    style={{ backgroundColor: entry.color }}
                  />
                ) : null}
                <span>{name}</span>
              </span>
              <span className="font-semibold tabular-nums text-foreground">
                {formatted}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
