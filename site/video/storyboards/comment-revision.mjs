/**
 * Film 3, `docs-comment-revision`, on docs/comments.
 *
 * Run, from site/video:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/comment-revision.mjs OUT --conversation /workspaces/…/sessions/… \
 *       --set sentence="words of one line of page 1" --set chart=left,top,right,bottom
 *
 * The model must answer
 *   with a new version of the Word file of film 1, in a card below the first.
 *
 * Publish it only if the contact sheet shows
 *   - both marks where they belong, S1 on the sentence and S2 around the chart;
 *   - the changed sentence and the mark at December 2022 in the new version, the rest unchanged;
 *   - an answer under each of the two threads.
 */
export default {
  name: 'docs-comment-revision',
  workspace: 'Mauna Loa',
  files: [],
  async film({ page, film, button, given, answered, openCard }) {
    if (!given.sentence || !given.chart)
      throw new Error('Give --set sentence="…" and --set chart=…: see the top of this file.');
    await openCard('.docx');
    await film.rest(3);
    film.caption('Comment on the part you mean. Select a sentence and say what to change.');
    await film.point(button('Comments'));
    await film.rest(1);
    const words = await page.getByText(given.sentence).last().boundingBox();
    if (!words) throw new Error('The sentence is not on screen.');
    const middle = words.y + words.height / 2;
    await film.drag({ x: words.x + 2, y: middle }, { x: words.x + words.width - 2, y: middle });
    await film.type('Say here how this compares with the 1960s.');
    await film.point(button('Done'));
    film.caption('Or draw a box over the chart.');
    await film.point(page.getByRole('combobox', { name: 'Comment mode' }));
    await film.point(page.getByRole('option', { name: 'Region' }));
    // The chart's place on the page: left,top,right,bottom in the window.
    const [left, top, right, bottom] = given.chart.split(',').map(Number);
    await film.drag({ x: left, y: top }, { x: right, y: bottom });
    await film.type('Mark where the eruption moved the measurements to Maunakea.');
    await film.point(button('Done'));
    film.caption('Both go to CLIO together, with the words and a picture of the page.');
    film.poster();
    await film.point(button('Send 2 comments'));
    await film.rest(2);
    film.caption('CLIO changes the Word file. Waiting is played 8 times faster; the clock shows the real time.');
    await answered(8);
    film.caption('The new version: the sentence and the chart are changed.');
    await openCard('.docx');
    await film.rest(5);
    film.caption('Each comment keeps its answer and the version it made.');
    await film.point(button('Comments'));
    await film.point(button('Earlier threads'));
    await film.rest(4);
  },
};
