import { connect } from './@clio/view-kit.js';

const view = await connect();
const [box, status, list] = ['text', 'status', 'notes'].map((id) => document.getElementById(id));

async function keep() {
  const text = box.value.trim();
  if (!text) return;
  try {
    const result = await view.callTool('take_note', { text });
    if (result.isError) throw new Error(result.content[0].text);
    box.value = '';
  } catch (error) {
    status.textContent = error.message;
  }
}
document.getElementById('keep').onclick = keep;
box.onkeydown = ({ key }) => key === 'Enter' && keep();

// The function's value now, and again each time a note is added.
view.follow(
  'notes',
  {},
  ({ value }) => {
    status.textContent = value.length ? '' : 'No notes yet.';
    list.replaceChildren(
      ...value.map((text) => Object.assign(document.createElement('li'), { textContent: text })),
    );
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
