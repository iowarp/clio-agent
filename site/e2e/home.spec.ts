import { expect, test } from '@playwright/test';

/** What a visitor does on the home page: take CLIO, see what it does, choose how the site looks. */

test('the download panel gives the installers of the latest release', async ({ page }) => {
	const base = 'https://github.com/iowarp/clio-agent/releases/download/v0.9.4.24/';
	const exe = `${base}CLIO.Desktop_0.9.4.24_x64-bundled.exe`;
	const msi = `${base}CLIO.Desktop_0.9.4.24_x64_en-US-bundled.msi`;
	await page.route('https://api.github.com/repos/iowarp/clio-agent/releases/latest', (route) =>
		route.fulfill({
			json: {
				tag_name: 'v0.9.4.24',
				assets: [exe, msi].map((url) => ({ name: url.slice(base.length), browser_download_url: url })),
			},
		}),
	);
	await page.goto('/#download');
	const downloads = page.getByRole('region', { name: 'Download CLIO', exact: true });
	await expect(downloads.getByRole('link', { name: 'Download installer', exact: true })).toHaveAttribute('href', exe);
	await expect(downloads.getByRole('link', { name: 'Or download the .msi package', exact: true })).toHaveAttribute('href', msi);
	await expect(downloads.getByRole('link', { name: 'Release notes for 0.9.4.24', exact: true })).toHaveAttribute(
		'href',
		'https://github.com/iowarp/clio-agent/releases/tag/v0.9.4.24',
	);
	await expect(downloads.getByLabel(/^Install command for /)).toContainText(/https:\/\/clio\.iowarp\.ai\/desktop\.(sh|ps1)/);
});

for (const width of [1440, 390]) {
	test(`the capabilities change and the plugins clip plays at ${width}px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		await page.goto('/');
		const tabs = page.getByRole('tablist', { name: 'What CLIO can do' });
		await tabs.scrollIntoViewIfNeeded();
		await expect(tabs.locator('xpath=ancestor::astro-island')).not.toHaveAttribute('ssr', '');
		await tabs.getByRole('tab', { name: 'Your tools', exact: true }).click();
		await expect(page.locator('#ct-panel').getByRole('heading', { name: /^Your tools/ })).toBeVisible();
		await page.keyboard.press('ArrowRight');
		await expect(tabs.getByRole('tab', { name: 'Live experiments', exact: true })).toBeFocused();

		const plugins = page.getByRole('region', { name: 'Bring what your lab knows' });
		await plugins.locator('video').scrollIntoViewIfNeeded();
		await expect
			.poll(() => plugins.locator('video').evaluate((video: HTMLVideoElement) => video.currentTime))
			.toBeGreaterThan(0.5);
		expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
		await plugins.getByRole('link', { name: 'Watch the whole film' }).click();
		await expect(page.getByRole('heading', { name: 'Watch it happen' })).toBeInViewport();
	});
}

test('the site is dark until the visitor picks a theme, and keeps the choice', async ({ page }) => {
	await page.emulateMedia({ colorScheme: 'light' });
	for (const path of ['/docs/', '/']) {
		await page.goto(path);
		await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
	}
	await page.getByRole('button', { name: 'Light', exact: true }).first().click();
	await page.goto('/docs/');
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
});
