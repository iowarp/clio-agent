import { connect, themeValue } from './@clio/view-kit.js';

const canvas = document.getElementById('plot');
const readout = document.getElementById('readout');
let heights = new Float32Array();
let backwards = false;
let loaded = 0;

const view = await connect({
  control: async ({ id }) => {
    if (id === 'guide') await view.link('https://example.org/reading-a-track');
    if (id === 'reference') await compare();
    if (id === 'marks') await view.open({ kind: 'file', path: view.companions[0].name });
    if (id === 'ask') await view.draft(`What stands out in ${view.file.name}?`);
    if (id !== 'turn') return;
    backwards = !backwards;
    await load();
  },
  fileChanged: () => load(),
  context: draw,
  export: () => ({
    name: `${view.file.name}.csv`,
    mimeType: 'text/csv',
    bytes: new TextEncoder().encode(`height\n${[...heights].join('\n')}\n`).buffer,
  }),
});

/** Asks a host the plugin does not declare, which is the person's to allow. */
async function compare() {
  const answer = await fetch('https://reference.example.net/line').catch(() => undefined);
  readout.textContent = answer?.ok ? 'Compared.' : 'The reference could not be reached.';
}

/** The first value and the last by themselves, then all of it: three ranges of one version. */
async function read() {
  const first = await view.read(0, 4);
  const last = await view.read(first.size - 4, 4, { version: first.version });
  const all = await view.readAll({ version: first.version });
  loaded = first.bytes.byteLength + last.bytes.byteLength + all.byteLength;
  return all;
}

async function load() {
  const bytes = backwards ? (await view.data('reversed')).bytes : await read();
  heights = new Float32Array(bytes);
  draw();
  const range = `${Math.min(...heights)} to ${Math.max(...heights)} m`;
  readout.textContent =
    `${heights.length} points, ${range}, ${backwards ? 'end to start' : 'start to end'}` +
    (view.companions.length ? `, with ${view.companions[0].name}` : '');
  await view.controls({
    buttons: [{ id: 'turn', label: 'Turn around', icon: 'arrow-right', pressed: backwards }],
    menu: [
      { id: 'reference', label: 'Compare with the reference', icon: 'link' },
      { id: 'marks', label: 'Open the marks', disabled: !view.companions.length },
      { id: 'ask', label: 'Ask about this track', icon: 'text' },
      { id: 'guide', label: 'How to read a track', icon: 'info' },
    ],
    facts: [{ text: `${heights.length} points` }],
    exports: [{ id: 'csv', label: 'CSV', description: `Read ${loaded} bytes` }],
  });
  await view.state([`Track of ${heights.length} points, ${range}`]);
}

function draw() {
  const { clientWidth: width, clientHeight: height } = canvas;
  if (!width || !heights.length) return;
  const scale = devicePixelRatio;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const paint = canvas.getContext('2d');
  paint.scale(scale, scale);
  const [low, high] = [Math.min(...heights), Math.max(...heights)];
  const at = (value, index) => [
    16 + (index * (width - 32)) / Math.max(1, heights.length - 1),
    height - 16 - ((value - low) * (height - 32)) / (high - low || 1),
  ];
  paint.strokeStyle = themeValue('--color-text-primary');
  paint.lineWidth = 2;
  paint.beginPath();
  heights.forEach((value, index) => paint.lineTo(...at(value, index)));
  paint.stroke();
}

// A click picks the nearest point, which the person can then add to a message.
canvas.addEventListener('click', ({ offsetX }) => {
  const step = (canvas.clientWidth - 32) / Math.max(1, heights.length - 1);
  const index = Math.max(0, Math.min(heights.length - 1, Math.round((offsetX - 16) / step)));
  view.selection({
    label: `Point ${index + 1}`,
    locator: `point:${index + 1}`,
    text: `Point ${index + 1} of the track is ${heights[index]} m high.`,
  });
});
new ResizeObserver(draw).observe(canvas);
try {
  await load();
} catch (error) {
  readout.textContent = error.message;
}
view.ready();
