import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "vitest";

const SITE = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const REPO = resolve(SITE, "..");

const REMOVED_PREVIEW_COMPONENTS = [
  "site/src/components/docs/PreviewGuide.astro",
  "site/src/components/TasksPreview.astro",
  "site/src/components/WorkflowGuides.astro",
];

const FORBIDDEN_PATTERNS: Array<{ label: string; pattern: RegExp }> = [
  { label: "<PreviewGuide>", pattern: /<PreviewGuide\b/ },
  { label: "<TasksPreview>", pattern: /<TasksPreview\b/ },
  {
    label: "development/next-release aside title",
    pattern:
      /title=["'](?:Development build|Development preview|Task development preview|Next-release interface)["']/i,
  },
  {
    label: "in development build prose",
    pattern: /\bin (?:the |CLIO's )?development builds?\b/i,
  },
  { label: "development-build phrase", pattern: /\bdevelopment-build\b/i },
  { label: "development preview phrase", pattern: /\bdevelopment preview\b/i },
  { label: "Extensions preview label", pattern: /\bExtensions preview\b/ },
];

function collectFiles(dir: string, extension: RegExp): string[] {
  const out: string[] = [];
  if (!existsSync(dir)) return out;
  const walk = (current: string) => {
    for (const name of readdirSync(current).sort()) {
      const full = join(current, name);
      if (statSync(full).isDirectory()) walk(full);
      else if (extension.test(name)) out.push(full);
    }
  };
  walk(dir);
  return out;
}

function scanDirectory(dir: string, extension: RegExp): string[] {
  const hits: string[] = [];
  for (const file of collectFiles(dir, extension)) {
    const rel = relative(REPO, file).replace(/\\/g, "/");
    const lines = readFileSync(file, "utf8").replace(/\r\n/g, "\n").split("\n");
    lines.forEach((line, index) => {
      for (const { label, pattern } of FORBIDDEN_PATTERNS) {
        if (pattern.test(line)) {
          hits.push(`${rel}:${index + 1} [${label}]: ${line.trim()}`);
        }
      }
    });
  }
  return hits;
}

test("removed preview-banner components do not exist", () => {
  const present = REMOVED_PREVIEW_COMPONENTS.filter((rel) =>
    existsSync(join(REPO, rel)),
  );
  expect(present).toEqual([]);
});

test("site docs contain no development-build or preview disclaimers", () => {
  const hits = scanDirectory(join(SITE, "src/content/docs"), /\.mdx?$/);
  expect(hits).toEqual([]);
});

test("guide skill markdown contains no development-build or preview disclaimers", () => {
  const hits = scanDirectory(
    join(REPO, "src/clio_agent/plugins/builtin/guide/skills/clio"),
    /\.md$/,
  );
  expect(hits).toEqual([]);
});
