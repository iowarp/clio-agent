import { connect, drawView } from './@clio/view-kit.js';
import {
  MeshViewportScene,
  edgeColorForTheme,
  parseMeshArtifact,
} from './@clio/view-kit-mesh.js';

const readout = document.getElementById('readout');
let scene;
let mesh;

const view = await connect({
  control: () => {
    scene.frameBounds(mesh.bounds, 'z');
    readout.textContent = 'From the start';
  },
  context: () => scene?.setEdgeColor(edgeColorForTheme()),
  look: (asked) => {
    scene.capture();
    return drawView(document.body, asked);
  },
});

try {
  mesh = await parseMeshArtifact(new Uint8Array(await view.readAll()));
  scene = new MeshViewportScene(document.getElementById('viewport'));
  scene.setMesh(mesh, edgeColorForTheme());
  scene.frameBounds(mesh.bounds, 'z');
  scene.onCameraChange = () => {
    readout.textContent = 'Turned';
  };
  const size = mesh.bounds.max.map((most, axis) => most - mesh.bounds.min[axis]);
  readout.textContent = `${mesh.triangles.length / 3} triangles, ${size.join(' x ')}`;
  view.controls({
    buttons: [{ id: 'reset', label: 'Reset view', icon: 'rotate-ccw' }],
    facts: [{ text: mesh.sourceFormat.toUpperCase() }],
  });
  view.state([`A solid of ${mesh.triangles.length / 3} triangles`]);
} catch (error) {
  readout.textContent = error.message;
}
view.ready();
