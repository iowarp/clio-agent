/**
 * Film 8, `docs-session-export`, in the live Video and Carousel examples of docs/widgets.
 *
 * Run, from site/video, best in the conversation of film 1, which is then not made again:
 *   CLIO_WEB_LINK="$(clio-agent web-link --port N)" \
 *     node run.mjs storyboards/session-export.mjs OUT --conversation /workspaces/…/sessions/…
 * Without --conversation (and with --approve-workspace) it asks for the report of film 1 first.
 *
 * The model must have answered with a Word report. The film itself asks it nothing.
 * The take ends with a sentence where the report's card or the saved page is missing.
 *
 * Publish it only if the contact sheet shows
 *   - the request and the answer, with the report's card, in CLIO and again in the saved page;
 *   - the menu open on Export, with nothing ticked;
 *   - the steps of the work opened in the saved page;
 *   - no name, path or other conversation that should not be public: the export has the prompts,
 *     the commands and the folder names of the conversation.
 *
 * The film is not in this repository. In gact-tui replace
 *   web/tests/fixtures/docs-media/docs-session-export.mp4
 * (no poster and no captions file are used there), and in web/src/lib/gallery-repository.ts set the
 * `size_bytes` of `artifact_guide_export` to the new file's size. Once that is merged, set `ref` of
 * the iowarp/gact-tui checkout in clio-agent's .github/workflows/pages.yml to a commit that has it.
 */
export default {
  name: 'docs-session-export',
  workspace: 'Mauna Loa',
  files: ['mauna-loa/co2_mm_mlo.csv'],
  before:
    'Write a two-page Word report from co2_mm_mlo.csv for our group meeting: how fast has CO2 at Mauna Loa risen in each decade since 1960? Include a chart and a table.',
  async film({ page, film, button, see, download }) {
    await see(button(/^Open .*\.docx$/), 'The conversation has no Word report.');
    film.caption('Export the conversation from its menu.');
    await film.rest(2);
    await film.point(button('Conversation menu'));
    await film.point(page.getByRole('menuitem', { name: 'Export' }));
    await film.rest(1.5);
    const file = await download(() =>
      film.point(page.getByRole('menuitem', { name: 'Download HTML' })),
    );
    film.caption('One file a colleague can read without CLIO.');
    await film.goto(`file://${file}`);
    await see(button(/^Open .*\.docx$/), 'The saved page does not show the answer.', 60);
    await film.rest(3);
    film.poster();
    film.caption('The steps of the work are in it too.');
    await film.point(button(/^Expand /).first());
    await film.rest(4);
  },
};
