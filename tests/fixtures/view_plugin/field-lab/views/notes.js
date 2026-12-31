import { connect } from './@clio/view-kit.js';

const list = document.getElementById('notes');
let newestFirst = false;
let notes = [];

const view = await connect({
  control: ({ id }) => {
    if (id !== 'order') return;
    newestFirst = !newestFirst;
    view.remember({ newestFirst });
    draw();
  },
  contents: () => notes.join('\n'),
});

function draw() {
  const rows = newestFirst ? [...notes].reverse() : notes;
  list.replaceChildren(
    ...rows.map((text) => Object.assign(document.createElement('li'), { textContent: text })),
  );
  document.getElementById('empty').hidden = notes.length > 0;
  view.controls({
    buttons: [
      { id: 'order', label: 'Newest first', icon: 'arrow-left', pressed: newestFirst },
    ],
    facts: [{ text: `${notes.length} notes` }],
    contents: notes.length > 0,
  });
  view.state([`Field notes: ${notes.length}`, ...notes.slice(-10)]);
}

/** Run a tool of the plugin, and say what came of it. */
async function run(name, args, done) {
  const said = document.getElementById('said');
  said.textContent = 'Waiting';
  try {
    const { isError, content, structuredContent } = await view.callTool(name, args);
    said.textContent = isError ? content[0].text : done(structuredContent);
  } catch (error) {
    said.textContent = `${error.reason}: ${error.message}`;
  }
}
const text = document.getElementById('text');
document.getElementById('keep').onclick = () =>
  run('note_down', { text: text.value }, () => 'Kept');
document.getElementById('sign').onclick = () =>
  run('sign_off', { by: 'Ada' }, ({ signed }) => `Signed by ${signed}`);

newestFirst = Boolean(view.context.memory?.newestFirst);
// Another number each time the page loads: a frame that moved in CLIO would show a new one.
document.getElementById('loaded').textContent = `Page ${crypto.randomUUID().slice(0, 8)}`;
view.follow(
  'notes',
  { title: view.context.view.title },
  ({ value }) => {
    notes = value.notes;
    draw();
    view.ready();
  },
  (error) => {
    document.getElementById('empty').textContent = error.message;
    view.ready();
  },
);
