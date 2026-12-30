/**
 * What stands in for a font that is not on this computer. A serif is replaced by a serif, a
 * fixed-width font by a fixed-width one and an East Asian font by one of its language, the closest
 * widths first. Every name is a family that may or may not be offered: the first that is, is used.
 */
import { getSubstituteFonts, METRIC_FONT_SUBSTITUTES } from 'ooxml-core/text';

const SANS = ['Arial', 'Liberation Sans', 'Arimo', 'Helvetica', 'DejaVu Sans'];
const SERIF = ['Times New Roman', 'Liberation Serif', 'Tinos', 'DejaVu Serif', 'FreeSerif'];
const MONO = ['Courier New', 'Liberation Mono', 'Cousine', 'DejaVu Sans Mono', 'FreeMono'];

/** East Asian faces by language, each list the preferred first. */
const EAST_ASIAN = {
	japanese: {
		// Fixed-width faces come first for a fixed-width font: their Latin letters are half a square.
		fixedSans: ['MS Gothic', 'IPAGothic', 'Noto Sans Mono CJK JP', 'BIZ UDGothic'],
		fixedSerif: ['MS Mincho', 'IPAMincho', 'BIZ UDMincho'],
		sans: [
			'Noto Sans CJK JP',
			'Noto Sans JP',
			'IPAexGothic',
			'IPAPGothic',
			'BIZ UDPGothic',
			'Yu Gothic',
			'Hiragino Sans',
			'MS PGothic',
			'Meiryo',
			'IPAGothic',
			'TakaoPGothic',
			'VL PGothic',
		],
		serif: [
			'Noto Serif CJK JP',
			'Noto Serif JP',
			'IPAexMincho',
			'IPAPMincho',
			'BIZ UDPMincho',
			'Yu Mincho',
			'Hiragino Mincho ProN',
			'MS PMincho',
			'IPAMincho',
			'TakaoPMincho',
		],
	},
	simplified: {
		sans: [
			'Noto Sans CJK SC',
			'Noto Sans SC',
			'Microsoft YaHei',
			'PingFang SC',
			'SimHei',
			'WenQuanYi Micro Hei',
			'WenQuanYi Zen Hei',
		],
		serif: ['Noto Serif CJK SC', 'Noto Serif SC', 'SimSun', 'Songti SC', 'STSong', 'AR PL UMing CN'],
	},
	traditional: {
		sans: ['Noto Sans CJK TC', 'Noto Sans TC', 'Microsoft JhengHei', 'PingFang TC', 'WenQuanYi Zen Hei'],
		serif: ['Noto Serif CJK TC', 'Noto Serif TC', 'PMingLiU', 'Songti TC', 'AR PL UMing TW'],
	},
	korean: {
		sans: ['Noto Sans CJK KR', 'Noto Sans KR', 'Malgun Gothic', 'Apple SD Gothic Neo', 'NanumGothic', 'UnDotum'],
		serif: ['Noto Serif CJK KR', 'Noto Serif KR', 'Batang', 'AppleMyungjo', 'NanumMyeongjo', 'UnBatang'],
	},
};

/** What an East Asian font's name says of it: `[pattern, language, class]`. The first that matches. */
const EAST_ASIAN_NAMES = [
	[/^ms gothic$|^ms ゴシック$|^hgゴシック[em]$|^hg(?:創英角)?ゴシックub$/u, 'japanese', 'fixedSans'],
	[/^ms mincho$|^ms 明朝$|^hg明朝[be]$/u, 'japanese', 'fixedSerif'],
	[/mincho|明朝|教科書|行書|楷書体/u, 'japanese', 'serif'],
	[
		/ms p?gothic|ms ui gothic|ゴシック|meiryo|メイリオ|yu gothic|hiragino|ヒラギノ|^hg|ipa|biz ud|takao|noto sans (?:cjk )?jp/u,
		'japanese',
		'sans',
	],
	[/noto serif (?:cjk )?jp/u, 'japanese', 'serif'],
	[/mingliu|細明|新細明|標楷|dfkai|songti tc|noto serif (?:cjk )?tc/u, 'traditional', 'serif'],
	[/jhenghei|正黑|pingfang tc|noto sans (?:cjk )?tc/u, 'traditional', 'sans'],
	[/simsun|nsimsun|fangsong|kaiti|宋|仿|楷|stsong|songti|noto serif (?:cjk )?sc/u, 'simplified', 'serif'],
	[/simhei|yahei|dengxian|雅黑|黑体|等线|pingfang|思源黑|source han sans|noto sans (?:cjk )?sc/u, 'simplified', 'sans'],
	[/batang|gungsuh|myungjo|myeongjo|바탕|궁서|명조|noto serif (?:cjk )?kr/u, 'korean', 'serif'],
	[/gulim|dotum|malgun|굴림|돋움|맑은|고딕|noto sans (?:cjk )?kr/u, 'korean', 'sans'],
];

/** Latin fonts whose usual replacement is of another class or much wider, by their exact name. */
const LATIN = {
	century: ['C059', 'Century Schoolbook L', 'TeX Gyre Schola', ...SERIF],
	'century schoolbook': ['C059', 'Century Schoolbook L', 'TeX Gyre Schola', ...SERIF],
	'book antiqua': ['P052', 'URW Palladio L', 'TeX Gyre Pagella', ...SERIF],
	palatino: ['P052', 'URW Palladio L', 'TeX Gyre Pagella', ...SERIF],
	'palatino linotype': ['P052', 'URW Palladio L', 'TeX Gyre Pagella', ...SERIF],
	'bookman old style': ['Bookman URW', 'URW Bookman', 'URW Bookman L', 'TeX Gyre Bonum', ...SERIF],
	garamond: ['EB Garamond', ...SERIF],
	'cambria math': ['Cambria', 'Caladea', 'STIX Two Math', ...SERIF],
	'century gothic': ['URW Gothic', 'URW Gothic L', 'TeX Gyre Adventor', ...SANS],
	avantgarde: ['URW Gothic', 'URW Gothic L', 'TeX Gyre Adventor', ...SANS],
	'p-avgard': ['URW Gothic', 'URW Gothic L', 'TeX Gyre Adventor', ...SANS],
};
const SERIF_NAME =
	/(?:^|\W)(?:serif|roman|times|garamond|bodoni|baskerville|caslon|didot|sabon|minion|bembo|goudy|bookman|schoolbook|palatino|antiqua|slab|rockwell|charter|utopia|merriweather|playfair|lora|libertine|cochin|perpetua|constantia|georgia)(?:\W|$)/u;
const MONO_NAME = /(?:^|\W)(?:mono|courier|console|consolas|code|typewriter|terminal|fixed)(?:\W|$)/u;

/** Fonts for the scripts that a document's own font may lack: letters, then the families. */
const SCRIPTS = [
	[/\p{Script=Arabic}/u, ['Noto Naskh Arabic', 'Noto Sans Arabic', 'Arial', 'Amiri', 'DejaVu Sans', 'FreeSerif']],
	[/\p{Script=Hebrew}/u, ['Noto Sans Hebrew', 'Arial', 'Liberation Sans', 'DejaVu Sans', 'FreeSans']],
	...[
		['Devanagari', 'Mangal'],
		['Bengali', 'Vrinda'],
		['Gurmukhi', 'Raavi'],
		['Gujarati', 'Shruti'],
		['Oriya', 'Kalinga'],
		['Tamil', 'Latha'],
		['Telugu', 'Gautami'],
		['Kannada', 'Tunga'],
		['Malayalam', 'Kartika'],
		['Sinhala', 'Iskoola Pota'],
	].map(([script, windows]) => [
		new RegExp(`\\p{Script=${script}}`, 'u'),
		[`Noto Sans ${script}`, 'Nirmala UI', windows, `Lohit ${script}`, 'FreeSans', 'FreeSerif'],
	]),
	[/\p{Script=Thai}/u, ['Noto Sans Thai', 'Leelawadee UI', 'Tahoma', 'Loma', 'FreeSerif']],
	[/\p{Script=Lao}/u, ['Noto Sans Lao', 'Leelawadee UI', 'DokChampa', 'DejaVu Sans']],
	[/\p{Script=Khmer}/u, ['Noto Sans Khmer', 'Leelawadee UI', 'Khmer UI', 'Khmer OS']],
	[/\p{Script=Myanmar}/u, ['Noto Sans Myanmar', 'Myanmar Text', 'Padauk']],
	[/\p{Script=Tibetan}/u, ['Noto Serif Tibetan', 'Microsoft Himalaya', 'Jomolhari']],
	[/\p{Script=Ethiopic}/u, ['Noto Sans Ethiopic', 'Ebrima', 'Nyala', 'FreeSerif']],
	[/\p{Script=Armenian}|\p{Script=Georgian}/u, ['Noto Sans Armenian', 'Noto Sans Georgian', 'Sylfaen', 'DejaVu Sans']],
	[/\p{Extended_Pictographic}/u, ['Segoe UI Emoji', 'Noto Color Emoji', 'Apple Color Emoji', 'Segoe UI Symbol', 'DejaVu Sans']],
	// The slanted and bold letters of equations.
	[/[\u{1d400}-\u{1d7ff}\u2100-\u214f]/u, ['Cambria Math', 'STIX Two Math', 'Latin Modern Math', 'FreeSerif', 'DejaVu Serif']],
	[/[\p{Sm}\p{So}]/u, ['Segoe UI Symbol', 'Cambria Math', 'STIX Two Math', 'DejaVu Sans', 'FreeSerif', 'OpenSymbol']],
];

/** The name fonts are compared by: `ＭＳ　Ｐゴシック` is `ms pゴシック`. */
export const fontKey = (family) =>
	family.normalize('NFKC').trim().replace(/^['"]|['"]$/gu, '').replace(/\s+/gu, ' ').toLowerCase();

/** The language and class of an East Asian family, from its name. */
export function eastAsian(family) {
	const name = fontKey(family);
	const found = EAST_ASIAN_NAMES.find(([pattern]) => pattern.test(name));
	return found && { language: found[1], kind: found[2] };
}

const eastAsianFaces = ({ language, kind }) => {
	const { sans, serif, fixedSans = [], fixedSerif = [] } = EAST_ASIAN[language];
	const isSerif = kind.toLowerCase().endsWith('serif');
	const [own, other] = isSerif ? [serif, sans] : [sans, serif];
	if (!kind.startsWith('fixed')) return [...own, ...other];
	// The widths decide the lines, so a fixed-width face of the other class comes before a
	// proportional one. Noto's East Asian faces have square letters too.
	const [fixed, otherFixed] = isSerif ? [fixedSerif, fixedSans] : [fixedSans, fixedSerif];
	const square = own.filter((name) => name.startsWith('Noto '));
	return [...fixed, ...square, ...otherFixed, ...own, ...other];
};

/**
 * The families that can stand in for `family`, the best first; none for a name that says nothing.
 *
 * @param {string} family
 */
export function standIns(family) {
	const name = fontKey(family);
	const metric = METRIC_FONT_SUBSTITUTES[name]?.fallbacks ?? [];
	const asian = eastAsian(family);
	if (asian) return [...metric, ...eastAsianFaces(asian)];
	if (Object.hasOwn(LATIN, name)) return LATIN[name];
	const known = getSubstituteFonts(family);
	const generic = MONO_NAME.test(name) || known.includes('monospace') ? MONO : SERIF_NAME.test(name) || known.includes('serif') ? SERIF : undefined;
	const listed = known.length > 1 || metric.length ? [...metric, ...known] : [];
	return generic ? [...listed, ...generic] : listed.length ? [...listed, ...SANS] : [];
}

/** What draws text in a font whose name says nothing, where the format has no rule of its own. */
export const PLAIN = SANS;

/**
 * The families to look in for a character none of a document's fonts has, the best first.
 *
 * @param {string} character
 * @param {{language: string, kind: string}[]} asian What the document's East Asian fonts are.
 * @param {boolean} kana Whether the document has Japanese syllables.
 */
export function forCharacter(character, asian, kana) {
	if (/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\p{Script=Bopomofo}\u3000-\u303f\uff00-\uffef]/u.test(character)) {
		const language = /\p{Script=Hangul}/u.test(character) ? 'korean' : kana ? 'japanese' : undefined;
		const own = asian.filter((face) => !language || face.language === language);
		return [
			...own.flatMap(eastAsianFaces),
			...(language ? eastAsianFaces({ language, kind: 'sans' }) : []),
			...eastAsianFaces({ language: 'simplified', kind: 'sans' }),
			...eastAsianFaces({ language: 'japanese', kind: 'sans' }),
		];
	}
	return SCRIPTS.find(([letters]) => letters.test(character))?.[1] ?? ['DejaVu Sans', 'FreeSans', 'FreeSerif'];
}
