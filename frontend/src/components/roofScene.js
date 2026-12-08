// The real 3D roof (Three.js), loaded only when a 3D view is opened. East is +x, north is -z, up is +y; units are metres.
// What is true here: the sun's position, the panels' entered direction, tilt and count, and the colours of the sun's path.
// The house is an illustration. Nothing is added that could throw a shadow on the panels, because we do not know what is on the real roof.
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import { sunHours, sunPosition } from '../sunPosition';
import { clockOf } from '../shadeWords';

const rad = (d) => (d * Math.PI) / 180;
const dir = (az, el) => new THREE.Vector3(Math.sin(rad(az)) * Math.cos(rad(el)), Math.sin(rad(el)), -Math.cos(rad(az)) * Math.cos(rad(el)));
const HOUSE = { w: 8.4, d: 5.8, h: 3.1 };
const SKY = 9;
const PANEL = { w: 1.13, l: 2.28, t: 0.05 };
const SHARE = (pct) => (pct >= 115 ? '#38bdf8' : pct >= 85 ? '#34d399' : pct >= 55 ? '#f59e0b' : '#ef4444');
const pad = (n) => String(n).padStart(2, '0');
const hhmm = (h) => { const m = Math.round(h * 60); return `${pad(Math.floor(m / 60))}:${pad(m % 60)}`; };

function canvasTexture(w, h, draw) {
  const c = document.createElement('canvas'); c.width = w; c.height = h;
  draw(c.getContext('2d'), w, h);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4;
  return t;
}

// The look: a clean product render that follows the app's light or dark theme.
const LOOK = {
  dark: { wall: '#454c5a', wing: '#383e4a', roof: '#272b33', edge: '#5b6475', glass: '#0b1426', lamp: '#ffcf87', dial: '255,255,255', text: '#c7ced9', frame: '#161b25' },
  light: { wall: '#f4f5f7', wing: '#e3e6eb', roof: '#cfd4dc', edge: '#ffffff', glass: '#34496b', lamp: '#ffd9a0', dial: '40,52,74', text: '#475467', frame: '#2a313f' },
};

// Small, light lettering that stays readable over the model. `pill` puts it on a coloured capsule.
function label(text, colour, size = 0.7, pill) {
  const w = 56 + text.length * 30;
  const map = canvasTexture(w, 88, (g) => {
    g.font = '600 48px Inter, system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
    if (pill) { g.fillStyle = pill; g.beginPath(); g.roundRect(4, 8, w - 8, 72, 36); g.fill(); }
    g.fillStyle = colour; g.fillText(text, w / 2, 46);
  });
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map, depthTest: false, transparent: true, toneMapped: false }));
  s.scale.set((size * w) / 88, size, 1); s.renderOrder = 10;
  return s;
}

// One module's face: near-black glass with fine cell lines, the look of a modern N-type panel.
const cellTexture = () => canvasTexture(256, 512, (g, w, h) => {
  const grad = g.createLinearGradient(0, 0, w, h);
  grad.addColorStop(0, '#16233f'); grad.addColorStop(0.55, '#0a1020'); grad.addColorStop(1, '#14213d');
  g.fillStyle = grad; g.fillRect(0, 0, w, h);
  g.strokeStyle = 'rgba(150,180,230,0.22)'; g.lineWidth = 2;
  for (let i = 1; i < 6; i += 1) { g.beginPath(); g.moveTo((i * w) / 6, 0); g.lineTo((i * w) / 6, h); g.stroke(); }
  for (let j = 1; j < 12; j += 1) { g.lineWidth = j === 6 ? 5 : 1.5; g.beginPath(); g.moveTo(0, (j * h) / 12); g.lineTo(w, (j * h) / 12); g.stroke(); }
});

// The ground is a compass dial that fades out: rings, a tick every 15 degrees, nothing that pretends to be a garden.
const dialTexture = (rgb) => canvasTexture(1024, 1024, (g) => {
  const c = 512; const R = 500;
  const fill = g.createRadialGradient(c, c, 0, c, c, R);
  fill.addColorStop(0, `rgba(${rgb},0.10)`); fill.addColorStop(0.75, `rgba(${rgb},0.05)`); fill.addColorStop(1, `rgba(${rgb},0)`);
  g.fillStyle = fill; g.beginPath(); g.arc(c, c, R, 0, 7); g.fill();
  [0.35, 0.62, 0.9].forEach((k, i) => { g.strokeStyle = `rgba(${rgb},${i === 2 ? 0.35 : 0.12})`; g.lineWidth = i === 2 ? 3 : 2; g.beginPath(); g.arc(c, c, R * k, 0, 7); g.stroke(); });
  for (let a = 0; a < 360; a += 15) {
    const major = a % 90 === 0; const r1 = R * 0.9; const r2 = R * (major ? 0.97 : 0.935);
    g.strokeStyle = `rgba(${rgb},${major ? 0.7 : 0.3})`; g.lineWidth = major ? 5 : 2;
    g.beginPath(); g.moveTo(c + r1 * Math.sin(rad(a)), c - r1 * Math.cos(rad(a))); g.lineTo(c + r2 * Math.sin(rad(a)), c - r2 * Math.cos(rad(a))); g.stroke();
  }
});

const solid = (geometry, material, x, y, z) => {
  const m = new THREE.Mesh(geometry, material);
  m.position.set(x, y, z); m.castShadow = true; m.receiveShadow = true;
  return m;
};
const box = (w, h, d, material, x = 0, y = 0, z = 0) => solid(new THREE.BoxGeometry(w, h, d), material, x, y, z);
const soft = (w, h, d, material, x = 0, y = 0, z = 0, r = 0.08) => solid(new RoundedBoxGeometry(w, h, d, 3, Math.min(r, h / 2.1, w / 2.1, d / 2.1)), material, x, y, z);
const std = (color, roughness = 0.75, metalness = 0) => new THREE.MeshStandardMaterial({ color, roughness, metalness });

function buildHouse({ facing, white }, look) {
  const g = new THREE.Group();
  g.rotation.y = Math.PI - rad(facing);   // square to the panels: local +z is the way they face
  const { w, d, h } = HOUSE;
  const wall = std(look.wall, 0.7); const wing = std(look.wing, 0.7); const edge = std(look.edge, 0.5, 0.2);
  const glass = new THREE.MeshPhysicalMaterial({ color: look.glass, roughness: 0.05, metalness: 0.4, clearcoat: 1, emissive: look.lamp, emissiveIntensity: 0.08 });
  g.add(soft(w, h, d, wall, 0, h / 2, 0, 0.12));
  g.add(soft(w * 0.42, h - 0.5, 0.14, wing, -w * 0.24, (h - 0.5) / 2, d / 2 + 0.02));
  g.add(soft(w - 0.22, 0.06, d - 0.22, std(white ? '#f5f7fa' : look.roof, white ? 0.4 : 0.9), 0, h + 0.02, 0, 0.02));
  [-1, 1].forEach((k) => g.add(soft(w, 0.18, 0.1, edge, 0, h + 0.08, (k * (d - 0.1)) / 2, 0.03), soft(0.1, 0.18, d, edge, (k * (w - 0.1)) / 2, h + 0.08, 0, 0.03)));
  // wide glazing and a slim canopy
  const pane = (pw, ph, x, y, z, turn = 0) => { const k = new THREE.Group(); k.add(soft(pw + 0.08, ph + 0.08, 0.05, edge, 0, 0, 0, 0.02), box(pw, ph, 0.07, glass)); [-1, 1].forEach((m) => k.add(box(0.03, ph, 0.09, edge, (m * pw) / 6, 0, 0))); k.position.set(x, y, z); k.rotation.y = turn; g.add(k); };
  pane(3.1, 1.9, w * 0.2, 1.15, d / 2);
  pane(1.0, 2.1, -w * 0.24, 1.1, d / 2 + 0.1);
  g.add(soft(4.4, 0.12, 0.8, edge, w * 0.2, 2.35, d / 2 + 0.36, 0.04));
  pane(2.4, 0.7, w / 2, 1.9, 0, Math.PI / 2); pane(2.4, 0.7, -w / 2, 1.9, 0, -Math.PI / 2);
  pane(1.6, 0.9, -1.9, 1.8, -d / 2, Math.PI); pane(1.6, 0.9, 1.9, 1.8, -d / 2, Math.PI);
  return g;
}

function buildArray({ facing, tilt, panels, mounting }, look) {
  const g = new THREE.Group();
  const n = Math.min(Math.max(panels || 6, 1), 14);
  const perRow = n > 7 ? Math.ceil(n / 2) : n;
  const rows = Math.ceil(n / perRow);
  const width = perRow * (PANEL.w + 0.04); const depth = rows * (PANEL.l + 0.06);
  const lowEdge = mounting === 'frame' ? 1.1 : mounting === 'flush' ? 0.16 : 0.45;
  const centreY = HOUSE.h + lowEdge + (depth * Math.sin(rad(tilt))) / 2;

  const slope = new THREE.Group();
  slope.position.y = centreY; slope.rotation.x = rad(tilt);
  const face = new THREE.MeshPhysicalMaterial({ map: cellTexture(), roughness: 0.12, metalness: 0.3, clearcoat: 1, clearcoatRoughness: 0.04, emissive: '#2563eb', emissiveIntensity: 0 });
  const rim = new THREE.LineBasicMaterial({ color: '#7dd3fc', transparent: true, opacity: 0, toneMapped: false });
  const frame = std(look.frame, 0.3, 0.85); const steel = std('#9aa4b2', 0.35, 0.8);
  for (let i = 0; i < n; i += 1) {
    const x = ((i % perRow) - (perRow - 1) / 2) * (PANEL.w + 0.04); const z = (Math.floor(i / perRow) - (rows - 1) / 2) * (PANEL.l + 0.06);
    slope.add(soft(PANEL.w, PANEL.t, PANEL.l, frame, x, 0, z, 0.015));
    const glass = new THREE.Mesh(new THREE.PlaneGeometry(PANEL.w - 0.05, PANEL.l - 0.05), face);
    glass.rotation.x = -Math.PI / 2; glass.position.set(x, PANEL.t / 2 + 0.002, z); glass.receiveShadow = true;
    const edgeLine = new THREE.LineSegments(new THREE.EdgesGeometry(glass.geometry), rim);
    edgeLine.rotation.x = -Math.PI / 2; edgeLine.position.set(x, PANEL.t / 2 + 0.008, z);
    slope.add(glass, edgeLine);
  }
  [-depth / 4, depth / 4].forEach((z) => slope.add(box(width + 0.1, 0.05, 0.06, steel, 0, -PANEL.t / 2 - 0.035, z)));
  g.add(slope);
  [-1, 0, 1].forEach((u) => [-1, 1].forEach((v) => {
    const z = (v * depth) / 4;
    const top = centreY - z * Math.sin(rad(tilt)) - 0.08;
    g.add(solid(new THREE.CylinderGeometry(0.035, 0.035, top - HOUSE.h, 10), steel, (u * width) / 2.15, (top + HOUSE.h) / 2, z * Math.cos(rad(tilt))));
  }));
  g.rotation.y = Math.PI - rad(facing);
  return { group: g, face, rim };
}

function buildScene(renderer, config, { small }) {
  const { lat, lon, date, facing, rows = [], lows = [] } = config;
  const scene = new THREE.Scene();
  const dark = config.dark !== false;
  const look = dark ? LOOK.dark : LOOK.light;
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = dark ? 0.45 : 0.55;
  pmrem.dispose();

  const flat = (mesh, y) => { mesh.rotation.x = -Math.PI / 2; mesh.position.y = y; return mesh; };
  const dial = flat(new THREE.Mesh(new THREE.PlaneGeometry((SKY + 1) * 2, (SKY + 1) * 2), new THREE.MeshBasicMaterial({ map: dialTexture(look.dial), transparent: true, depthWrite: false, toneMapped: false })), 0);
  const shade = flat(new THREE.Mesh(new THREE.CircleGeometry(SKY, 72), new THREE.ShadowMaterial({ opacity: dark ? 0.45 : 0.18 })), 0.005);
  shade.receiveShadow = true;
  scene.add(dial, shade, buildHouse(config, look));
  const array = buildArray(config, look);
  scene.add(array.group);

  // The way the panels face: a slim chevron on the dial.
  const chevron = new THREE.Shape();
  chevron.moveTo(0, 1.1); chevron.lineTo(0.75, 0); chevron.lineTo(0.45, 0); chevron.lineTo(0, 0.65); chevron.lineTo(-0.45, 0); chevron.lineTo(-0.75, 0); chevron.closePath();
  const pointer = new THREE.Mesh(new THREE.ShapeGeometry(chevron), new THREE.MeshBasicMaterial({ color: '#a78bfa', side: THREE.DoubleSide, toneMapped: false }));
  pointer.rotation.x = Math.PI / 2; pointer.position.set(0, 0.03, SKY * 0.68);
  const turn = new THREE.Group(); turn.add(pointer); turn.rotation.y = Math.PI - rad(facing);
  scene.add(turn);

  ['N', 'E', 'S', 'W'].forEach((t, i) => {
    if (small && t !== 'N') return;
    const s = label(t, t === 'N' ? '#f87171' : look.text, small ? 2.2 : 0.85);
    s.position.copy(dir(i * 90, 0).multiplyScalar(SKY + (small ? 0.4 : 1.1))).setY(0.3);
    scene.add(s);
  });

  const path = sunHours(lat, lon, date, 0.1).map((t) => { const s = sunPosition(lat, lon, date, t); return { t, p: dir(s.azimuth, Math.max(0, s.elevation)).multiplyScalar(SKY) }; });
  const rowAt = (t) => rows.find((r) => t >= r.hour - 1 && t < r.hour);
  for (let i = 1; i < path.length; i += 1) {
    const a = path[i - 1]; const b = path[i]; const r = rowAt((a.t + b.t) / 2);
    const curve = new THREE.LineCurve3(a.p, b.p);
    const colour = r ? SHARE(r.pctOfModel) : '#fbbf24';
    const thick = small ? 0.14 : r ? 0.065 : 0.025;
    scene.add(new THREE.Mesh(new THREE.TubeGeometry(curve, 1, thick, 8), new THREE.MeshBasicMaterial({ color: colour, toneMapped: false })));
    if (!small && dark) scene.add(new THREE.Mesh(new THREE.TubeGeometry(curve, 1, thick * 3, 8), new THREE.MeshBasicMaterial({ color: colour, transparent: true, opacity: 0.1, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false })));
  }
  if (!small && path.length) {
    [path[0], path[path.length - 1]].forEach((q, i) => {
      const s = label(`${i ? 'sunset' : 'sunrise'} ${hhmm(q.t)}`, look.text, 0.68);
      s.position.copy(q.p).setY(0.9); scene.add(s);
    });
    // Hours that run low on most days: a red curtain under that stretch of the sun's path.
    lows.forEach((w) => {
      const arc = path.filter((q) => q.t >= w.from && q.t <= w.to).map((q) => q.p);
      if (arc.length < 2) return;
      const verts = [];
      const foot = (p) => new THREE.Vector3(p.x, 0, p.z).setLength(SKY);
      for (let i = 1; i < arc.length; i += 1) [arc[i - 1], foot(arc[i - 1]), arc[i], arc[i], foot(arc[i - 1]), foot(arc[i])].forEach((v) => verts.push(v.x, v.y, v.z));
      const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.Float32BufferAttribute(verts, 3));
      scene.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: '#ef4444', transparent: true, opacity: 0.13, side: THREE.DoubleSide, depthWrite: false })));
      const s = label(`low ${clockOf(w.from)}-${clockOf(w.to)}`, '#ffffff', 0.65, 'rgba(220,38,38,0.88)');
      s.position.copy(arc[Math.floor(arc.length / 2)]).add(new THREE.Vector3(0, 0.9, 0)); scene.add(s);
    });
  }

  const hemi = new THREE.HemisphereLight('#dbe8ff', dark ? '#1a1d26' : '#b9bfcc', 1);
  const sunLight = new THREE.DirectionalLight('#ffffff', 2.5);
  sunLight.castShadow = true;
  sunLight.shadow.mapSize.set(small ? 512 : 2048, small ? 512 : 2048);
  Object.assign(sunLight.shadow.camera, { left: -11, right: 11, top: 11, bottom: -11, near: 1, far: 60 });
  sunLight.shadow.bias = -0.0004; sunLight.shadow.normalBias = 0.02; sunLight.shadow.radius = 4;
  const orb = new THREE.Mesh(new THREE.SphereGeometry(small ? 0.9 : 0.34, 32, 16), new THREE.MeshBasicMaterial({ color: '#fff1b8', toneMapped: false }));
  const halo = new THREE.Sprite(new THREE.SpriteMaterial({ map: canvasTexture(128, 128, (g) => { const r = g.createRadialGradient(64, 64, 6, 64, 64, 64); r.addColorStop(0, 'rgba(255,214,102,0.6)'); r.addColorStop(1, 'rgba(255,224,102,0)'); g.fillStyle = r; g.fillRect(0, 0, 128, 128); }), transparent: true, depthWrite: false, blending: dark ? THREE.AdditiveBlending : THREE.NormalBlending, toneMapped: false }));
  halo.scale.setScalar(small ? 4 : 2.1);
  scene.add(hemi, sunLight, orb, halo);

  const setHour = (hour) => {
    const s = sunPosition(lat, lon, date, hour);
    const up = s.elevation > 0;
    const v = dir(s.azimuth, Math.max(s.elevation, 0.5));
    const high = Math.max(0, Math.sin(rad(s.elevation)));
    orb.visible = up; halo.visible = up;
    orb.position.copy(v).multiplyScalar(SKY); halo.position.copy(orb.position);
    sunLight.position.copy(v).multiplyScalar(25);
    sunLight.intensity = up ? 1.2 + 2.2 * Math.sqrt(high) : 0;
    sunLight.color.set('#ff9d52').lerp(new THREE.Color('#fff7e8'), Math.min(1, high * 2.2));
    hemi.intensity = up ? 0.5 + 0.6 * high : 0.3;
    // The panels glow blue, glass and edges, the more squarely the sun strikes them.
    const normal = new THREE.Vector3(Math.sin(rad(facing)) * Math.sin(rad(config.tilt)), Math.cos(rad(config.tilt)), -Math.cos(rad(facing)) * Math.sin(rad(config.tilt)));
    const strike = up ? Math.max(0, normal.dot(v)) : 0;
    array.face.emissiveIntensity = 0.22 * strike;
    array.rim.opacity = 0.85 * strike;
  };
  return { scene, setHour };
}

const dispose = (scene) => {
  scene.traverse((o) => {
    o.geometry?.dispose();
    [].concat(o.material || []).forEach((m) => { m.map?.dispose(); m.dispose(); });
  });
  scene.environment?.dispose();
};

function makeRenderer() {
  const r = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  r.shadowMap.enabled = true; r.shadowMap.type = THREE.PCFShadowMap;
  r.toneMapping = THREE.ACESFilmicToneMapping; r.toneMappingExposure = 1.05;
  return r;
}

// How far back the camera must be for the whole sun path to fit this shape of frame.
function fitDistance(camera, aspect, small) {
  const half = Math.tan(rad(camera.fov / 2));
  return Math.max((small ? 9.2 : 10.8) / (half * aspect), (small ? 6.2 : 8.0) / half);
}

// Starting camera: in front of the panels and a little to one side.
function frameCamera(camera, facing, aspect, small) {
  camera.aspect = aspect;
  camera.position.copy(dir(facing + 28, 25).multiplyScalar(fitDistance(camera, aspect, small))).add(new THREE.Vector3(0, 2.5, 0));
  camera.lookAt(0, 2.5, 0);
  camera.updateProjectionMatrix();
}

// The large view. Drag to turn it; the page still scrolls with a vertical swipe.
export function createRoofView(host, config) {
  const renderer = makeRenderer();
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  host.appendChild(renderer.domElement);
  const camera = new THREE.PerspectiveCamera(24, 1.6, 0.5, 200);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableZoom = false; controls.enablePan = false;
  controls.minPolarAngle = rad(25); controls.maxPolarAngle = rad(80);
  controls.target.set(0, 2.5, 0);
  renderer.domElement.style.touchAction = 'pan-y';
  const built = buildScene(renderer, config, { small: false });
  const draw = () => renderer.render(built.scene, camera);
  let framed = false;
  const fit = () => {
    const w = host.clientWidth || 640; const h = host.clientHeight || 400;
    renderer.setSize(w, h);
    if (!framed) { frameCamera(camera, config.facing, w / h, false); controls.update(); framed = true; } else {   // keep the angle you turned it to, move back or in to fit
      camera.aspect = w / h; camera.updateProjectionMatrix();
      camera.position.sub(controls.target).setLength(fitDistance(camera, w / h, false)).add(controls.target); controls.update();
    }
    draw();
  };
  controls.addEventListener('change', draw);
  const watch = new ResizeObserver(fit); watch.observe(host);
  built.setHour(config.hour); fit();
  return {
    setHour(hour) { built.setHour(hour); draw(); },
    destroy() { watch.disconnect(); controls.dispose(); dispose(built.scene); renderer.dispose(); renderer.forceContextLoss(); renderer.domElement.remove(); },
  };
}

// A still picture for a small card. One renderer is shared, so a long list of plants does not open a 3D context each.
let still = null;
export function roofSnapshot(config, width, height) {
  still ||= makeRenderer();
  still.setPixelRatio(2); still.setSize(width, height);
  const camera = new THREE.PerspectiveCamera(24, width / height, 0.5, 200);
  frameCamera(camera, config.facing, width / height, true);
  const built = buildScene(still, config, { small: true });
  built.setHour(config.hour);
  still.render(built.scene, camera);
  const url = still.domElement.toDataURL('image/png');
  dispose(built.scene);
  return url;
}
