import { connect } from './@clio/view-kit.js';

// Another number each time the page loads: a frame that moved in CLIO would show a new one.
document.getElementById('loaded').textContent = `Opened as ${crypto.randomUUID().slice(0, 8)}`;
const view = await connect();
await view.ready();
