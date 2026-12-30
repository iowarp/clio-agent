// The page asks its data function. It has no address and no key of the service.
const waiting = new Map();
let last = 0;

function ask(method, params) {
  last += 1;
  parent.postMessage({ jsonrpc: '2.0', id: last, method, params }, '*');
  return new Promise((done) => waiting.set(last, done));
}

addEventListener('message', ({ data }) => {
  waiting.get(data?.id)?.(data);
  waiting.delete(data?.id);
});

await ask('ui/initialize', { protocolVersion: '1' });
const { result, error } = await ask('clio/data', { name: 'listing', args: {} });
const rows = error ? [error.message] : result.value.items;
document.querySelector('#shelf').replaceChildren(
  ...rows.map((text) => Object.assign(document.createElement('li'), { textContent: text })),
);
