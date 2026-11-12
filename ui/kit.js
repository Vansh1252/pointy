// Pointy's 3D kit: good-looking building blocks for the pages the model builds (import * as kit from "pointy").
// A small model writes plain grey spheres; with these it gets a glowing sun, textured planets, stars and bloom.
// Every page has one shared stage, and every function adds to it, so each step of a live build can add its own
// part. Textures are painted on a canvas from noise: no files, no internet.
import * as THREE from 'three';
import { OrbitControls as Orbit } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { mergeVertices } from 'three/addons/utils/BufferGeometryUtils.js';

export { THREE };

// Models reach for OrbitControls (often with the wrong arguments); the stage already has drag-to-rotate, so
// `new kit.OrbitControls(...)` hands back the stage's own controls, and any settings they make apply to those.
export function OrbitControls() { return S().controls; }

export function resetView() {  // the camera back where the stage started
  const st = S();
  st.camera.position.copy(st.home);
  st.controls.target.set(0, 0, 0);
}

const BACKDROPS = { space: '#02030a', white: '#ffffff', light: '#f2f0eb', dark: '#0f1014' };

// ---------- the stage: full screen, lit, with bloom and drag-to-rotate ----------
export function stage({ background = 'space', camera = [0, 45, 120], bloom } = {}) {
  if (window.stage) return window.stage;
  const space = background === 'space' || background === 'dark';
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setSize(innerWidth, innerHeight);
  // filmic light for space (the sun glows); plain colours on light backdrops, so "white" stays white
  renderer.toneMapping = space ? THREE.ACESFilmicToneMapping : THREE.NoToneMapping;
  Object.assign(renderer.domElement.style, { position: 'fixed', inset: '0', zIndex: '0' });
  document.body.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(BACKDROPS[background] || background);
  const cam = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, 0.1, 6000);
  cam.position.set(...camera);
  const controls = new Orbit(cam, renderer.domElement);
  controls.enableDamping = true;
  scene.add(new THREE.AmbientLight(0xffffff, space ? 0.12 : 0.7));  // night sides stay just visible
  if (!space) {
    const key = new THREE.DirectionalLight(0xffffff, 1.8);
    key.position.set(5, 10, 7);
    scene.add(key);
  }

  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, cam));
  const glow = bloom ?? (space ? 1.0 : 0);  // glow only on dark backdrops: on white it washes everything out
  if (glow) composer.addPass(new UnrealBloomPass(new THREE.Vector2(innerWidth, innerHeight), glow, 0.55, 0.85));
  composer.addPass(new OutputPass());

  const updates = window.updates = window.updates || [];
  let last = performance.now();
  renderer.setAnimationLoop(() => {
    const now = performance.now(), dt = Math.min((now - last) / 1000, 0.1);
    last = now;
    for (const f of updates) {
      try { f(dt, now / 1000); } catch (e) { console.error(e); }
    }
    controls.update();
    composer.render();
  });
  addEventListener('resize', () => {
    cam.aspect = innerWidth / innerHeight;
    cam.updateProjectionMatrix();
    renderer.setSize(innerWidth, innerHeight);
    composer.setSize(innerWidth, innerHeight);
  });
  window.scene = scene;
  window.camera = cam;
  window.renderer = renderer;
  return (window.stage = { scene, camera: cam, renderer, controls, updates, space, home: cam.position.clone() });
}

const S = () => window.stage || stage();
export const onFrame = (fn) => S().updates.push(fn);

// ---------- noise, for painting textures ----------
function hash(x, y, seed) {
  let h = Math.imul(x, 374761393) + Math.imul(y, 668265263) + Math.imul(seed, 1442695041);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967295;
}

// Smooth noise that wraps left to right (so a sphere has no seam), summed over octaves: 0..1.
function fbm(u, v, seed, scale = 4, octaves = 5) {
  let sum = 0, amp = 0.5, norm = 0;
  for (let o = 0; o < octaves; o++) {
    const px = Math.round(scale * 2 * 2 ** o), py = scale * 2 ** o;
    const x = u * px, y = v * py, xi = Math.floor(x), yi = Math.floor(y), fx = x - xi, fy = y - yi;
    const sx = fx * fx * (3 - 2 * fx), sy = fy * fy * (3 - 2 * fy), s = seed + o * 101;
    const a = hash(xi % px, yi, s), b = hash((xi + 1) % px, yi, s);
    const c = hash(xi % px, yi + 1, s), d = hash((xi + 1) % px, yi + 1, s);
    sum += amp * ((a + (b - a) * sx) * (1 - sy) + (c + (d - c) * sx) * sy);
    norm += amp;
    amp *= 0.5;
  }
  return sum / norm;
}

function paint(w, h, pixel) {  // a canvas texture, coloured by pixel(u, v) -> [r, g, b, a?] in 0..1
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d'), img = ctx.createImageData(w, h);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const c = pixel(x / w, y / h), i = (y * w + x) * 4;
      img.data[i] = c[0] * 255;
      img.data[i + 1] = c[1] * 255;
      img.data[i + 2] = c[2] * 255;
      img.data[i + 3] = (c[3] ?? 1) * 255;
    }
  }
  ctx.putImageData(img, 0, 0);
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 4;
  return tex;
}

const rgb = (c) => { const k = new THREE.Color(c); return [k.r, k.g, k.b]; };
const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
const clamp = (t) => Math.max(0, Math.min(1, t));
let seeds = 1;

// What each kind of world looks like, as a colour at (u, v) on its surface.
const LOOKS = {
  earth: (seed) => (u, v) => {
    const n = fbm(u, v, seed, 3, 6), lat = Math.abs(v - 0.5) * 2;
    if (lat > 0.86 - n * 0.12) return [0.93, 0.95, 0.98];  // ice caps
    if (n < 0.5) return mix([0.02, 0.09, 0.28], [0.08, 0.32, 0.6], clamp(n / 0.5) ** 2);  // ocean, shallower near land
    const land = clamp((n - 0.5) / 0.25);
    return mix(mix([0.16, 0.42, 0.14], [0.55, 0.47, 0.28], land), [0.85, 0.8, 0.65], clamp(lat - 0.55));
  },
  gas: (seed, base) => (u, v) => {
    const c = rgb(base || '#d8a86a'), t = fbm(u, v, seed, 2, 4);
    const band = 0.5 + 0.5 * Math.sin(v * Math.PI * 14 + t * 5);
    return mix(mix(c, [1, 0.96, 0.88], 0.45), mix(c, [0.3, 0.18, 0.1], 0.35), band);
  },
  rocky: (seed, base) => (u, v) => {
    const c = rgb(base || '#9a7b5f'), n = fbm(u, v, seed, 5, 6), crater = fbm(u, v, seed + 7, 9, 2);
    const pit = crater > 0.72 ? 0.65 : crater > 0.68 ? 1.15 : 1;  // dark floors with bright rims
    return mix(c, [0.15, 0.13, 0.12], 0.55 - n * 0.7).map((x) => clamp(x * pit));
  },
  moon: (seed) => LOOKS.rocky(seed, '#b9b6b0'),
  ice: (seed, base) => (u, v) => {
    const c = rgb(base || '#9fd3e6'), n = fbm(u, v, seed, 3, 5), streak = 0.5 + 0.5 * Math.sin((v + n * 0.3) * 40);
    return mix(c, [0.95, 0.98, 1], n * 0.6 + streak * 0.15);
  },
  lava: (seed) => (u, v) => {
    const n = fbm(u, v, seed, 4, 6), crack = 1 - Math.abs(n - 0.5) * 14;
    return crack > 0 ? mix([0.25, 0.04, 0.02], [1, 0.55, 0.1], crack) : [0.08, 0.05, 0.05];
  },
};

function material(look, color, seed) {
  const paintIt = (LOOKS[look] || LOOKS.rocky)(seed, color);
  const map = paint(512, 256, paintIt);
  return new THREE.MeshStandardMaterial({ map, roughness: look === 'gas' ? 0.75 : 0.95, metalness: 0,
    emissive: look === 'lava' ? 0xff4400 : 0x000000, emissiveIntensity: look === 'lava' ? 0.35 : 0 });
}

function glowTexture(color) {
  const c = new THREE.Color(color);
  return paint(128, 128, (u, v) => {
    const d = Math.hypot(u - 0.5, v - 0.5) * 2, a = clamp(1 - d) ** 2.2;
    return [c.r, c.g, c.b, a];
  });
}

// ---------- the pieces ----------
export function stars(count = 5000) {
  const pos = new Float32Array(count * 3), col = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    const r = 1800 + Math.random() * 1600, th = Math.random() * Math.PI * 2, ph = Math.acos(2 * Math.random() - 1);
    pos.set([r * Math.sin(ph) * Math.cos(th), r * Math.cos(ph), r * Math.sin(ph) * Math.sin(th)], i * 3);
    const warm = Math.random();
    col.set(warm < 0.15 ? [1, 0.85, 0.7] : warm < 0.3 ? [0.75, 0.85, 1] : [1, 1, 1], i * 3);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.BufferAttribute(col, 3));
  const points = new THREE.Points(g, new THREE.PointsMaterial({ size: 1.6, sizeAttenuation: false, vertexColors: true }));
  S().scene.add(points);
  return points;
}

export function sun({ radius = 8, color = '#ffb03b', position = [0, 0, 0], light = 4.5 } = {}) {
  const seed = seeds++;
  const map = paint(512, 256, (u, v) => {
    const n = fbm(u, v, seed, 6, 6);
    return mix([1, 0.45, 0.05], [1, 0.95, 0.75], n * n * 1.6);
  });
  const mesh = new THREE.Mesh(new THREE.SphereGeometry(radius, 64, 64),
    new THREE.MeshBasicMaterial({ map, color: new THREE.Color(1.5, 1.35, 1.15) }));  // brighter than white: it blooms
  mesh.position.set(...position);
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(color), blending: THREE.AdditiveBlending,
    depthWrite: false, transparent: true }));
  glow.scale.setScalar(radius * 6);
  mesh.add(glow);
  mesh.add(new THREE.PointLight(color, light, 0, 0));  // no fall-off: far planets are lit too
  S().scene.add(mesh);
  const entry = { at: mesh.position, radius, mesh };
  (S().suns ||= []).push(entry);
  clearOfCentre(entry);
  if (S().daylight) { S().scene.remove(S().daylight); S().daylight = null; }  // the sun lights things now
  onFrame((dt) => { mesh.rotation.y += dt * 0.05; });
  return mesh;
}

export function orbit(distance, center = [0, 0, 0]) {
  if (!(distance >= 1)) return new THREE.Group();  // an orbit of nothing: draw nothing
  const drawn = (S().orbits ||= []);
  if (drawn.some((d) => Math.abs(d - distance) < distance * 0.12)) return new THREE.Group();  // that path is drawn
  drawn.push(distance);
  const st = S(), far = distance * 1.5;  // an orbit wider than the view: step the camera back (unless it was moved)
  if (far > st.home.length() && st.camera.position.distanceTo(st.home) < 0.01) {
    st.home.setLength(far);
    st.camera.position.copy(st.home);
  }
  const pts = [];
  for (let i = 0; i <= 256; i++) {
    const a = (i / 256) * Math.PI * 2;
    pts.push(new THREE.Vector3(Math.cos(a) * distance, 0, Math.sin(a) * distance));
  }
  const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({
    color: S().space ? 0xffffff : 0x000000, transparent: true, opacity: S().space ? 0.14 : 0.18 }));
  line.position.set(...center);
  S().scene.add(line);
  return line;
}

export function label(object, text) {
  const had = object.children.find((o) => o.isSprite && o.userData.label);
  if (had) return had;  // planet() already named it
  const canvas = document.createElement('canvas'), ctx = canvas.getContext('2d');
  ctx.font = '600 44px Segoe UI, sans-serif';
  canvas.width = Math.ceil(ctx.measureText(text).width) + 24;
  canvas.height = 64;
  ctx.font = '600 44px Segoe UI, sans-serif';
  ctx.fillStyle = S().space ? 'rgba(255,255,255,.85)' : 'rgba(20,20,20,.85)';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, 12, 34);
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false, transparent: true, sizeAttenuation: false }));
  sprite.scale.set(0.035 * canvas.width / canvas.height, 0.035, 1);
  object.geometry?.computeBoundingSphere();
  sprite.position.y = (object.geometry?.boundingSphere?.radius || 1) * 1.6;
  sprite.userData.label = true;
  object.add(sprite);
  return sprite;
}

// A world in the middle with a sun on top of it (a small model's mix-up): the sun moves far off to the side, where
// it lights the world like real sunlight.
function clearOfCentre(sn) {
  const c = S().centre;
  if (c && sn.at.length() < c.radius + sn.radius * 3) {
    sn.at.set(-260, 70, 180);
    sn.radius = Math.min(sn.radius, 10);
    sn.mesh.children.filter((o) => o.isPointLight).forEach((l) => { l.color.set(0xfff4e6); l.intensity = 3; });  // white daylight
  }
}

function daylight() {
  const st = S();
  if (st.daylight || !st.space || (st.suns || []).length) return;
  st.daylight = new THREE.DirectionalLight(0xfff4e6, 2.4);
  st.daylight.position.set(-60, 25, 40);
  st.scene.add(st.daylight);
}

// Thin see-through shells a model may put round a world: never a solid ball that hides it.
const SHELLS = { atmosphere: '#8ec5ff', air: '#8ec5ff', clouds: '#ffffff', glass: '#cfe8ff', glow: '#9fd0ff', haze: '#8ec5ff' };

export function sphere({ look = 'rocky', color, radius = 2, position = [0, 0, 0], spin = 0.2 } = {}) {
  daylight();
  if (SHELLS[look]) {
    const shell = new THREE.Mesh(new THREE.SphereGeometry(radius, 64, 64), new THREE.MeshBasicMaterial({
      color: look === 'atmosphere' || look === 'air' ? SHELLS[look] : (color || SHELLS[look]), transparent: true,
      opacity: 0.12, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.BackSide }));
    shell.position.set(...position);
    S().scene.add(shell);
    return shell;
  }
  const mesh = new THREE.Mesh(new THREE.SphereGeometry(radius, 64, 64), material(look, color, seeds++));
  mesh.position.set(...position);
  S().scene.add(mesh);
  if (look === 'earth') {  // clouds, a little above the ground
    const seed = seeds++;
    const clouds = new THREE.Mesh(new THREE.SphereGeometry(radius * 1.02, 64, 64), new THREE.MeshStandardMaterial({
      map: paint(512, 256, (u, v) => [1, 1, 1, clamp((fbm(u, v, seed, 4, 5) - 0.55) * 4) * 0.9]),
      transparent: true, depthWrite: false }));
    mesh.add(clouds);
    onFrame((dt) => { clouds.rotation.y += dt * 0.02; });
  }
  if (spin) onFrame((dt) => { mesh.rotation.y += dt * spin; });
  return mesh;
}

function rings(planet, radius, color) {
  const inner = radius * 1.4, outer = radius * 2.4, geo = new THREE.RingGeometry(inner, outer, 128, 1);
  const pos = geo.attributes.position, uv = geo.attributes.uv;
  for (let i = 0; i < pos.count; i++) {  // u runs from the inner edge to the outer one, for the banded texture
    uv.setXY(i, (Math.hypot(pos.getX(i), pos.getY(i)) - inner) / (outer - inner), 0.5);
  }
  const c = rgb(color || '#d9c7a0'), seed = seeds++;
  const map = paint(256, 4, (u) => [...c, clamp(0.45 + fbm(u, 0.5, seed, 12, 3) * 0.7) * (u < 0.05 || u > 0.95 ? 0.3 : 1)]);
  const ring = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ map, side: THREE.DoubleSide, transparent: true, depthWrite: false }));
  ring.rotation.x = -Math.PI / 2 + 0.55;  // opened up a little, so the rings read from the usual camera angle
  planet.add(ring);
  return ring;
}

// A world on its orbit round `around` (the sun, by default at the centre), spinning as it goes.
export function planet({ name, look = 'rocky', color, radius = 2, distance = 20, speed = 1, tilt = 0.2, rings: hasRings = false,
  moons = 0, around = null, parent, showOrbit = true, showLabel = true } = {}) {
  // Small models repeat themselves ("Step: Labels" makes every planet again): one world per name.
  const named = (S().named ||= new Map()), key0 = (name || '').toLowerCase();
  if (key0 && !around && named.has(key0)) return named.get(key0);
  const host = typeof parent === 'string' && named.get(parent.toLowerCase());
  if (host && !around) {  // { name: "Moon", parent: "Earth" }: round that world, not round the sun
    around = host;
    distance = Math.max(distance, host.geometry.parameters.radius * 2.4);
  }
  // a far world at its real size is a dot smaller than a pixel, and only its name shows
  if (!around && distance >= 1) radius = Math.max(radius, distance * 0.012);
  const c = S().centre;
  if (c && !around && distance >= 1) {  // with a world in the middle, another small world is one of its moons
    const key = (name || look).toLowerCase();
    if (c.moons.has(key) || (look === 'moon' && c.moons.size && !name)) return c.body;  // that moon is already there
    if (look === 'moon' || radius < c.radius * 0.5) {
      c.moons.add(key);
      distance = Math.max(distance, c.radius * 2.4);
      around = c.pivot;
    }
  }
  const pivot = new THREE.Group();
  if (around) around.add(pivot); else S().scene.add(pivot);
  pivot.rotation.y = Math.random() * Math.PI * 2;
  const body = sphere({ look, color, radius, position: [distance, 0, 0], spin: 0.4 });
  S().scene.remove(body);
  body.rotation.z = tilt;
  pivot.add(body);
  const centre = distance < 1 && !around;  // a world on its own, in the middle (the Earth and its moon)
  if (centre) {
    S().centre = { pivot, body: null, radius, moons: new Set() };
    (S().suns || []).forEach(clearOfCentre);
  }
  if (showOrbit && !around && !centre) orbit(distance);
  if (hasRings) rings(body, radius, color);
  if (name && showLabel) label(body, name);
  if (centre) S().centre.body = body;
  if (key0 && !around) named.set(key0, body);
  const moonList = Array.isArray(moons) ? moons : Array.from({ length: moons }, () => '');  // moons: 1, or ["Moon"]
  if (centre) moonList.forEach((m) => S().centre.moons.add((m || 'moon').toLowerCase()));
  moonList.forEach((moonName, i) => {
    const d = radius * (2.4 + i * 0.9);
    planet({ name: moonName || undefined, look: 'moon', radius: radius * 0.27, distance: d, speed: 4 + i,
      around: centre ? pivot : body, showOrbit: false, showLabel: !!moonName });
    if (centre && showOrbit) pivot.add(orbit(d));  // its path round the world, turning with it
  });
  onFrame((dt) => { pivot.rotation.y += dt * speed * 0.12 * (around ? 1 : 30 / Math.max(distance, 8)) ** (around ? 1 : 0.5); });
  return body;
}

// ---------- spaceships ----------
// Metal looks black with nothing to reflect, so ships get a soft studio reflection of their own (not the planets).
let shipEnv = null;
function reflections() {
  if (!shipEnv) shipEnv = new THREE.PMREMGenerator(S().renderer).fromScene(new RoomEnvironment(), 0.04).texture;
  return shipEnv;
}

function shipLights() {  // a key light and a cool rim light, once: a ship in open space still reads in 3D
  const st = S();
  if (st.shipLights) return;
  st.shipLights = true;
  const key = new THREE.DirectionalLight(0xfff1e0, 2.2);
  key.position.set(30, 40, 25);
  const rim = new THREE.DirectionalLight(0x6fa8ff, 0.9);
  rim.position.set(-30, 10, -40);
  st.scene.add(key, rim);
}

function hullTexture(base, accent, seed) {  // panel lines, grime, and a stripe in the accent colour
  const c = rgb(base), a = rgb(accent);
  return paint(512, 256, (u, v) => {
    const n = fbm(u, v, seed, 8, 4), panel = (u * 24) % 1 < 0.025 || (v * 14) % 1 < 0.03;
    if (v > 0.6 && v < 0.66) return a;
    const shade = 0.82 + n * 0.3 - (panel ? 0.4 : 0) - (fbm(u, v, seed + 3, 3, 3) > 0.62 ? 0.08 : 0);
    return c.map((x) => clamp(x * shade));
  });
}

function wingGeometry(points, depth) {  // a flat outline (x across, y forward) made into a thin bevelled plate
  const shape = new THREE.Shape(points.map(([x, y]) => new THREE.Vector2(x, y)));
  const geo = new THREE.ExtrudeGeometry(shape, { depth, bevelEnabled: true, bevelThickness: 0.06, bevelSize: 0.08, bevelSegments: 2 });
  geo.rotateX(Math.PI / 2);  // forward (y) -> +z, thickness -> down
  geo.translate(0, depth / 2, 0);
  return geo;
}

// A detailed spaceship, nose along +z. fly: "cruise" (hovers and sways where it is), "orbit" (flies round
// `center` at `distance`, banking into the turn) or "still". Its engines glow and flicker.
export function ship({ color = '#aab1bb', accent = '#e8492f', engine = '#4fc3ff', scale = 1, position = [0, 0, 0],
  fly = 'cruise', distance = 30, speed = 1, center = [0, 0, 0] } = {}) {
  const seed = seeds++, env = reflections(), st = S();
  shipLights();
  // small models get some choices wrong; fix the ones that would hide the ship
  const hsl = new THREE.Color(color).getHSL({});
  if (hsl.l < 0.35) color = new THREE.Color().setHSL(hsl.h, hsl.s * 0.6, 0.38);  // a black hull shows no shape
  const at = new THREE.Vector3(...position);
  const sunNear = (st.suns || []).find((sn) => sn.at.distanceTo(at) < sn.radius * 2.5 + 7 * scale);
  if (sunNear && fly !== 'orbit') {  // inside or touching a sun: fly round it instead
    fly = 'orbit';
    center = sunNear.at.toArray();
    distance = Math.max(distance, sunNear.radius * 3.2 + 10 * scale);
  }
  st.ships = st.ships || [];
  while (st.ships.some((p) => p.distanceTo(at) < 16 * scale)) at.x += 18 * scale;  // two ships, side by side
  st.ships.push(at.clone());
  position = at.toArray();
  const metal = (c, extra = {}) => new THREE.MeshStandardMaterial({ color: c, metalness: 0.5, roughness: 0.45, envMap: env,
    envMapIntensity: 0.3, ...extra });
  const ship = new THREE.Group();

  // the hull: a smooth body of revolution from tail to nose, a little flattened
  const profile = [[0, -6.2], [0.9, -6], [1.25, -5], [1.4, -2], [1.32, 1], [1.05, 3], [0.65, 4.8], [0.25, 5.9], [0, 6.4]];
  const hullGeo = new THREE.LatheGeometry(profile.map(([r, y]) => new THREE.Vector2(r, y)), 64);
  hullGeo.rotateX(Math.PI / 2);
  hullGeo.scale(1.15, 0.78, 1);
  ship.add(new THREE.Mesh(hullGeo, metal(0xffffff, { map: hullTexture(color, accent, seed) })));

  // the cockpit: tinted glass with a faint glow from inside
  const glass = new THREE.Mesh(new THREE.SphereGeometry(1, 48, 32), new THREE.MeshPhysicalMaterial({ color: '#7fd8ff',
    metalness: 0, roughness: 0.4, clearcoat: 0.25, clearcoatRoughness: 0.3, envMap: env, envMapIntensity: 0.3,
    emissive: '#0d3a5c', emissiveIntensity: 0.35, specularIntensity: 0.4 }));
  glass.scale.set(0.72, 0.52, 1.7);
  glass.position.set(0, 0.72, 2.4);
  ship.add(glass);

  // swept wings, a tail fin, and blinking navigation lights on the wing tips (red left, green right)
  const wingMat = metal(new THREE.Color(color).multiplyScalar(0.8), { metalness: 0.3, roughness: 0.75 });  // flat plates: no mirror flare
  const wing = wingGeometry([[0.9, 1.6], [6.6, -2.4], [7, -3.7], [0.9, -3.4]], 0.16);
  const lights = [];
  for (const side of [1, -1]) {
    const w = new THREE.Mesh(wing, wingMat);
    w.scale.x = side;
    w.position.y = -0.25;
    ship.add(w);
    const tip = new THREE.Mesh(new THREE.SphereGeometry(0.16, 16, 12),
      new THREE.MeshBasicMaterial({ color: side > 0 ? new THREE.Color(0.3, 2.2, 0.5) : new THREE.Color(2.4, 0.25, 0.2) }));
    tip.position.set(6.95 * side, -0.25, -3.6);
    ship.add(tip);
    lights.push(tip);
    const stripe = new THREE.Mesh(new THREE.BoxGeometry(2.2, 0.2, 0.35), metal(accent));
    stripe.position.set(4.6 * side, -0.24, -2.3);
    stripe.rotation.y = -0.62 * side;
    ship.add(stripe);
  }
  const fin = wingGeometry([[0, -5.9], [0, -3.2], [2.9, -5.3], [2.9, -6.2]], 0.14);
  fin.rotateZ(Math.PI / 2);
  const finMesh = new THREE.Mesh(fin, wingMat);
  finMesh.position.set(0.07, 0.75, 0);
  ship.add(finMesh);

  // two engines with glowing, flickering exhaust, lighting the hull from behind
  const glowMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(engine).multiplyScalar(1.2), transparent: true,
    opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false });
  const flames = [];
  for (const side of [1, -1]) {
    const pod = new THREE.Mesh(new THREE.CylinderGeometry(0.62, 0.74, 3.4, 32), metal('#5d636d'));
    pod.rotation.x = Math.PI / 2;
    pod.position.set(1.95 * side, -0.15, -4.4);
    ship.add(pod);
    const ring = new THREE.Mesh(new THREE.TorusGeometry(0.62, 0.09, 12, 32), metal(accent));
    ring.position.set(1.95 * side, -0.15, -2.75);
    ship.add(ring);
    const flame = new THREE.Mesh(new THREE.ConeGeometry(0.5, 3.2, 24, 1, true), glowMat);
    flame.rotation.x = -Math.PI / 2;
    flame.position.set(1.95 * side, -0.15, -7.7);
    ship.add(flame);
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(engine), blending: THREE.AdditiveBlending,
      depthWrite: false, transparent: true }));
    halo.scale.setScalar(2.2);
    halo.position.set(1.95 * side, -0.15, -6.2);
    ship.add(halo);
    flames.push(flame);
  }
  const exhaust = new THREE.PointLight(engine, 1.5, 12, 0);
  exhaust.position.set(0, 0, -8);
  ship.add(exhaust);

  ship.scale.setScalar(scale);
  ship.position.set(...position);
  S().scene.add(ship);
  const home = ship.position.clone(), yaw = ship.rotation.y;
  let angle = Math.random() * Math.PI * 2;
  onFrame((dt, t) => {
    flames.forEach((f, i) => { f.scale.y = 0.85 + 0.25 * Math.abs(Math.sin(t * 23 + i * 2.1)) + 0.1 * Math.sin(t * 7 + i); });
    lights.forEach((l, i) => { l.visible = (t + i * 0.5) % 1.2 < 0.25; });
    if (fly === 'orbit') {
      angle += dt * speed * 0.25;
      const p = new THREE.Vector3(Math.cos(angle) * distance, Math.sin(angle * 2) * distance * 0.06, Math.sin(angle) * distance);
      p.add(new THREE.Vector3(...center));
      ship.position.copy(p);
      ship.lookAt(p.clone().add(new THREE.Vector3(-Math.sin(angle), 0, Math.cos(angle))));
      ship.rotateZ(-0.4);  // banking into the turn
    } else if (fly === 'cruise') {
      ship.position.y = home.y + Math.sin(t * 0.8) * 0.4 * scale;
      ship.rotation.set(Math.sin(t * 0.5) * 0.05, yaw + Math.sin(t * 0.3) * 0.18, Math.sin(t * 0.6) * 0.14);
    }
  });
  return ship;
}

// A field of irregular rocks in a slowly turning ring round `center` (or scattered round it when ring is false).
export function asteroids({ count = 300, distance = 70, spread = 14, size = 1.2, color = '#8a8178', center = [0, 0, 0],
  ring = true } = {}) {
  const base = new THREE.IcosahedronGeometry(1, 1);
  base.deleteAttribute('normal');
  base.deleteAttribute('uv');
  const geo = mergeVertices(base), pos = geo.attributes.position;
  for (let i = 0; i < pos.count; i++) {  // lumpy, not round
    const k = 0.7 + hash(i, 3, seeds) * 0.6;
    pos.setXYZ(i, pos.getX(i) * k, pos.getY(i) * k, pos.getZ(i) * k);
  }
  geo.computeVertexNormals();
  const rocks = new THREE.InstancedMesh(geo, new THREE.MeshStandardMaterial({ color, roughness: 1, flatShading: true }), count);
  const m = new THREE.Matrix4(), q = new THREE.Quaternion(), e = new THREE.Euler(), s = new THREE.Vector3(), p = new THREE.Vector3();
  for (let i = 0; i < count; i++) {
    const a = Math.random() * Math.PI * 2, r = ring ? distance + (Math.random() - 0.5) * spread : Math.random() * distance;
    p.set(Math.cos(a) * r, (Math.random() - 0.5) * (ring ? spread * 0.25 : distance), Math.sin(a) * r);
    e.set(Math.random() * 6, Math.random() * 6, Math.random() * 6);
    const k = size * (0.3 + Math.random() ** 2 * 1.4);
    s.set(k * (0.7 + Math.random() * 0.6), k * (0.7 + Math.random() * 0.6), k);
    rocks.setMatrixAt(i, m.compose(p, q.setFromEuler(e), s));
  }
  rocks.position.set(...center);
  S().scene.add(rocks);
  onFrame((dt) => { rocks.rotation.y += dt * 0.02; });
  return rocks;
}

// A title in the top-left corner, on a dark (or light) panel.
export function title(text, sub = '') {
  const el = document.createElement('div');
  const dark = S().space;
  Object.assign(el.style, { position: 'fixed', left: '24px', top: '20px', zIndex: '2', padding: '12px 18px', borderRadius: '14px',
    font: '600 22px Segoe UI, sans-serif', color: dark ? '#f5f3ee' : '#1a1a1a',
    background: dark ? 'rgba(10,12,20,.55)' : 'rgba(255,255,255,.75)', backdropFilter: 'blur(8px)' });
  el.textContent = text;
  if (sub) {
    const s = document.createElement('div');
    Object.assign(s.style, { font: '400 13px Segoe UI, sans-serif', opacity: '.7', marginTop: '4px' });
    s.textContent = sub;
    el.append(s);
  }
  document.body.append(el);
  return el;
}
