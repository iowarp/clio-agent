import { describe, expect, it } from 'vitest';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import sharp from 'sharp';

const docs = readdirSync('src/content/docs/docs', { recursive: true })
  .filter((name) => name.endsWith('.mdx'))
  .map((name) => `src/content/docs/docs/${name}`);
const pages = docs.map((name) => readFileSync(name, 'utf8'));
const home = ['src/pages/index.astro', 'src/components/home/CapabilityTabs.tsx']
  .map((name) => readFileSync(name, 'utf8'))
  .join('\n');

const isVideo = (path) => readFileSync(path).subarray(4, 8).toString() === 'ftyp';

describe('published recordings', () => {
  const recordings = new Set(
    pages.flatMap((page) =>
      [...page.matchAll(/<WidgetRecording\s+name="([^"]+)"/g)].map((match) => match[1]),
    ),
  );

  it('ships the video, poster and captions of every recording a page shows', async () => {
    expect(recordings.size).toBeGreaterThan(0);
    for (const name of recordings) {
      expect(isVideo(`public/media/${name}.mp4`), name).toBe(true);
      expect((await sharp(`public/media/${name}.jpg`).metadata()).width).toBeGreaterThan(300);
      expect(readFileSync(`public/media/${name}.vtt`, 'utf8')).toMatch(/^WEBVTT/);
    }
  });

  it('publishes no recording that no page shows', () => {
    const published = readdirSync('public/media').filter((name) => name.endsWith('.mp4'));
    expect(published.filter((name) => !recordings.has(name.slice(0, -4)))).toEqual([]);
    const clips = readdirSync('public/media/home').filter((name) => name.endsWith('.mp4'));
    const shown = (name) =>
      home.includes(`/media/home/${name}`) ||
      (name.startsWith('cap-') && home.includes(`id: '${name.slice(4, -4)}'`));
    expect(clips.filter((name) => !shown(name))).toEqual([]);
    for (const name of clips) {
      expect(existsSync(`public/media/home/${name.replace('.mp4', '.webp')}`), name).toBe(true);
    }
  });
});

describe('product captures', () => {
  it('are each on a page', () => {
    const shown = new Set(
      docs.flatMap((name, index) =>
        [...pages[index].matchAll(/['"(]([^'"()\s]+\.(?:png|jpe?g|webp))['")]/g)].map((match) =>
          resolve(dirname(name), match[1]),
        ),
      ),
    );
    for (const folder of ['src/assets/captures', 'src/assets/tutorials']) {
      const files = readdirSync(folder, { recursive: true }).filter((name) => /\.(png|jpe?g|webp)$/.test(name));
      expect(files.filter((name) => !shown.has(resolve(folder, name)))).toEqual([]);
    }
  });
});
