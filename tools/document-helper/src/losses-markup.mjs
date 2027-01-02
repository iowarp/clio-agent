/** What an OpenDocument or `.rtf` file has, counted as `losses.mjs` compares it with the modern file. */
import { strFromU8, unzipSync } from 'fflate';

const count = (text, pattern) => text.match(pattern)?.length ?? 0;

/** Whether an OpenDocument file has a Basic module: an office writes the empty library always. */
const macros = (files) =>
	Object.keys(files).some((name) => /^Basic\/.+\/(?!script-l[bc]\.xml$|dialog-l[bc]\.xml$)[^/]+\.xml$/u.test(name)) ? 1 : 0;

function opened(bytes) {
	const files = unzipSync(bytes, {
		filter: ({ name }) => name === 'content.xml' || name === 'styles.xml' || name.startsWith('Basic/'),
	});
	return { files, content: strFromU8(files['content.xml']), styles: files['styles.xml'] ? strFromU8(files['styles.xml']) : '' };
}

const CONTROLS = /<form:(?!form\b|properties\b|property\b|list-property\b|list-value\b|option\b|item\b|column\b)[a-z-]+\b/gu;

export function odfDocument(bytes) {
	const { files, content } = opened(bytes);
	return {
		// Not lost by the conversion alone: its reader accepts them.
		tracked_changes: count(content, /<text:changed-region\b/gu),
		form_fields: count(content, /<field:fieldmark(?:-start)?\s[^>]*FORM/gu) + count(content, /<text:text-input\b/gu) + count(content, CONTROLS),
		contents_lists: count(content, /<text:(?:table-of-content|(?:illustration|table|object|user|alphabetical)-index|bibliography)\s/gu),
		macros: macros(files),
	};
}

/** The elements `name` of `text` with what is in them, none of which is inside another. */
const blocks = (text, name) =>
	[...text.matchAll(new RegExp(`<${name}(?=[\\s/>])([^>]*?)(?:/>|>(.*?)</${name}>)`, 'gsu'))].map(([, tag, inner = '']) => ({ tag, inner }));

const attribute = (tag, name) => new RegExp(`\\s${name}="([^"]*)"`, 'u').exec(tag)?.[1];

export function odfWorkbook(bytes) {
	const { files, content, styles } = opened(bytes);
	const rules = [...content.matchAll(/<table:content-validation\s[^>]*>/gu)].map(([tag]) => tag);
	const lists = new Set(rules.filter((tag) => tag.includes('is-in-list') || tag.includes('is-in-range')).map((tag) => attribute(tag, 'table:name')));
	const body = content.slice(content.indexOf('<office:body'));
	// A cell's automatic style names the style a person chose as its parent.
	const named = new Map(
		[...styles.matchAll(/<style:style\s[^>]*style:family="table-cell"[^>]*>/gu)].map(([tag]) => [attribute(tag, 'style:name'), tag]),
	);
	const chosen = new Set(
		[...content.matchAll(/<style:style\s[^>]*style:family="table-cell"[^>]*>/gu)]
			.map(([tag]) => attribute(tag, 'style:parent-style-name'))
			.concat([...body.matchAll(/table:style-name="([^"]*)"/gu)].map(([, name]) => name))
			.filter((name) => name !== 'Default' && named.has(name)),
	);
	return {
		sheets: blocks(body, 'table:table').map(({ tag, inner }) => {
			const applied = new Set([...inner.matchAll(/table:content-validation-name="([^"]*)"/gu)].map(([, name]) => name));
			const list = [...applied].filter((name) => lists.has(name)).length;
			return {
				place: unescapedName(attribute(` ${tag}`, 'table:name') ?? ''),
				conditional_formats: count(inner, /<calcext:conditional-format\s/gu),
				drop_down_lists: list,
				input_rules: applied.size - list,
				controls: count(inner, CONTROLS),
			};
		}),
		tracked_changes: count(content, /<table:(?:cell-content-change|insertion|deletion|movement)\s/gu),
		named_styles: chosen.size,
		macros: macros(files),
	};
}

const unescapedName = (name) =>
	name.replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&quot;', '"').replaceAll('&apos;', "'").replaceAll('&amp;', '&');

export function odfDeck(bytes) {
	const { files, content } = opened(bytes);
	const pages = new Map(
		blocks(content, 'style:style')
			.filter(({ tag }) => tag.includes('style:family="drawing-page"'))
			.map(({ tag, inner }) => [attribute(` ${tag}`, 'style:name'), inner]),
	);
	return {
		slides: blocks(content, 'draw:page').map(({ tag, inner }, index) => {
			const [notes] = blocks(inner, 'presentation:notes');
			const shown = notes ? inner.replace(notes.inner, '') : inner;
			const said = notes ? notes.inner.replace(/<text:(?:page-number|date|time)\b.*?<\/text:[^>]*>/gsu, '').replace(/<svg:.*?<\/svg:[^>]*>/gsu, '').replace(/<[^>]*>/gu, '').trim() : '';
			const look = pages.get(attribute(` ${tag}`, 'draw:style-name')) ?? '';
			return {
				place: index + 1,
				speaker_notes: said ? 1 : 0,
				transitions: /<anim:transitionFilter\b|<anim:transition\b/u.test(shown) || /\s(?:smil:type|presentation:transition-style)="(?!none)/u.test(look) ? 1 : 0,
				animations: /presentation:node-type="(?:on-click|with-previous|after-previous)"/u.test(shown) ? 1 : 0,
				links: count(shown, /<text:a\s/gu),
				title_boxes: [...shown.matchAll(/<draw:frame\s[^>]*presentation:class="(?:title|subtitle|outline)"[^>]*>/gu)].filter(([frame]) => !frame.includes('presentation:placeholder="true"')).length,
			};
		}),
		macros: macros(files),
	};
}

export function richText(bytes) {
	const text = strFromU8(bytes, true);
	return { form_fields: count(text, /\bFORM(?:TEXT|CHECKBOX|DROPDOWN)\b/gu) };
}
