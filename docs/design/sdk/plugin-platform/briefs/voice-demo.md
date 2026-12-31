# Brief for a Claude session on the owner's computer: record "CLIO gives itself a voice and a face"

You run on the owner's own computer, where CLIO's Web interface, a microphone, sound and
a normal network exist. A cloud session built and tested everything up to the one thing
it could not do: receive the live picture and sound of the face (its network passes
HTTPS only). Your job is to run the demo for real and record it properly, with sound.

## What the demo must show (the owner's words)

"On asking, CLIO web-searches, finds the API for the service, reads its docs,
understands everything, goes and writes the plugin by itself, loads it, gets accepted
and works." Then: "enable on the workspace, go to another conversation with it open",
"voice in, voice out over the face", "half way through just goes full tab on the face
and then boom, CLIO is a voice interface".

Nothing is prepared for CLIO: no ready-made plugin exists (one was written and removed
on purpose), and the request names no tool, no API and no steps. If CLIO does not get
there from a plain request, that is the finding: record it, read the run's timeline,
and report it. Do not help it with hints in the prompt, and do not edit the plugin it
writes by hand.

## Before you start

1. Check out the `plugin-platform` branch of `iowarp/clio-agent` with its submodules,
   and of `iowarp/gact-tui`. `uv sync --extra dev --extra optimizers` in the first,
   `pnpm install --frozen-lockfile` in the second.
2. Start CLIO on a model through the API, not a subscription (people asked whether the
   first video was a real model because of a sign-in chip): set the Anthropic key in the
   environment of the server only, provider `anthropic`, model `claude-opus-5-6`
   (`uv run clio-agent serve`, and the Web interface from gact-tui: `pnpm --filter
   @clio/workspace dev`, or `clio web`). Never print a key, never put one in a file of
   the repository, a prompt, or the recording.
3. The Anam key: the owner gives it to CLIO himself, on the card or the question CLIO
   shows when the plugin needs it. You never type it, and it must not be visible in the
   recording (the field is a password field; do not film a paste from a visible place).
   A free key has 30 minutes in all and one session at a time: do one rehearsal of at
   most two minutes, then the take.
4. Voice in: no dictation key will be given for this take. CLIO's own dictation (the
   microphone button of the message box, and the same component when a tab asks CLIO
   to listen) needs an ElevenLabs key under Settings > Voice; it has been tested
   elsewhere and is not part of this demo. So the questions are spoken only if the
   plugin CLIO writes brings speech recognition of its own (the service's, or the
   browser's). If the tab asks CLIO to listen and CLIO answers that dictation needs a
   key, that is a result: film it, say so in what you hand back, and go on with typed
   questions while the face answers aloud. Do not add a key and do not swap in another
   dictation.
5. Use Chrome or Edge for the take. The Linux desktop app cannot show the face (its
   engine has no live connections); the Windows and macOS desktop apps are untested: try
   the Web interface first, and report separately what the desktop app does.

## The storyboard

Conversation 1, in a workspace (create one named for the demo, with two or three small
files in it; not the default "no workspace" place, where "This workspace" cannot be
chosen):

1. Type, at a human pace: "I have a key for Anam, the talking-avatar service. I'd like
   you to have a voice and a face: a tab where a face reads your answers aloud, and
   where I can talk to you instead of typing. I want it in every conversation of this
   workspace."
2. Let the camera see CLIO search the web, read the service's documentation and write
   the files (the code appears as it is written). Waiting is played fast, and the film
   says so on screen with the real time (see the recorder).
3. The card: rest on what it says (which sites it talks to; that it opens live audio and
   video connections; that it reads the answers as they are written and sends what you
   say as your message; where it is used: the workspace). Press "See its code", scroll
   through it, close. Press "Have CLIO review it" once and show the review. The owner
   enters his key in the field of the card (film the card, not the key). Accept.
4. The tab appears. If CLIO asks to let the plugin send data to the service's host, or
   to open a live connection, show the question and allow it.

Conversation 2, a new conversation in the same workspace:

5. The tab is there without asking for anything. Start the face.
6. Type a short question about one of the workspace's files. The face reads the answer
   aloud while the text is written. Let it finish one answer of two or three sentences.
7. Press the tab's talk control and ask the next question by voice. CLIO shows that it
   listens; the words become the message; the face answers aloud.
8. Go to the full view of the tab and hold one more spoken exchange there.
9. Stop the face. End on the conversation with the tab beside it.

Keep the whole film under four minutes of playing time.

## What the cloud session's own run showed (2026-12-31)

A plain request, the real model through the API, no hints. Use it to know what to
expect, not as a script: CLIO designs the tab anew each time.

- CLIO looked for an existing plugin, found none, read the service's documentation and
  wrote the plugin itself in about eight minutes: one Python file, the page's files, and
  the service's browser library bundled with its licence. It tried its own page three
  times before showing the card.
- One card: the two hosts of the service, a line about live connections, that it reads
  the answers as they are written and sends what you say, the tab, "Your sign-ins" with
  the key's field behind "Show the field", and "This workspace" already proposed.
- In the second conversation the tab was there. Pressing its start control brought one
  question, "Let <the plugin> send data to <the service's host>", with Approve; it now
  shows above the view as well as in the conversation.
- From there the session token came back, the library connected inside the page and the
  tracks were live. The picture and sound never arrived: that machine's network passes
  HTTPS only. Everything after that point is unverified, and is what you are recording.
- Buttons a recording program must be ready to press, by their names: Accept, Approve,
  Approve for this conversation (behind an arrow), Approve once, Allow, Allow these web
  search sources, Add, Give it, Save. A program that misses one makes the take hang and
  looks like a fault of CLIO's; it is not.
- A view that is open takes a plugin's new version by itself when a change is accepted.
  If CLIO changes the plugin after the card, the open tab reloads and says so.

## Recording, properly

The recorder that made the earlier videos is in `demo/` beside this brief: `film.mjs` (a Playwright
helper: the browser's own screencast as frames with their times, a pointer that is
visible and moves at a human pace, also over a plugin's frame, the real time on screen,
and "waiting, played ×N" when a stretch is sped up) and `assemble.py` (frames to an
mp4 at 30 frames a second with the sped-up stretches, then sound laid under it). The
script `voice-demo.mjs` is the storyboard above as code, and `board-demo.mjs` is the take
that made the task-board film, as a worked example; adapt its locators to what CLIO
actually built, since the tab is CLIO's own design each time.

Rules the earlier videos were corrected for, all of which apply:
- No banner at the top, the left bar folded, the right panel shown before and after.
- The pointer is visible; text is typed smoothly, not pasted; every control the film is
  about is actually pressed with the pointer on it.
- Nothing is cut out except waiting, and waiting is shown as waiting, with real time.
- A caption or a first frame says: which model, that the plugin was written by CLIO
  in this take, the real duration, and what was sped up.

Sound, which the earlier videos did not have:
- The face's voice: record it from the page itself, not from the room. `film.mjs` has
  `hear(frame)`: it finds the `<video>` or `<audio>` of the face inside the plugin's
  frame and records its sound track with the browser's own recorder; `assemble.py` lays
  it under the picture by its start time. This part was tested in the cloud session
  only with a generated tone, never with the service: check the first rehearsal by ear.
- Your spoken questions: for a repeatable take, give the browser a recorded question as
  its microphone (Chrome: `--use-fake-device-for-media-stream
  --use-file-for-fake-audio-capture=/path/question.wav%noloop`), one file per question,
  recorded by the owner in his own voice; `assemble.py` lays each file in at the moment
  the talk control was pressed. If the owner would rather speak live, record the
  system's sound and the microphone with the operating system's recorder instead and
  say so in the caption.
- Never speed up a stretch in which the face is speaking.

## What to hand back

- The film (mp4, with sound), the plugin's folder as CLIO wrote it, and the run's
  timeline (`python scripts/turn_timeline.py SESSION --url URL`) for both
  conversations: what CLIO searched and read, what it wrote, what it tried twice, where
  a person waited. A correct result reached by repeating itself is a defect to report.
- A list of what did not work or needed a second try, word for word as the person saw
  it, with a screenshot each. Do not fix CLIO to make the take succeed; report.
- Whether the same works in the desktop app on this system.
