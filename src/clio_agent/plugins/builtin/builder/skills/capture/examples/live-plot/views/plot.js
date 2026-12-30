import { connect } from './@clio/view-kit.js';

const [status, charts] = ['status', 'charts'].map((id) => document.getElementById(id));
const HEIGHT = 180;
const EDGE = { left: 56, right: 12, top: 10, bottom: 22 };
let series = {};

const view = await connect({
  export: () => ({
    name: 'points.csv',
    mimeType: 'text/csv',
    bytes: new TextEncoder().encode(csv()).buffer,
  }),
  contents: csv,
});

const number = (value) =>
  new Intl.NumberFormat(view.context.locale, { maximumSignificantDigits: 4 }).format(value);

function csv() {
  const quoted = (name) => `"${name.replaceAll('"', '""')}"`;
  const lines = Object.entries(series).flatMap(([name, points]) =>
    points.map(([x, y]) => `${quoted(name)},${x},${y}`),
  );
  return ['series,x,y', ...lines].join('\n');
}

function svg(tag, attributes, text) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

/** The lowest and highest value, apart even when there is one. */
function range(values) {
  const low = values.reduce((a, b) => Math.min(a, b));
  const high = values.reduce((a, b) => Math.max(a, b));
  return low === high ? [low - 1, high + 1] : [low, high];
}

/** One chart for one series: series of different units never share an axis. */
function chart(name, points) {
  const width = Math.max(240, charts.clientWidth);
  const [xs, ys] = [0, 1].map((at) => range(points.map((point) => point[at])));
  const right = width - EDGE.right;
  const bottom = HEIGHT - EDGE.bottom;
  const left = (x) => EDGE.left + ((x - xs[0]) / (xs[1] - xs[0])) * (right - EDGE.left);
  const top = (y) => bottom - ((y - ys[0]) / (ys[1] - ys[0])) * (bottom - EDGE.top);

  const figure = document.createElement('figure');
  const caption = document.createElement('figcaption');
  const title = Object.assign(document.createElement('strong'), { textContent: name });
  const reading = document.createElement('span');
  const plot = svg('svg', { viewBox: `0 0 ${width} ${HEIGHT}`, role: 'img', 'aria-label': name });
  for (const y of ys) {
    plot.append(
      svg('line', { class: 'grid', x1: EDGE.left, x2: right, y1: top(y), y2: top(y) }),
      svg('text', { x: EDGE.left - 6, y: top(y) + 4, 'text-anchor': 'end' }, number(y)),
    );
  }
  plot.append(
    svg('text', { x: EDGE.left, y: HEIGHT - 6 }, number(xs[0])),
    svg('text', { x: right, y: HEIGHT - 6, 'text-anchor': 'end' }, number(xs[1])),
    svg('polyline', {
      class: 'line',
      points: points.map(([x, y]) => `${left(x)},${top(y)}`).join(' '),
    }),
  );
  const dot = svg('circle', { class: 'dot', r: 5 });
  plot.append(dot);

  /** Say the values of a point: the last one, or the one under the pointer. */
  function show([x, y]) {
    dot.setAttribute('cx', left(x));
    dot.setAttribute('cy', top(y));
    reading.textContent = `${number(y)} at ${number(x)}`;
  }
  plot.onpointermove = ({ offsetX }) =>
    show(
      points.reduce((a, b) =>
        Math.abs(left(b[0]) - offsetX) < Math.abs(left(a[0]) - offsetX) ? b : a,
      ),
    );
  plot.onpointerleave = () => show(points.at(-1));
  show(points.at(-1));
  caption.append(title, reading);
  figure.append(caption, plot);
  return figure;
}

function draw() {
  const names = Object.keys(series);
  status.textContent = names.length ? '' : 'Nothing has been plotted yet.';
  charts.replaceChildren(...names.map((name) => chart(name, series[name])));
}

new ResizeObserver(draw).observe(charts);
view.follow(
  'points',
  {},
  ({ value }) => {
    series = value;
    draw();
    const some = Object.keys(series).length > 0;
    view.controls({ exports: some ? [{ id: 'csv', label: 'CSV' }] : [], contents: some });
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
