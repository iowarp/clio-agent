/**
 * Film 6, `clio-region-figure`, on docs/widgets/interaction.
 *
 * Run, from site/video, with a model that reads images (without one the camera button is off):
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/region-figure.mjs OUT --approve-workspace
 *
 * The model must answer
 *   - before the film: with an interactive map of Dorian that shows the Bahamas;
 *   - in the film: with a PNG, shown in the answer or as a file card.
 * The take ends with a sentence where one of these does not come.
 *
 * Publish it only if the contact sheet shows
 *   - the box S1 on the Bahamas, and the request with its mark under the map;
 *   - the figure large at the end, with a real coastline (Grand Bahama north of Great Abaco's
 *     west, no invented island) and both peaks marked: 1 September 2019, 16:40 UTC at 26.5 N
 *     77.0 W and 18:00 UTC at 26.5 N 77.1 W, 160 kt;
 *   - no error row and no question of CLIO's.
 */
import { boxOnMap, dorianMap, DORIAN } from './dorian.mjs';

export default {
  name: 'clio-region-figure',
  ...DORIAN,
  async film(scene) {
    const { page, film, button, say, answered, see, openCard } = scene;
    const map = await dorianMap(scene);
    film.caption('Draw a box over the part you mean and say what you want.');
    await film.rest(1);
    await film.point(button('Capture labelled regions').last());
    const box = await boxOnMap(map, 'the northern Bahamas');
    await film.drag(box.from, box.to);
    await see(button('Done'), 'The box did not open its comment.');
    await film.type('A close-up of this, with the coastline and the times of both peaks.');
    await film.point(button('Done'));
    await film.point(button('Add 1 mark to message'));
    await see(button('Remove comment on a view'), 'The mark did not reach the message.');
    film.caption('The marked picture goes with your message.');
    await say('Make this as a PNG for a slide.');
    await film.rest(2);
    film.caption(
      'CLIO draws the figure. Waiting is played 8 times faster; the clock shows the real time.',
    );
    await answered(8);
    const shown = button(/^Enlarge .*\.png$/);
    const card = button(/^Open .*\.png$/);
    await see(shown.or(card), 'CLIO did not make a PNG.');
    film.caption('The close-up, ready for the slide.');
    await film.rest(2);
    if (await shown.count()) await film.point(shown.last());
    else await openCard('.png');
    await film.rest(5);
    film.poster();
  },
};
