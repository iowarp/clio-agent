import { type ReactNode, useEffect } from "react";
import { useLingui } from "@lingui/react/macro";
import { X } from "lucide-react";

interface DetailSheetProps {
  open: boolean;
  onClose: () => void;
  heading: string;
  subtitle?: string;
  children: ReactNode;
}

export function DetailSheet({
  open,
  onClose,
  heading,
  subtitle,
  children,
}: DetailSheetProps) {
  const { t } = useLingui();

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label={heading}
    >
      <button
        type="button"
        aria-label={t`Close detail sheet`}
        onClick={onClose}
        className="fixed inset-0 bg-foreground/25 backdrop-blur-[1px]"
      />
      <div className="relative z-10 flex h-full w-full max-w-md flex-col border-l border-border bg-card text-card-foreground shadow-xl">
        <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div className="min-w-0">
            <h2 className="text-title font-semibold text-foreground break-words">
              {heading}
            </h2>
            {subtitle ? (
              <p className="mt-0.5 text-caption text-muted-foreground">
                {subtitle}
              </p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t`Close`}
            className="cursor-pointer rounded-md p-1.5 text-muted-foreground hover:bg-hover hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
      </div>
    </div>
  );
}
