import { expect, test } from '@playwright/test';

/**
 * A published conversation is one self-contained file of 30 to 90 MB, whose bytes the build checks.
 * A reader opens one from the docs, and its saved results answer without any service.
 */
test('a published conversation opens from the docs and its chart still works', async ({ page, baseURL }) => {
	// 40 MB to read and draw.
	test.setTimeout(120_000);
	const outside: string[] = [];
	await page.goto('/docs/data-sources/ndp/');
	const link = page.locator('a[href*="/conversations/ndp/alta/"]').first();
	page.on('request', (request) => {
		if (/^https?:/.test(request.url()) && !request.url().startsWith(baseURL!)) outside.push(request.url());
	});
	await page.goto((await link.getAttribute('href'))!);
	await page.getByRole('tab', { name: 'Results', exact: true }).click({ timeout: 60_000 });
	const monthly = page
		.getByRole('region', { name: 'Interactive surface, Chart', exact: true })
		.filter({ hasText: 'Historical baseline' });
	const months = monthly.getByRole('button', { name: /^All complete months/ });
	await months.click();
	await expect(months).toHaveAttribute('aria-pressed', 'true');
	await expect(monthly.getByRole('img', { name: /^Monthly snowfall and historical spread: 7 rows/ })).toBeVisible();
	expect(outside).toEqual([]);
});
