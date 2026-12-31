import { connect } from './@clio/view-kit.js';
import { A2uiView } from './@clio/view-kit-a2ui.js';
import {
  StateView,
  ViewKitProvider,
  createElement as h,
  createRoot,
} from './@clio/view-kit-react.js';

const view = await connect();
const root = createRoot(document.getElementById('page'));
const show = (part) => root.render(h(ViewKitProvider, null, part));

// The surface again when a dive is checked; what the person typed in it stays.
view.follow(
  'dives',
  {},
  ({ value }) => {
    show(h(A2uiView, { view, messages: value }));
    view.state([value[1].updateComponents.components[1].text]);
    view.ready();
  },
  (error) => {
    show(h(StateView, { kind: 'error', title: error.message }));
    view.ready();
  },
);
