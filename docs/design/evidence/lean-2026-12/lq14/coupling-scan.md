# LQ14: Core and UI coupling scan

Date: 2026-12-19 (post-integration static verification on `claude/pensive-carson-bs4jtd-lean`: `clio-agent` `ec41de1bc`, `clio-agent-marketplace` `2e7e433`, `gact-tui` `08d46a5da`)

## Requirement

> **LQ14. Core coupling.** Search `clio-agent` and `gact-tui` for `"lean"`, `"lake"` and `"mathlib"` — none in Python or TypeScript outside `catalogs/connectors/`.

## Scan results

1. **`external/gact-tui/web/src` and `external/gact-tui/packages` (`*.ts`, `*.tsx`)** — `\b(lean|lean4|elan|lake|mathlib|mathlib4)\b` (case-insensitive):
   - `0` matches.
2. **`clio-agent/src` (`*.py`)** — `\b(lean|lean4|elan|lake|mathlib|mathlib4)\b` (case-insensitive):
   - `0` matches for `lean4`, `elan`, `lake`, `mathlib`, or `mathlib4`.
   - `16` matches for the ordinary English adjective `"lean"` (compact/lightweight) in pre-existing `arc/` and `gact/` comments/docstrings (`arc/segments.py:76`, `arc/memory.py:742,768`, `arc/live.py:15,24,158,170`, `gact/hooks/adapters.py:77`, `gact/messaging.py:183`, `gact/part_atoms.py:87,113,255,708,730`, `gact/plan_mode.py:22`, `gact/runtime/globals.py:580`); `0` references to the Lean proof assistant.
3. **Files added or changed for Lean across `clio-agent` and `external/clio-agent-marketplace`**:
   - `catalogs/connectors/lean.yaml`, `catalogs/connectors/lean.svg`, `catalogs/connectors/lean-dark.svg`
   - `external/clio-agent-marketplace/plugins/lean/**`
   - Documentation: `site/src/content/docs/docs/lean.mdx`, `site/src/content/docs/docs/connectors.mdx`, `site/src/sidebar.mjs`, and their generated `export-docs-markdown.mjs` outputs under `src/clio_agent/plugins/builtin/guide/skills/clio/`.
   - Campaign ledger & evidence: `docs/design/sdk/lean-ledger.md`, `docs/design/evidence/lean-2026-12/**`.
