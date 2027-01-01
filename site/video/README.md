# Films of CLIO

Every film on the site shows the real app answering a plain request with a real model. This folder makes them; nothing of the site's build depends on it.

| File | What it does |
|---|---|
| `storyboards/` | What each film shows: the request, the steps, the captions, the facts to check the result against. Four run as they are |
| `run.mjs` | Prepares a workspace and a conversation, runs a storyboard and films it |
| `film.mjs` | Films a page: frames, the pointer, the clock, captions, sound |
| `assemble.py` | Makes the mp4, the captions file and the poster from the frames |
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

   Connect the model before you film.

2. Film a storyboard, from `site/video`:

   ```sh
   CLIO_WEB_LINK="$(clio-agent web-link --port 17900)" \
     node run.mjs storyboards/word-report.mjs ~/films/word-report-1
   ```

   The link signs in once, so ask for a new one for each take. Use a new folder for each take; an old one is not overwritten. Where CLIO asks first whether programs may run in a new workspace, add `--approve-workspace`: it says yes before the film starts. `--watch` shows the browser.

3. Make the film and watch it to the end:

   ```sh
   python assemble.py ~/films/word-report-1/frames ~/films/word-report-1/docs-word-report.mp4
   ```

4. Check the result against the facts in [the storyboards](storyboards/README.md). Then copy the `.mp4`, `.vtt` and `.jpg` to `site/public/media/` and name the film on its page with `<WidgetRecording>`. A test fails when a page names a film that is not there, and when a film is on no page.

Read the run as well as the film: `python scripts/turn_timeline.py SESSION --url URL` prints what each step cost. A right answer that took repeated work is a defect to report.

## Write a storyboard

A module whose default export has the film's `name`, its `workspace`'s title, its input `files` (under `storyboards/inputs/`) and `film(scene)`. `run.mjs` lists what a scene has: `say`, `answered(speed)`, `openFile`, `openCard`, and `film` itself, with `point`, `drag`, `type`, `scroll`, `rest`, `caption` and `poster`. For a page that speaks, `film.hear(frame)` records its sound and `assemble.py` lays it under the picture.

`pnpm test:video` in `site/` films a small page and checks the film.
