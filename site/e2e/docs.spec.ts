import { expect, test } from '@playwright/test';

/** What a reader does in the docs: find a page, watch a film, look closer, try a widget. */

test('search from the home page finds a docs page and opens it', async ({ page }) => {
	await page.goto('/');
	await page.getByRole('link', { name: 'Search the docs' }).click();
	const dialog = page.getByRole('dialog', { name: 'Search' });
	await dialog.getByRole('textbox').fill('kicad');
	await dialog.locator('a[href="/docs/kicad/"]').click();
	await expect(page.getByRole('heading', { level: 1, name: /KiCad/ })).toBeVisible();
});

test('a phone reader opens the index and goes to a page', async ({ page }) => {
	await page.setViewportSize({ width: 390, height: 844 });
	await page.goto('/docs/');
	await page.getByRole('button', { name: 'Docs index', exact: true }).click();
	const index = page.locator('#starlight__sidebar');
	const last = index.getByRole('link', { name: 'Troubleshooting', exact: true });
	await last.scrollIntoViewIfNeeded();
	await last.click();
	await expect(page.getByRole('heading', { level: 1, name: 'Troubleshooting' })).toBeVisible();
	await expect(index).toBeHidden();
	expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
});

test('a film on a page plays with its captions', async ({ page }) => {
	await page.goto('/docs/plugins/ask-clio/');
	const film = page.getByLabel('A viewer for a file format of your own');
	await film.scrollIntoViewIfNeeded();
	await film.evaluate(async (video: HTMLVideoElement) => {
		video.muted = true;
		video.textTracks[0]!.mode = 'showing';
		await video.play();
	});
	await expect.poll(() => film.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0.5);
	await expect
		.poll(() =>
			film.evaluate((video: HTMLVideoElement) => (video.textTracks[0]!.activeCues?.[0] as VTTCue | undefined)?.text ?? ''),
		)
		.toContain('.scan files');
});

test('a picture opens large, and closing it returns to the page', async ({ page }) => {
	await page.goto('/docs/comments/');
	const figure = page.locator('figure').first();
	const enlarge = figure.getByRole('button', { name: 'Click to enlarge.', exact: true });
	await enlarge.scrollIntoViewIfNeeded();
	await expect(enlarge).toBeEnabled();
	await enlarge.click();
	const large = page.getByRole('dialog').getByRole('img');
	await expect.poll(() => large.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(600);
	await page.keyboard.press('Escape');
	await expect(page.getByRole('dialog')).toBeHidden();
	await expect(enlarge).toBeFocused();
});

test('a live widget example answers to its controls', async ({ page }) => {
	await page.goto('/docs/widgets/carousel/');
	const example = page.getByRole('region', { name: 'Find and keep useful messages' });
	await expect(example.getByRole('img', { name: 'Message rail preview' })).toBeVisible();
	await example.getByRole('button', { name: 'Next slide' }).click();
	await expect(example.getByRole('img', { name: 'Marked messages list' })).toBeVisible();
	await example.getByRole('button', { name: 'Next slide' }).click();
	await expect
		.poll(() => example.locator('video').evaluate((video: HTMLVideoElement) => video.readyState))
		.toBeGreaterThanOrEqual(1);
});

test('an old bookmark leads to the page that replaced it', async ({ page }) => {
	for (const [old, title] of [
		['/tutorials/', 'Worked examples'],
		['/docs/examples/reports-and-slides/', 'Working with files'],
		['/docs/sdk/build-a-plugin/', 'Write a plugin file'],
	] as const) {
		await page.goto(old);
		await expect(page.getByRole('heading', { level: 1, name: title, exact: true })).toBeVisible();
	}
});

test('every picture and film the media index offers an agent is published', async ({ request }) => {
	const { guides } = (await (await request.get('/media/guides.json')).json()) as {
		guides: { media: { src: string }[] }[];
	};
	const sources = [...new Set(guides.flatMap((guide) => guide.media.map((media) => media.src)))];
	expect(sources.length).toBeGreaterThan(20);
	for (const source of sources) expect((await request.head(source)).status(), source).toBe(200);
});
