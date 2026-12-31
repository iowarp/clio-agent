import { connect } from './@clio/view-kit.js';

const [status, list, text, add] = ['status', 'notes', 'text', 'add'].map((id) =>
  document.getElementById(id),
);
const view = await connect();
// A new conversation has no message yet, and its tab calls no tools.
if (!view.offers('tools/call')) document.querySelector('.new').remove();

/** The button runs the plugin's tool, as the agent's calls run: CLIO may ask the person first. */
async function keep() {
  const note = text.value.trim();
  if (!note) return;
  add.disabled = true;
  try {
    const { isError, content } = await view.callTool('take_note', { text: note });
    if (isError) status.textContent = content[0].text;
    else text.value = '';
  } catch (error) {
    status.textContent = error.message; // such as that the person said no
  }
  add.disabled = false;
}
add.onclick = keep;
text.onkeydown = ({ key }) => key === 'Enter' && keep();

function row(note) {
  const line = Object.assign(document.createElement('li'), { textContent: note });
  line.onclick = () => view.selection({ label: 'Note', text: note }); // offered as Add to message
  return line;
}

// The function's value now, and again each time a note is added, by the agent or here.
view.follow(
  'notes',
  {},
  ({ value }) => {
    status.textContent = value.length ? '' : 'No notes yet.';
    list.replaceChildren(...value.map(row));
    view.state([`${value.length} notes are listed`, ...value.slice(-5)]); // for the agent
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
