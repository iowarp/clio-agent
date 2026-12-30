import { connect } from './@clio/view-kit.js';

const [status, list] = ['status', 'notes'].map((id) => document.getElementById(id));

// The button starts a message, and the agent keeps the note with the plugin's tool.
const view = await connect({ control: () => view.draft('Note down: ') });
view.controls({ buttons: [{ id: 'write', label: 'Write a note', icon: 'pencil' }] });

function row(text) {
  const line = Object.assign(document.createElement('li'), { textContent: text });
  line.onclick = () => view.selection({ label: 'Note', text }); // offered as Add to message
  return line;
}

// The function's value now, and again each time a note is added.
view.follow(
  'notes',
  {},
  ({ value }) => {
    status.textContent = value.length ? '' : 'No notes yet.';
    list.replaceChildren(...value.map(row));
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
