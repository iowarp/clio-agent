import { connect } from './@clio/view-kit.js';

const list = document.getElementById('heights');

const view = await connect({ fileChanged: () => load() });

async function load() {
  const bytes = await view.readAll();
  if (bytes.byteLength % 4) {
    await view.unsupported('The track ends in the middle of a point.');
    return;
  }
  list.replaceChildren(
    ...Array.from(new Float32Array(bytes), (height) =>
      Object.assign(document.createElement('li'), { textContent: `${height} m` }),
    ),
  );
  await view.ready();
}

await load();
