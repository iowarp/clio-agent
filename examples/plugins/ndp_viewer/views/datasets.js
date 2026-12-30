// The page asks the plugin's data function. It has no address of the endpoint and no token.
const waiting = new Map();
let last = 0;

function ask(method, params) {
  last += 1;
  parent.postMessage({ jsonrpc: '2.0', id: last, method, params }, '*');
  return new Promise((done) => waiting.set(last, done));
}

addEventListener('message', ({ source, data }) => {
  if (source !== parent) return;
  waiting.get(data?.id)?.(data);
  waiting.delete(data?.id);
});

function row({ title, about, files }) {
  const item = document.createElement('li');
  const name = document.createElement('strong');
  name.textContent = title;
  const text = document.createElement('p');
  text.textContent = about ? `${about.slice(0, 300)} (${files} files)` : `${files} files`;
  item.append(name, text);
  return item;
}

async function show(text) {
  const says = document.querySelector('#says');
  says.textContent = 'Searching';
  const { result, error } = await ask('clio/data', { name: 'datasets', args: { text } });
  says.textContent = error ? error.message : `${result.value.datasets.length} datasets`;
  document.querySelector('#datasets').replaceChildren(...(error ? [] : result.value.datasets).map(row));
}

await ask('ui/initialize', { protocolVersion: '1' });
parent.postMessage({ jsonrpc: '2.0', method: 'ui/notifications/initialized' }, '*');
document.querySelector('#search').addEventListener('submit', (event) => {
  event.preventDefault();
  void show(new FormData(event.target).get('text'));
});
await show('');
