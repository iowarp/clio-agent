import katex from 'katex'; // the package of npm_requirements, by its name
import { connect } from './@clio/view-kit.js';

const [formula, set] = ['formula', 'set'].map((id) => document.getElementById(id));
const view = await connect();

function show() {
  katex.render(formula.value, set, { displayMode: true, throwOnError: false });
  view.state([`The formula is ${formula.value}`]); // for the agent
}
formula.oninput = show;
show();
view.ready();
