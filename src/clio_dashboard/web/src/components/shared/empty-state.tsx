import { AlertCircle, BarChart3 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

interface EmptyStateProps {
  heading: string;
  description: string;
  actionLabel?: string;
  onAction?: () => void;
  variant?: "empty" | "error";
  className?: string;
}

export function EmptyState({
  heading,
  description,
  actionLabel,
  onAction,
  variant = "empty",
  className,
}: EmptyStateProps) {
  const Icon = variant === "error" ? AlertCircle : BarChart3;
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-2 py-10 px-6 text-center",
        className,
      )}
    >
      <Icon
        className={cn(
          "size-6",
          variant === "error" ? "text-destructive-text" : "text-muted-foreground",
        )}
        aria-hidden="true"
      />
      <p className="text-h3 font-heading text-foreground">{heading}</p>
      <p className="max-w-md text-meta text-muted-foreground">{description}</p>
      {actionLabel && onAction ? (
        <Button
          variant="outline"
          size="sm"
          onClick={onAction}
          className="mt-2 cursor-pointer"
        >
          {actionLabel}
        </Button>
      ) : null}
    </div>
  );
}
