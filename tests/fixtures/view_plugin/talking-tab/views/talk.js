import { connect, talkButton } from './@clio/view-kit.js';

const at = (id) => document.getElementById(id);
const say = (id, text) => {
  at(id).textContent = text;
};

const view = await connect({
  context: ({ enlarged }) => showCover(enlarged),
});

/** A tone that starts by itself, as a voice does. Quiet, and over in half a second. */
async function tone() {
  const context = new AudioContext();
  await context.resume();
  const [voice, volume] = [context.createOscillator(), context.createGain()];
  volume.gain.value = 0.05;
  voice.connect(volume).connect(context.destination);
  voice.start();
  voice.stop(context.currentTime + 0.5);
  voice.onended = () => say('sound', 'played');
}

/** A live connection from the page to itself: what an avatar service has at its other end. */
async function live() {
  const [here, there] = [new RTCPeerConnection(), new RTCPeerConnection()];
  here.onicecandidate = ({ candidate }) => candidate && there.addIceCandidate(candidate);
  there.onicecandidate = ({ candidate }) => candidate && here.addIceCandidate(candidate);
  there.ondatachannel = ({ channel }) => {
    channel.onmessage = ({ data }) => say('live', data);
  };
  const channel = here.createDataChannel('face');
  channel.onopen = () => channel.send('open');
  await here.setLocalDescription(await here.createOffer());
  await there.setRemoteDescription(here.localDescription);
  await there.setLocalDescription(await there.createAnswer());
  await here.setRemoteDescription(there.localDescription);
}

/** How loud the microphone is, from the stream a library would send. */
async function hear() {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const context = new AudioContext();
  const meter = context.createAnalyser();
  context.createMediaStreamSource(stream).connect(meter);
  const [track] = stream.getAudioTracks();
  track.addEventListener('ended', () => {
    say('level', 'off');
    void context.close();
  });
  const samples = new Float32Array(meter.fftSize);
  const look = () => {
    if (track.readyState === 'ended') return;
    meter.getFloatTimeDomainData(samples);
    if (samples.some((sample) => Math.abs(sample) > 0.01)) say('level', 'hears you');
    setTimeout(look, 100);
  };
  say('level', 'on');
  look();
}

function showCover(enlarged) {
  say('cover', enlarged ? 'Beside the conversation' : 'Whole view');
}

let quiet;
/** When each piece of the answer came, for the journey that measures it. */
const came = [];
view.followAnswer(
  ({ text, added, thinking, ended }) => {
    if (text) say('says', text);
    say('thinks', thinking);
    if (added) came.push({ at: Date.now(), length: text.length });
    document.body.dataset.came = JSON.stringify(came);
    document.body.dataset.ended = String(ended);
    // The mouth moves while words come. A real one speaks `added`.
    at('face').dataset.talks = String(Boolean(added) && !ended);
    clearTimeout(quiet);
    quiet = setTimeout(() => {
      at('face').dataset.talks = 'false';
    }, 400);
  },
  { thinking: true, failed: ({ message }) => say('says', message) },
);

at('buttons').prepend(
  talkButton(view, {
    start: () => say('heard', 'listening'),
    heard: (outcome) => say('heard', outcome),
    failed: (message) => say('heard', message),
  }),
);
at('cover').addEventListener('click', () => view.enlarge(!view.context.enlarged));
at('hear').addEventListener('click', () =>
  hear().catch(({ name }) => say('level', name)),
);
showCover(view.context.enlarged);
view.ready();
tone().catch(({ name }) => say('sound', name));
live().catch(({ name }) => say('live', name));
