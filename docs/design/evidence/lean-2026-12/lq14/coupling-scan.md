# LQ14: Core and UI coupling scan

Date: 2026-12-18 (static verification on `claude/pensive-carson-bs4jtd-lean`)

## Requirement

> **LQ14. Core coupling.** No Lean, Lake or Mathlib name appears outside `catalogs/connectors/lean*` and `plugins/lean/` (plus website/guide documentation).

## Scan results

1. **`external/gact-tui/web` (`*.ts`, `*.tsx`)** — `\b(lean|lake|mathlib)\b` (case-insensitive):
   - `0` matches.
2. **`external/gact-tui/packages` (`*.ts`, `*.tsx`)** — `\b(lean|lake|mathlib)\b` (case-insensitive):
   - `0` matches.
3. **`clio-agent/src` (`*.py`)** — `\b(lean_lsp|leanprover|mathlib|lakefile)\b` (case-insensitive):
   - `0` matches in Python source. (English word `"lean"` appears only in pre-existing ARC memory/context comments such as `"lean projection"` in `src/clio_agent/arc/`.)
4. **Files added or changed for Lean across `clio-agent` and `external/clio-agent-marketplace`**:
   - `catalogs/connectors/lean.yaml`, `catalogs/connectors/lean.svg`, `catalogs/connectors/lean-dark.svg`
   - `external/clio-agent-marketplace/plugins/lean/**`
   - Documentation: `site/src/content/docs/docs/lean.mdx`, `site/src/content/docs/docs/connectors.mdx`, `site/src/sidebar.mjs`, and their generated `export-docs-markdown.mjs` outputs under `src/clio_agent/plugins/builtin/guide/skills/clio/`.
   - Campaign ledger & evidence: `docs/design/sdk/lean-ledger.md`, `docs/design/evidence/lean-2026-12/**`.
