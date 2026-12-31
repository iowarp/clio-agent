// The take that made the task-board film, as it ran: node scripts/cloud/ui_check.mjs --steps THIS --width 1440 --height 900
// with BOARD_URL=<app>/workspaces/<id>/new and FRAMES=<folder>. Kept as a worked example of a storyboard.
import { startFilm } from './film.mjs';
export default async (page, shot) => {
  const log = [];
  const btn = (name) => page.getByRole('button', { name });
  await page.goto(process.env.BOARD_URL, { waitUntil: 'domcontentloaded' });
  await page.getByPlaceholder(/Ask CLIO|Reply/).first().waitFor({ timeout: 120000 }).catch(() => log.push('no composer'));
  await page.waitForTimeout(2500);
  for (const name of ['Dismiss notice', 'Toggle Sidebar']) { const b = btn(name).first(); if (await b.count()) await b.click().catch(() => {}); }
  const menu = async (item) => {
    const policy = btn(/^Permission policy/).first();
    if (!(await policy.count())) return false;
    await policy.click(); await page.waitForTimeout(700);
    const row = page.locator('[role="menuitemradio"], [role="menuitem"]').filter({ hasText: item }).first();
    if (!(await row.count())) { await page.keyboard.press('Escape'); return false; }
    await row.click(); await page.waitForTimeout(1000);
    return true;
  };
  if (await menu(/^Automatic/)) { const ok = btn(/^Run without asking$/).first(); if (await ok.count()) { await ok.click(); log.push('automatic on'); } }
  await page.waitForTimeout(800);
  log.push('ask me: ' + (await menu(/^Ask me/)));
  await page.keyboard.press('Escape').catch(() => {});
  await shot('policies');
  await page.waitForTimeout(1200);
  const film = await startFilm(page, process.env.FRAMES);
  const done = async () => { await film.stop(); console.log('LOG ' + JSON.stringify(log)); };
  const composer = () => page.locator('textarea, [contenteditable="true"]').first();
  const say = async (text) => { await film.point(composer()); await page.keyboard.type(text, { delay: 30 }); await page.waitForTimeout(700); await page.keyboard.press('Enter'); };
  const answerAsks = async () => { for (const name of [/^Allow these web search sources$/, /^Approve for this conversation$/, /^Approve once$/, /^Allow$/]) { const b = btn(name); if (await b.count() && await b.first().isVisible().catch(() => false)) { await b.first().click().catch(() => {}); return true; } } return false; };
  const untilQuiet = async (speed, max = 260) => film.waiting(speed, async () => { let quiet = 0; for (let i = 0; i < max; i++) { const did = await answerAsks(); const a = btn(/^Accept$/); if (await a.count()) return 'card'; const busy = await btn(/^Stop/).count(); quiet = did || busy ? 0 : quiet + 1; if (quiet >= 4 && i > 6) return 'quiet'; await page.waitForTimeout(1500); } return 'timeout'; });
  try {
    await say('I hand out scan files to several agents all the time. Give this workspace a task board for that: agents claim a file, post what they find and mark it done, and I watch it live in a tab. I want to keep it for every conversation in this workspace.');
    await page.waitForTimeout(2000);
    if (await btn('Show the workbench').count()) await film.point(btn('Show the workbench').first());
    await shot('before');
    const first = await untilQuiet(5);
    log.push('first wait: ' + first);
    if (first !== 'card') return await done();
    await page.waitForTimeout(2500); await shot('card');
    // What the card says: where it is used, its records, its tab.
    for (const text of [/Keeps? records of its own/, /a tab beside the conversation/]) { const line = page.getByText(text).first(); if (await line.count()) await film.point(line, { click: false, rest: 2000 }); }
    const scope = page.getByRole('combobox', { name: /Use it in/ }).first();
    if (await scope.count()) { await film.point(scope, { click: false, rest: 1500 }); log.push('scope shown: ' + (await scope.innerText().catch(() => '?')).trim()); await film.point(scope); await page.waitForTimeout(1500); await shot('scope'); const ws = page.getByRole('option', { name: /This workspace/ }).first(); if (await ws.count()) { await film.point(ws); log.push('workspace chosen'); } else await page.keyboard.press('Escape'); await page.waitForTimeout(900); }
    if (await film.point(btn(/See its code/).first())) {
      await page.waitForTimeout(2500);
      const dialog = page.getByRole('dialog').last();
      await shot('code');
      const box = await dialog.boundingBox().catch(() => null);
      if (box) { await film.glide({ x: box.x + box.width * 0.65, y: box.y + box.height * 0.55 }); for (let i = 0; i < 9; i++) { await page.mouse.wheel(0, 190); await page.waitForTimeout(520); } }
      const other = dialog.getByText(/\.js$/).first();
      if (await other.count()) { await film.point(other); await page.waitForTimeout(1800); await shot('code-js'); }
      const close = dialog.getByRole('button', { name: /Close/i }).first();
      if (await close.count()) await film.point(close); else await page.keyboard.press('Escape');
      await page.waitForTimeout(900);
    }
    await film.point(btn(/^Accept$/).first());
    log.push('accepted');
    let after = await untilQuiet(5);
    if (after === 'card') { await film.point(btn(/^Accept$/).first()); log.push('second card accepted'); after = await untilQuiet(5); }
    log.push('after accept: ' + after);
    await page.waitForTimeout(1500); await shot('after-first-turn');
    const boardTab = () => page.locator('[data-slot="canvas-header"]').getByRole('tab', { name: /board/i }).first();
    const open = btn(/^Open (?!in tab)/).first();
    if (await open.count()) { await film.point(open); log.push('tab opened from the notice'); }
    else if (await boardTab().count()) { await film.point(boardTab()); log.push('tab opened from its strip'); }
    else log.push('no way to the tab found');
    await page.waitForTimeout(2500); await shot('tab-empty');
    await say('Use it now. Three agents, one scan each: find the peaks and post them on the board.');
    // The board fills while the agents work: played at a low speed so it can be watched.
    const second = await film.waiting(3, async () => { let quiet = 0; for (let i = 0; i < 400; i++) { const did = await answerAsks(); const a = btn(/^Accept$/); if (await a.count()) { await a.first().click().catch(() => {}); log.push('card in turn 2 accepted'); } const busy = await btn(/^Stop/).count(); quiet = did || busy ? 0 : quiet + 1; if (i % 12 === 6 && await boardTab().count() && (await boardTab().getAttribute('aria-selected')) !== 'true') { await film.point(boardTab()); log.push('board brought back at ' + i); } if (i % 20 === 10) await shot('board-' + i); if (quiet >= 4 && i > 10) return 'quiet'; await page.waitForTimeout(1500); } return 'timeout'; });
    log.push('second turn: ' + second);
    await page.waitForTimeout(2000);
    const box = await page.locator('iframe').first().boundingBox().catch(() => null);
    if (box) { for (const [fx, fy] of [[0.2, 0.25], [0.5, 0.3], [0.8, 0.3], [0.5, 0.7]]) { await film.glide({ x: box.x + box.width * fx, y: box.y + box.height * fy }, 10); await page.waitForTimeout(900); } }
    await shot('end');
    log.push('url: ' + page.url());
    await page.waitForTimeout(2500);
  } catch (e) { log.push('error: ' + e.message.split('\n')[0]); }
  return await done();
};
