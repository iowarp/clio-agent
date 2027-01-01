/**
 * Film 1, `docs-word-report`, on docs/working-with-files.
 *
 * Run, from site/video:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/word-report.mjs OUT --approve-workspace
 *
 * The model must answer
 *   with a Word file (.docx) as a file card.
 *
 * Publish it only if the contact sheet shows
 *   - the seven yearly rises of the README's table, to 0.1 ppm, in the report's table and chart;
 *   - a chart with its unit, two pages, and no error row;
 *   - the reading of the file, the pages and Download, each long enough to follow.
 */
export default {
  name: 'docs-word-report',
  workspace: 'Mauna Loa',
  files: ['mauna-loa/co2_mm_mlo.csv'],
  async film({ page, film, button, say, answered, see, openFile, openCard, overDocument }) {
    film.caption("A person asks for a two-page Word report from NOAA's CO2 record at Mauna Loa.");
    await say(
      'Write a two-page Word report from co2_mm_mlo.csv for our group meeting: how fast has CO2 at Mauna Loa risen in each decade since 1960? Include a chart and a table.',
    );
    film.caption('The data: one row a month since 1958.');
    await openFile('co2_mm_mlo.csv');
    await film.point(page.locator('button[aria-label="Source"]'));
    await film.rest(1);
    await overDocument();
    await film.scroll(560); // past the file's own description, to the numbers
    await film.rest(2);
    film.caption(
      'CLIO reads the file, works out the yearly rise and writes the report. Waiting is played 8 times faster; the clock shows the real time.',
    );
    await answered(8);
    await see(button(/^Open .*\.docx$/), 'CLIO did not make a Word file.');
    await film.rest(2.5);
    film.caption('The report opens beside the conversation.');
    await openCard('.docx');
    await film.rest(4);
    film.poster();
    film.caption('A chart, a table by decade, and what the data cannot say.');
    await overDocument();
    await film.scroll(700);
    await film.rest(3);
    await film.scroll(700);
    await film.rest(3);
    film.caption('Download saves the Word file, to edit as usual.');
    await film.point(button('Download').last());
    await film.rest(2.5);
  },
};
