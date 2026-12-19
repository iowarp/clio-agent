// Phase 2 check: the file tools' rows in a finished conversation.
// Opens the most recent conversation, scrolls to its start, expands each group of
// tool calls and the read and search rows inside, and captures the ranged read
// (numbered from the range's first line) and the search results.
export default async function (page, shot, { expect }) {
  await page.getByText("New conversation", { exact: true }).first().click();
  const rows = page.locator('[data-slot="activity-row"]');
  const groups = page.getByRole("button", { name: /^Read files/ });
  await expect(groups.first().or(rows.first())).toBeVisible({ timeout: 30000 });
  await page.mouse.move(1300, 850);
  await page.evaluate(() => {
    for (const el of document.querySelectorAll("*")) {
      if (el.scrollHeight > el.clientHeight + 10 && el.scrollTop > 0) el.scrollTop = 0;
    }
  });
  const count = await groups.count();
  for (let i = 0; i < count; i += 1) {
    const group = groups.nth(i);
    if ((await group.getAttribute("aria-expanded")) === "true") continue;
    const before = await rows.count();
    await group.click();
    await expect.poll(() => rows.count()).toBeGreaterThan(before);
  }
  await shot("groups");
  const bodies = page.locator('[data-slot="activity-body"]');
  for (let i = 0; i < Math.min(await rows.count(), 4); i += 1) {
    const disclosure = rows.nth(i).locator('[data-slot="activity-disclosure"]').first();
    await rows.nth(i).scrollIntoViewIfNeeded();
    if ((await disclosure.count()) && (await disclosure.isEnabled())) {
      if ((await disclosure.getAttribute("aria-expanded")) !== "true") {
        const before = await bodies.count();
        await disclosure.click();
        await expect(disclosure).toHaveAttribute("aria-expanded", "true");
        await expect.poll(() => bodies.count()).toBeGreaterThan(before);
      }
    }
    await shot(`row-${i}`);
  }
}
