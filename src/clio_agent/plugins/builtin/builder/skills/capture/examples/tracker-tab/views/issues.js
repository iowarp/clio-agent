import { connect } from './@clio/view-kit.js';

const [summary, list] = ['summary', 'issues'].map((id) => document.getElementById(id));

const view = await connect({
  control: ({ id }) => (id === 'refresh' ? load() : summarize()),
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
    summary.textContent = value.length ? '' : 'No open issues.';
  } catch (error) {
    summary.textContent = error.message; // such as a key that was not given yet
  }
  view.ready();
}

async function summarize() {
  summary.textContent = 'Summarizing…';
  try {
    const { content } = await view.callTool('summarize_issues');
    summary.textContent = content[0].text;
  } catch (error) {
    summary.textContent = error.message;
  }
}

await view.controls({
  buttons: [
    { id: 'summarize', label: 'Summarize', icon: 'text' },
    { id: 'refresh', label: 'Refresh', icon: 'refresh-cw' },
  ],
});
await load();
