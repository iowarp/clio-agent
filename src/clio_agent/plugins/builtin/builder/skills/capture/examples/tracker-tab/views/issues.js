import { connect } from './@clio/view-kit.js';

const [status, list] = ['status', 'issues'].map((id) => document.getElementById(id));

const view = await connect({
  control: ({ id }) => 
    id === 'refresh' ? load() : view.draft('Summarize the open issues in the tracker.'),
});

/** A service of its own does not tell CLIO when it changes, so this asks again on Refresh. */
async function load() {
  try {
    const { value } = await view.data('issues');
    list.replaceChildren(
      ...value.map(({ title }) =>
        Object.assign(document.createElement('li'), { textContent: title }),
      ),
    );
    status.textContent = value.length ? '' : 'No open issues.';
  } catch (error) {
    status.textContent = error.message; // such as a key that was not given yet
  }
  view.ready();
}

await view.controls({
  buttons: [
    { id: 'summarize', label: 'Summarize', icon: 'text' },
    { id: 'refresh', label: 'Refresh', icon: 'refresh-cw' },
  ],
});
await load();
