import { ProposalState, connect } from './@clio/view-kit.js';

/** A pause in typing. Unit: ms. */
const PAUSE = 400;

const text = document.getElementById('text');
const said = document.getElementById('said');
/** What the file held when the page last read or wrote it, and which version that is. */
let base = { text: '', version: '' };
let timer;
/** One at a time: a save, or taking in what somebody else wrote. */
let last = Promise.resolve();
const inTurn = (work) =>
  (last = last.then(work).catch((error) => (said.textContent = error.message)));

const unsaved = () => text.value !== base.text;
const byItself = () =>
  view.offers('clio/file/save') && view.context.allowed.includes('save_changes');

const view = await connect({
  control: () => inTurn(offer),
  fileChanged: () => inTurn(takeIn),
  context: () => pause(),
});

const controls = () =>
  view.controls({
    buttons: byItself()
      ? []
      : [{ id: 'save', label: 'Save the log', icon: 'save', disabled: !unsaved() }],
    unsaved: unsaved(),
  });

async function read() {
  const { version } = await view.read(0, 1);
  return { text: new TextDecoder().decode(await view.readAll({ version })), version };
}

/** The lines `to` has in the place of some of `from`: where they start, how many go, which come. */
function change(from, to) {
  let start = 0;
  while (start < from.length && start < to.length && from[start] === to[start]) start += 1;
  let end = 0;
  while (
    end < from.length - start &&
    end < to.length - start &&
    from.at(-1 - end) === to.at(-1 - end)
  )
    end += 1;
  return { start, removed: from.length - start - end, lines: to.slice(start, to.length - end) };
}

/** What both wrote, or `undefined` when it was in the same lines. */
function merged(from, mine, theirs) {
  const lines = from.split('\n');
  const rows = [change(lines, mine.split('\n')), change(lines, theirs.split('\n'))];
  const [first, second] = rows.toSorted((a, b) => a.start - b.start);
  if (mine !== from && first.start + first.removed > second.start) return undefined;
  for (const { start, removed, lines: made } of [second, first])
    lines.splice(start, removed, ...made);
  return lines.join('\n');
}

/** Put what somebody else wrote into what is on the page, and leave the caret at its words. */
async function takeIn() {
  const now = await read();
  if (now.version === base.version) return;
  const both = merged(base.text, text.value, now.text);
  if (both === undefined) {
    said.textContent = 'You and someone else changed the same line.';
    return;
  }
  const after = text.value.length - text.selectionEnd;
  text.value = both;
  text.setSelectionRange(both.length - after, both.length - after);
  base = now;
  said.textContent = 'Someone else wrote in it.';
  pause();
}

const bytes = (value) => new TextEncoder().encode(value).buffer;

async function save() {
  if (!unsaved() || !byItself()) return;
  const value = text.value;
  try {
    const { version } = await view.save({ bytes: bytes(value), version: base.version }, 'the log');
    base = { text: value, version };
    said.textContent = 'Saved.';
  } catch (error) {
    if (error.reason !== 'file_changed') throw error;
    await takeIn();
  }
  await controls();
}

async function offer() {
  const value = text.value;
  const { version } = base;
  const { state, files } = await view.propose([{ bytes: bytes(value), version }], 'the log');
  if (state === ProposalState.saved) base = { text: value, version: files[0].version };
  said.textContent = state;
  await controls();
}

function pause() {
  clearTimeout(timer);
  timer = setTimeout(() => inTurn(save), PAUSE);
  void controls();
}

text.addEventListener('input', pause);
base = await read();
text.value = base.text;
await controls();
view.ready();
