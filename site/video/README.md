# Films of CLIO

Every film on the site shows the real app answering a plain request with a real model. This folder makes them; nothing of the site's build depends on it.

| File | What it does |
|---|---|
| `storyboards/` | The films as modules: the request, the steps, the captions, and the facts to check the result against |
| `run.mjs` | Prepares a workspace and a conversation, runs a storyboard and films it |
| `film.mjs` | Films a page: frames, the pointer, the clock, captions, sound |
| `assemble.py` | Makes the mp4, the captions file, the poster and a contact sheet from the frames |
| `cut.py`, `edits/` | Cuts a short silent clip from a published film. The home page's plugins clip is `edits/plugins-loop.json` |

## The standard

- One plain request, as a person would write it. No tool, step or library is named in it. If the result is wrong, the take is not published and the fault is reported: the request is not rewritten until it works.
- One take. Nothing is cut out.
- The pointer is visible, moves at a person's pace, and presses every control the film is about.
- Text is typed smoothly, key by key, not pasted.
- Only waiting for the model is played fast. The clock on screen says so, with the factor and the real time, and the caption of that stretch says the factor too. Gestures and reading stay at normal speed, and so does anything spoken.
- The left bar is folded, no notice stands on top, and the result is beside the conversation. Dark theme, 1440 x 900.
- A finished screen rests long enough to be read, at least 2.5 seconds.
- Each film has a captions file (`.vtt`) and a poster (`.jpg`) of its own name. The page's caption says the model, the length of the film and the real time.
- No key, name, path or conversation of yours is on screen: film with a home of its own.

## Make a film

You need FFmpeg, Python, and the site's packages (`pnpm install` in `site/`, and `pnpm exec playwright install chromium` once).

1. Start a CLIO with a home of its own and the model you want to show:

   ```sh
   CLIO_AGENT_HOME=/path/to/a/new/folder clio-agent serve --port 17900
   ```

   Connect the model before you film. The app must be a complete build, which an installed CLIO has: films 7 and 8 save an HTML export, and an app built with `vite build` alone cannot make one. `scripts/cloud/stack.sh` builds both parts.

2. Film a storyboard, from `site/video`:

   ```sh
   CLIO_WEB_LINK="$(clio-agent web-link --port 17900)" \
     node run.mjs storyboards/word-report.mjs ~/films/word-report-1
   ```

   The link signs in once, so ask for a new one for each take. Use a new folder for each take; an old one is not overwritten. Where CLIO asks first whether programs may run in a new workspace, add `--approve-workspace`: it says yes before the film starts. `--watch` shows the browser.

Then follow the list.

## After recording

1. Assemble: `python assemble.py OUT/frames OUT/NAME.mp4`. `run.mjs` prints the line.
2. Read the contact sheet, `OUT/NAME-sheet.jpg`, against the head of the storyboard's module, and watch the film to the end. Check every number against [the facts](storyboards/README.md#what-is-true-to-check-the-results). If one is wrong, report it and do not publish the take.
3. Copy `NAME.mp4`, `NAME.vtt` and `NAME.jpg` to `site/public/media/`. The contact sheet stays out.
4. Apply the page patch, from the repository root. `git apply site/video/storyboards/pages.patch` puts films 1 to 4 on their pages: it applies once the media of all four exist, because a page must not name a film that is not there. `git apply site/video/storyboards/re-recorded.patch` gives films 5 to 7 the captions of the new takes. Write the speed-up you used if it is another one, and delete the patch once it is applied.
5. Export the docs: `node site/scripts/export-docs-markdown.mjs`.
6. Record the plugin baseline again, since the guide plugin holds the exported docs: `uv run python scripts/plugin_baseline.py --write`.
7. In `site/`: `pnpm test`, `pnpm build`, `pnpm test:browser`. A test fails when a page names a film that is not there, and when a film is on no page.

Read the run as well as the film: `python scripts/turn_timeline.py SESSION --url URL` prints what each step cost. A right answer that took repeated work is a defect to report.

## Write a storyboard

A module whose default export has the film's `name`, its `workspace`'s title, its input `files` (from `storyboards/inputs/`), where needed a request to ask `before` the film starts, and `film(scene)`. `run.mjs` lists what a scene has: `say`, `answered(speed)`, `see(thing, missing)`, `openFile`, `openCard`, `control(name)` for a button of the open file, in its toolbar or folded into **File actions**, `download`, and `film` itself, with `point`, `drag`, `type`, `scroll`, `rest`, `goto`, `caption` and `poster`. Wait with `answered` and `see`, not for a time: what the model makes comes when it comes. For a page that speaks, `film.hear(frame)` records its sound and `assemble.py` lays it under the picture.

`pnpm test:video` in `site/` films a small page and checks the film.
