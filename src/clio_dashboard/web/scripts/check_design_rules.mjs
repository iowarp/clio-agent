import fs from "node:fs";
import path from "node:path";

const SRC_DIR = path.resolve(process.cwd(), "src");

const PALETTE_LITERAL =
  /\b(?:bg|text|border|ring|fill|stroke)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|white|black)(?:-\d{2,3})?(?:\/\d{1,3})?\b/g;

const HEX_LITERAL = /#[0-9a-fA-F]{3,8}\b/g;
const NATIVE_TITLE_ATTR = /\btitle\s*=/g;
const SVG_TITLE_TAG = /<title\b/gi;
const MIDDLE_DOT = /\u00b7/g;

const violations = [];

function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "locales") continue;
      walk(full);
      continue;
    }
    if (!/\.(?:ts|tsx|css)$/.test(entry.name)) continue;
    const rel = path.relative(SRC_DIR, full).replaceAll("\\", "/");
    const content = fs.readFileSync(full, "utf8");
    const lines = content.split(/\r?\n/);

    lines.forEach((line, idx) => {
      const lineNo = idx + 1;
      if (rel !== "theme/themes.css") {
        for (const match of line.matchAll(PALETTE_LITERAL)) {
          violations.push(`${rel}:${lineNo}: Tailwind palette literal "${match[0]}" (use theme tokens)`);
        }
        if (entry.name.endsWith(".tsx") || entry.name.endsWith(".ts")) {
          for (const match of line.matchAll(HEX_LITERAL)) {
            violations.push(`${rel}:${lineNo}: Hex color literal "${match[0]}" (use CSS var tokens)`);
          }
        }
      }
      if (entry.name.endsWith(".tsx")) {
        if (NATIVE_TITLE_ATTR.test(line)) {
          violations.push(`${rel}:${lineNo}: Native title= attribute forbidden (use HintTooltip)`);
        }
        if (SVG_TITLE_TAG.test(line)) {
          violations.push(`${rel}:${lineNo}: SVG <title> forbidden`);
        }
        if (MIDDLE_DOT.test(line)) {
          violations.push(`${rel}:${lineNo}: Middle dot (·) forbidden for joining labels`);
        }
      }
    });
  }
}

walk(SRC_DIR);

if (violations.length > 0) {
  console.error("CLIO Dashboard design-rule violations:\n" + violations.join("\n"));
  process.exit(1);
}
console.log("Design rules check passed.");
