/**
 * Film 2, `docs-slide-deck`, on docs/working-with-files.
 *
 * Run, from site/video:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/slide-deck.mjs OUT --approve-workspace
 *
 * The model must answer
 *   with a PowerPoint file (.pptx) of five slides as a file card.
 *
 * Publish it only if the contact sheet shows
 *   - five slides, no text outside its box, a chart with its unit;
 *   - rises that agree with the README's table, to 0.1 ppm;
 *   - the last slide, on what the data leaves out, large at the end.
 */
export default {
  name: 'docs-slide-deck',
  workspace: 'Mauna Loa',
  files: ['mauna-loa/co2_mm_mlo.csv'],
  async film({ film, button, say, answered, see, openCard, overDocument }) {
    film.caption('The same data, another reader: five slides for students.');
    await say(
      'Make a five-slide PowerPoint from co2_mm_mlo.csv for a ten-minute talk to students: what the record shows, how the yearly rise has changed, and what the data leaves out.',
    );
    film.caption(
      'CLIO chooses what goes on each slide and draws the chart. Waiting is played 8 times faster; the clock shows the real time.',
    );
    await answered(8);
    await see(button(/^Open .*\.pptx$/), 'CLIO did not make a PowerPoint file.');
    await film.rest(2.5);
    film.caption('The deck opens as its slides, beside the conversation.');
    await openCard('.pptx');
    await film.rest(4);
    film.poster();
    film.caption('One point a slide.');
    await overDocument();
    for (let slide = 2; slide <= 5; slide++) {
      await film.scroll(379);
      await film.rest(3);
    }
    film.caption('What the record leaves out has a slide of its own.');
    await film.point(button('Maximize canvas'));
    // The larger slides move the page back: go on to the last one again.
    await overDocument();
    await film.scroll(3000, { step: 120 });
    await film.rest(4);
  },
};
