import { useCallback } from "react";
import { useLingui } from "@lingui/react/macro";
import type { FailureHotspotRow } from "@/api/contracts";

const CAPABILITY_LABELS: Record<string, string> = {
  fs_read_file: "read file",
  fs_write_file: "write file",
  fs_edit_file: "edit file",
  fs_list_directory: "list directory",
  fs_search_files: "search files",
  fs_delete_file: "delete file",
  shell_exec: "run shell command",
  load_skill: "load skill",
};

export function humanizeIdentifier(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (CAPABILITY_LABELS[trimmed]) {
    return CAPABILITY_LABELS[trimmed];
  }
  return trimmed
    .replace(/^(fs_|shell_|mcp_)/, "")
    .replace(/[_-]+/g, " ")
    .trim();
}

export interface FailurePresentation {
  title: string;
  code: string;
}

export function useFailurePresentation() {
  const { t } = useLingui();

  return useCallback(
    (
      row: Pick<
        FailureHotspotRow,
        "error_code" | "operation_name" | "capability_name"
      > & { provider_id?: string; model_id?: string },
    ): FailurePresentation => {
      const code = row.error_code || "unknown_error";
      const lower = code.toLowerCase();
      const target = humanizeIdentifier(
        row.capability_name || row.model_id || row.provider_id || "",
      );

      let title: string;
      if (lower === "tool_error" || row.operation_name === "execute_tool") {
        title = target
          ? t`Tool call failed: ${target}`
          : t`Tool call failed`;
      } else if (lower.includes("rate_limit") || lower.includes("429")) {
        title = target
          ? t`Provider rate limit: ${target}`
          : t`Provider rate limit reached`;
      } else if (lower.includes("timeout")) {
        title = target
          ? t`Operation timed out: ${target}`
          : t`Operation timed out`;
      } else if (
        lower.includes("auth") ||
        lower.includes("401") ||
        lower.includes("403")
      ) {
        title = t`Provider authentication failed`;
      } else if (lower.includes("sandbox") || lower.includes("policy")) {
        title = target
          ? t`Sandbox policy blocked: ${target}`
          : t`Sandbox policy blocked action`;
      } else if (lower.includes("model") || lower.includes("llm")) {
        title = target
          ? t`Model request failed: ${target}`
          : t`Model request failed`;
      } else {
        const readable = humanizeIdentifier(code);
        const sentence = readable
          ? readable.charAt(0).toUpperCase() + readable.slice(1)
          : t`Operational error`;
        title = target ? `${sentence}: ${target}` : sentence;
      }

      const secondaryCode = row.operation_name
        ? `${code} / ${row.operation_name}`
        : code;

      return { title, code: secondaryCode };
    },
    [t],
  );
}
