/** The map films 5 and 6 start from, and where to draw on it. */

/** The peak of 1 September 2019 and the Bahamas around it: west, south, east, north. */
const PEAK = { west: -78.9, south: 25.9, east: -76.3, north: 27.2 };

export const DORIAN = {
  workspace: 'Hurricanes',
  files: ['../../../public/datasets/atlantic-hurricanes-noaa.csv'],
  /** Asked before the film starts, in the same conversation. */
  before:
    'Map Hurricane Dorian near the Bahamas from atlantic-hurricanes-noaa.csv, 29 August to 4 September 2019, coloured by wind speed. Keep the explanation to one sentence.',
};

/** The map of the answer, drawn and in view. */
export async function dorianMap({ page, see }) {
  const map = page.locator('[data-slot="a2ui-map-surface"]');
  await see(map, 'CLIO did not answer with a map.', 60);
  await map.last().scrollIntoViewIfNeeded();
  await page.waitForFunction(
    () => {
      const surface = [...document.querySelectorAll('[data-slot="a2ui-map-surface"]')].at(-1);
      return surface?.__clioMap?.areTilesLoaded();
    },
    undefined,
    { timeout: 60_000 },
  );
  return map.last();
}

/** The corners of the box around the peak, in the window, wherever the map's view put it. */
export async function boxOnMap(map, name) {
  const box = await map.evaluate((surface, { west, south, east, north }) => {
    const canvas = surface.__clioMap.getCanvas().getBoundingClientRect();
    const place = (longitude, latitude) => {
      const point = surface.__clioMap.project([longitude, latitude]);
      return { x: canvas.left + point.x, y: canvas.top + point.y };
    };
    const from = place(west, north);
    const to = place(east, south);
    const bottom = Math.min(canvas.bottom, window.innerHeight);
    const seen =
      from.x > canvas.left && from.y > canvas.top && to.x < canvas.right && to.y < bottom;
    return { from, to, seen };
  }, PEAK);
  if (!box.seen) throw new Error(`The map does not show ${name}. This take cannot be used.`);
  return box;
}
