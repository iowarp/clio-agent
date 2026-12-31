import { ProposalState, connect } from './@clio/view-kit.js';

const table = document.getElementById('cells');
const said = document.getElementById('said');
let rows = [];
let changed = new Set();

const view = await connect({
  control: ({ id }) => id === 'offer' && offer(),
  // Edits that are not saved stay: CLIO asks which version to keep when they are offered.
  fileChanged: () => !changed.size && load(),
  proposal: ({ state }) => {
    if (state === ProposalState.conflict) said.textContent = 'The file changed meanwhile.';
  },
});

async function load() {
  const bytes = await view.readAll();
  if (changed.size) return; // edited meanwhile
  rows = new TextDecoder()
    .decode(bytes)
    .trimEnd()
    .split('\n')
    .map((line) => line.split(','));
  table.replaceChildren(
    ...rows.map((cells, row) => {
      const line = document.createElement('tr');
      line.append(
        ...cells.map((cell, column) => {
          const input = document.createElement('input');
          input.value = cell;
          input.ariaLabel = `Row ${row + 1}, column ${column + 1}`;
          input.oninput = () => edit(row, column, input.value);
          const box = document.createElement('td');
          box.append(input);
          return box;
        }),
      );
      return line;
    }),
  );
  await controls();
}

function edit(row, column, value) {
  rows[row][column] = value;
  changed.add(`${row},${column}`);
  void controls();
}

const controls = () =>
  view.controls({
    buttons: view.offers('clio/file/propose')
      ? [{ id: 'offer', label: 'Save the table', icon: 'check', disabled: !changed.size }]
      : [],
    facts: [{ text: changed.size ? `${changed.size} changed` : 'No changes' }],
    unsaved: changed.size > 0,
  });

async function offer() {
  const count = changed.size;
  const bytes = new TextEncoder().encode(rows.map((cells) => cells.join(',')).join('\n') + '\n');
  said.textContent = 'Offered.';
  try {
    const { state, files, message } = await view.propose(
      [{ bytes: bytes.buffer }],
      `${count} ${count === 1 ? 'cell' : 'cells'} changed`,
    );
    said.textContent = [state, ...files.map((file) => file.name), message].join(' ').trim();
    if (state === ProposalState.saved) {
      changed = new Set();
      await load();
    }
  } catch (error) {
    said.textContent = `${error.reason}: ${error.message}`;
  }
}

try {
  await load();
} catch (error) {
  said.textContent = error.message;
}
view.ready();
