/**
 * Film 4, `docs-read-pdf`, on docs/working-with-files.
 *
 * Run, from site/video:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/read-pdf.mjs OUT --approve-workspace
 *
 * The model must answer
 *   with 37.9 % of the hours of 2014 kept (or 62.1 % not), the flag U (30.6 %) as the largest
 *   cut, and page 4.
 *
 * Publish it only if the contact sheet shows
 *   - those numbers in the answer, and that the hours are flagged, not deleted;
 *   - Table 1 in view at the end, beside the answer;
 *   - no error row.
 */
export default {
  name: 'docs-read-pdf',
  workspace: 'Mauna Loa',
  files: ['mauna-loa/co2_measurements.pdf', 'mauna-loa/co2_mm_mlo.csv'],
  async film({ page, film, button, say, answered, see, openFile, overDocument }) {
    film.caption('An eight-page description of how CO2 is measured on Mauna Loa.');
    await openFile('co2_measurements.pdf');
    await film.rest(2);
    await overDocument();
    await film.scroll(900);
    await film.rest(1);
    film.caption('A question about it, in plain words.');
    await say(
      "In co2_measurements.pdf, how much of a year's data is thrown out as not background air, and which rule removes the most? Show me where it says so.",
    );
    film.caption('CLIO reads the pages. Waiting is played 4 times faster; the clock shows the real time.');
    await answered(4);
    await see(page.getByText(/37\.9|62\.1/), 'The answer gives neither 37.9 nor 62.1 %.');
    film.caption('The answer gives the numbers and says where they stand.');
    await film.rest(5);
    film.caption('Table 1 on page 4, beside the answer: check it yourself.');
    await overDocument();
    const pages = page.getByText(/^\d+ \/ 8$/);
    while (Number.parseInt(await pages.innerText(), 10) < 4) await film.scroll(200);
    await film.scroll(560);
    await film.rest(3);
    film.poster();
    await film.point(button('Zoom in').last());
    await film.rest(4);
  },
};
