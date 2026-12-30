import { connect } from './@clio/view-kit.js';

const FEED = 'https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson';
const [status, rows] = ['status', 'rows'].map((id) => document.getElementById(id));

const view = await connect({ control: () => load() });
view.controls({ buttons: [{ id: 'refresh', label: 'Refresh', icon: 'refresh-cw' }] });

function row({ properties: { mag, place } }) {
  const line = document.createElement('tr');
  for (const text of [mag.toFixed(1), place]) {
    line.append(Object.assign(document.createElement('td'), { textContent: text }));
  }
  line.onclick = () => view.selection({ label: place, text: `Magnitude ${mag}, ${place}` });
  return line;
}

async function load() {
  try {
    const answer = await fetch(FEED);
    if (!answer.ok) throw new Error(`The USGS answered ${answer.status}.`);
    const { features } = await answer.json();
    rows.replaceChildren(...features.map(row));
    status.textContent = features.length ? '' : 'No earthquake of 4.5 or more in the last day.';
  } catch (error) {
    status.textContent = `The list could not be read. ${error.message}`;
  }
  view.ready();
}

await load();
