/**
 * Film 7, `docs-dashboard-html`, on docs/dashboards.
 *
 * Run, from site/video:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/dashboard-html.mjs OUT --approve-workspace
 *
 * The model must answer, before the film, with a published dashboard (a card, or its tab open) that
 * has Fernhill on a map or in a table whose selection the other views follow.
 * The take ends with a sentence where the dashboard, the saved file's charts or Fernhill is missing.
 *
 * Publish it only if the contact sheet shows
 *   - a dashboard without an error panel, with Fernhill first empty at 8:15 and the changes -21,
 *     -16, 0, +16 and +21 bikes;
 *   - the saved file, alone in the window, with the same charts;
 *   - after the press on Fernhill, its place on the map marked and another view following it: its
 *     points in a chart, or its row where the table is in view. The map has no background there:
 *     the computer has no network in this part, and the page says so.
 */
export default {
  name: 'docs-dashboard-html',
  workspace: 'Bike stations',
  files: ['../../../public/datasets/bike-stations.csv'],
  before:
    'Build a dashboard from bike-stations.csv. When is Fernhill first recorded empty? Compare the change from 6 to 9 am by station. Put the time chart, station comparison, map, and exact counts together. Keep units and capacities visible. These are fictional dock counts, not individual bike journeys.',
  async film({ page, film, button, see, control, download }) {
    const card = page.locator('main').getByRole('button', { name: /^Open / });
    await see(card, 'CLIO did not publish a dashboard.');
    // CLIO often opens what it publishes by itself; else the card does.
    const title = (await card.last().getAttribute('aria-label')).replace(/^Open /, '');
    const open = page.locator('[data-slot="frame-bar"]').getByText(title, { exact: true });
    if (!(await open.isVisible())) await film.point(card.last());
    await see(open, 'What CLIO published did not open.');
    await see(page.locator('canvas:visible, svg[role="img"]:visible'), 'The dashboard drew no chart.', 60);
    if (await page.getByText(/^(Chart|Map|Table) unavailable$/).count())
      throw new Error('A view of the dashboard is unavailable.');
    film.caption('A dashboard CLIO built from a data file.');
    await film.rest(3);
    film.caption('Export it as one HTML file.');
    const file = await download(() =>
      control('Download', { menu: 'Download options', row: /HTML dashboard/ }),
    );
    film.caption('Open the file anywhere. Here the computer has no network.');
    await page.context().setOffline(true);
    await film.goto(`file://${file}`);
    await see(page.locator('canvas, svg[role="img"], figure svg'), 'The saved file shows no chart.', 60);
    await film.rest(3);
    film.caption('Selecting Fernhill still reaches the other views.');
    const marker = button('Select Fernhill');
    const row = page.getByRole('row', { name: /Fernhill/ });
    await see(marker.or(row), 'The saved file does not show Fernhill.');
    await film.point((await marker.count()) ? marker.first() : row.first());
    await see(page.getByText(/^1 of \d+ selected$/), 'Fernhill was not selected.');
    await film.rest(4);
    film.poster();
  },
};
