import { connect } from './@clio/view-kit.js';

const SHOWN = 500;
const [status, head, body] = ['status', 'head', 'rows'].map((id) => document.getElementById(id));
let columns = [];
let rows = [];
let sort = {};

const view = await connect({
  fileChanged: () => load(),
  control: ({ id }) => {
    if (id === 'order') sortBy(undefined);
  },
  // Add to message sends the row's number as its locator; a link to it comes back here.
  focus: (locator) => pick(Number(locator.replace('row:', ''))),
});
sort = view.context.memory ?? {};

/** The rows of a CSV text. A quoted cell may hold commas, line ends and doubled quotes. */
function parse(text) {
  const cells = /(?:"((?:[^"]|"")*)"|([^",\r\n][^,\r\n]*|))(,|\r?\n|$)/gy;
  const table = [];
  for (let row = []; cells.lastIndex < text.length || row.length; ) {
    const cell = cells.exec(text);
    if (!cell) throw new Error('a quote is not closed');
    row.push(cell[1]?.replaceAll('""', '"') ?? cell[2]);
    if (cell[3] === ',') continue;
    table.push(row);
    row = [];
  }
  return table;
}

const make = (tag, props) => Object.assign(document.createElement(tag), props);

function sortBy(column) {
  sort = column === undefined ? {} : { column, down: sort.column === column && !sort.down };
  view.remember(sort);
  draw();
}

function pick(number) {
  const row = rows.find((each) => each.number === number);
  if (!row) return false;
  for (const line of body.children) line.ariaSelected = String(line.dataset.row === `${number}`);
  body.querySelector(`[data-row="${number}"]`)?.scrollIntoView({ block: 'nearest' });
  view.selection({
    label: `Row ${number}`,
    locator: `row:${number}`,
    text: columns.map((name, at) => `${name}: ${row.cells[at] ?? ''}`).join('\n'),
  });
  return true;
}

function draw() {
  const at = columns.indexOf(sort.column);
  const order = new Intl.Collator(view.context.locale, { numeric: true });
  const sorted = [...rows];
  if (at >= 0) sorted.sort((a, b) => order.compare(a.cells[at] ?? '', b.cells[at] ?? ''));
  if (sort.down) sorted.reverse();
  const titles = make('tr', {});
  titles.append(
    ...columns.map((name) => {
      const cell = make('th', { scope: 'col' });
      if (name === sort.column) cell.ariaSort = sort.down ? 'descending' : 'ascending';
      const arrow = name !== sort.column ? '' : sort.down ? ' ↓' : ' ↑';
      cell.append(make('button', { textContent: name + arrow, onclick: () => sortBy(name) }));
      return cell;
    }),
  );
  head.replaceChildren(titles);
  body.replaceChildren(
    ...sorted.slice(0, SHOWN).map(({ cells, number }) => {
      const line = make('tr', { onclick: () => pick(number) });
      line.dataset.row = number;
      line.append(...cells.map((textContent) => make('td', { textContent })));
      return line;
    }),
  );
  const size = `${rows.length} rows, ${columns.length} columns`;
  status.textContent = rows.length > SHOWN ? `The first ${SHOWN} of ${rows.length} rows` : '';
  view.controls({
    facts: [{ text: size }],
    buttons: [{ id: 'order', label: 'File order', icon: 'undo', disabled: at < 0 }],
  });
  // What the agent reads when it looks at the file with the person.
  view.state([
    `${view.file.name}: ${size}`,
    `Columns: ${columns.join(', ')}`.slice(0, 600),
    at < 0 ? 'In the order of the file' : `Sorted by ${sort.column}`,
  ]);
}

async function load() {
  const text = new TextDecoder().decode(await view.readAll());
  try {
    const [names = [], ...table] = parse(text);
    columns = names;
    rows = table.map((cells, index) => ({ cells, number: index + 1 }));
  } catch (error) {
    // CLIO opens the next viewer that fits, and says why.
    await view.unsupported(`This is not a CSV file: ${error.message}.`);
    return;
  }
  draw();
  view.ready();
}

await load();
