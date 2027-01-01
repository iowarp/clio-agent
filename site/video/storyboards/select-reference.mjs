/**
 * Film 5, `clio-select-reference`, on docs/widgets/interaction.
 *
 * Run, from site/video:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/select-reference.mjs OUT --approve-workspace
 *
 * The model must answer
 *   - before the film: with an interactive map of Dorian's observations that shows the Bahamas;
 *   - in the film: with the two times of the strongest wind in the box, 16:40 and 18:00 UTC on
 *     1 September 2019, both 160 kt.
 * The take ends with a sentence where the map, the selection or 16:40 does not come.
 *
 * Publish it only if the contact sheet shows
 *   - the selected points in the box, and how many, on the map and on the message;
 *   - both times and 160 kt in the answer, which names no wind outside the box;
 *   - the map in view from the first picture, and no question of CLIO's.
 * Write the number of selected points the film shows into the caption of the page.
 */
import { boxOnMap, dorianMap, DORIAN } from './dorian.mjs';

export default {
  name: 'clio-select-reference',
  ...DORIAN,
  async film(scene) {
    const { page, film, button, say, answered, see } = scene;
    const map = await dorianMap(scene);
    film.caption('Select observations on the map.');
    await film.rest(1.5);
    await film.point(button('Box select map points').last());
    const box = await boxOnMap(map, 'the peak near the Bahamas');
    await film.drag(box.from, box.to);
    await see(button('Zoom to selection'), 'The box selected no observation.');
    await film.rest(1.5);
    film.caption('Reference this puts them on your next question.');
    await film.point(button('Reference this').last());
    await film.rest(1);
    await say('When were the winds strongest here?');
    film.caption(
      'CLIO reads the selected records. Waiting is played 4 times faster; the clock shows the real time.',
    );
    await answered(4);
    await see(page.getByText(/16:40/).last(), 'The answer does not name 16:40 UTC.');
    film.caption('The answer comes from the selected records.');
    await film.rest(4.5);
    film.poster();
  },
};
