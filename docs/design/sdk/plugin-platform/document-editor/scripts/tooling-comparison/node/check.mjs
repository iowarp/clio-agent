/** What the checker asks the project's core: does it open the file, and is the file valid. `node check.mjs FILE...` */
import { readFileSync } from 'node:fs';
import { loadDocx } from 'ooxml-core/docx';
import { loadXlsx } from 'ooxml-core/xlsx';
import { PptxHandler, validatePptx } from 'ooxml-core/pptx';
for (const level of ['log', 'info', 'debug', 'warn']) console[level] = console.error;
const answers = [];
for (const file of process.argv.slice(2)) {
	const answer = { opens: false, issues: [] };
	try {
		const bytes = new Uint8Array(readFileSync(file));
		if (file.endsWith('.docx')) answer.warnings = (await loadDocx(bytes)).model.warnings;
		else if (file.endsWith('.xlsx')) answer.warnings = (await loadXlsx(bytes)).warnings;
		else {
			answer.warnings = ((await new PptxHandler().load(bytes.slice().buffer)).warnings ?? []).map((w) => w.code ?? String(w));
			answer.issues = (await validatePptx(bytes.slice().buffer)).issues.filter((i) => i.severity === 'error').map((i) => `${i.code}: ${i.message} ${i.path ?? ''}`);
		}
		answer.opens = true;
	} catch (error) { answer.error = String(error?.message ?? error); }
	answers.push(answer);
}
process.stdout.write(JSON.stringify(answers));
