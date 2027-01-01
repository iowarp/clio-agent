import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { chromium } from '@playwright/test';
import { startFilm } from './film.mjs';

const here = dirname(fileURLToPath(import.meta.url));

/** The page a person uses: a button to press and a pane to select in, under a dialog. */
const PAGE = `<!doctype html><button style="margin:80px">Press</button>
<textarea style="display:block;width:300px"></textarea><dialog>In front</dialog>
<script>document.querySelector('button').onclick = () => document.querySelector('dialog').showModal()</script>`;

test('a take becomes a film with its waiting shortened, captions and a poster', { timeout: 60_000 }, async () => {
  const folder = mkdtempSync(join(tmpdir(), 'clio-film-'));
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 640, height: 400 } });
    await page.setContent(PAGE);
    const film = await startFilm(page, join(folder, 'frames'));
    film.caption('A person types.');
    await film.point(page.locator('textarea'));
    await film.type('seen');
    assert.equal(await page.locator('textarea').inputValue(), 'seen');
    film.caption('Waiting.');
    await film.waiting(8, () => page.waitForTimeout(8000));
    film.caption('The button is pressed.');
    await film.point(page.getByRole('button'));
    await page.getByRole('dialog').waitFor();
    film.poster();
    await film.rest(1);
    await film.stop();

    const out = join(folder, 'film.mp4');
    const made = spawnSync('python3', [join(here, 'assemble.py'), join(folder, 'frames'), out], { encoding: 'utf8' });
    assert.equal(made.status, 0, made.stderr);
    const captions = readFileSync(join(folder, 'film.vtt'), 'utf8');
    const starts = [...captions.matchAll(/^00:00:(\d\d\.\d{3}) -->/gm)].map(([, at]) => Number(at));
    assert.equal(starts.length, 3, captions);
    const waiting = starts[2] - starts[1];
    assert.ok(waiting > 0.6 && waiting < 2, `8 s of waiting take ${waiting} s`);
    const probe = spawnSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', out], { encoding: 'utf8' });
    assert.ok(Number(probe.stdout) > starts[2], probe.stderr);
    assert.ok(statSync(join(folder, 'film.jpg')).size > 1000);
  } finally {
    await browser.close();
    rmSync(folder, { recursive: true, force: true });
  }
});
