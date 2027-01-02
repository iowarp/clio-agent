import katex from 'katex'; // the npm package, by its name
import 'katex/contrib/mhchem';
import { connect } from './@clio/view-kit.js';

const [formula, set, status, shares] = ['formula', 'set', 'status', 'shares'].map((id) =>
  document.getElementById(id),
);
const view = await connect();

function row([element, share]) {
  const line = document.createElement('tr');
  for (const text of [element, `${(share * 100).toFixed(1)} %`])
    line.append(Object.assign(document.createElement('td'), { textContent: text }));
  return line;
}

async function show() {
  const asked = formula.value.trim();
  if (!asked) return;
  katex.render(`\\ce{${asked}}`, set, { throwOnError: false });
  try {
    // The first time, this waits while CLIO installs the Python package.
    const progress = ({ message }) => (status.textContent = message ?? '');
    const { value } = await view.data('mass', { formula: asked }, { progress });
    if (asked !== formula.value.trim()) return;
    status.textContent = `${value.g_per_mol.toFixed(2)} g/mol`;
    shares.replaceChildren(...Object.entries(value.mass_fraction).map(row));
    view.state([`${asked}: ${status.textContent}`]); // for the agent
  } catch (error) {
    shares.replaceChildren();
    status.textContent = error.message;
  }
}
formula.oninput = show;
show(); // the formula is there at once, and its mass when the data function has answered
view.ready();
