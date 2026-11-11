// Pointy's 3D kit: good-looking building blocks for the pages the model builds (import * as kit from "pointy").
// A small model writes plain grey spheres; with these it gets a glowing sun, textured planets, stars and bloom.
// Every page has one shared stage, and every function adds to it, so each step of a live build can add its own
// part. Textures are painted on a canvas from noise: no files, no internet.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

export { THREE };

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
  const controls = new OrbitControls(cam, renderer.domElement);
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
  return (window.stage = { scene, camera: cam, renderer, controls, updates, space });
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
  onFrame((dt) => { mesh.rotation.y += dt * 0.05; });
  return mesh;
}

export function orbit(distance, center = [0, 0, 0]) {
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
  object.add(sprite);
  return sprite;
}

export function sphere({ look = 'rocky', color, radius = 2, position = [0, 0, 0], spin = 0.2 } = {}) {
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
  moons = 0, around = null, showOrbit = true, showLabel = true } = {}) {
  const pivot = new THREE.Group();
  if (around) around.add(pivot); else S().scene.add(pivot);
  pivot.rotation.y = Math.random() * Math.PI * 2;
  const body = sphere({ look, color, radius, position: [distance, 0, 0], spin: 0.4 });
  S().scene.remove(body);
  body.rotation.z = tilt;
  pivot.add(body);
  if (showOrbit && !around) orbit(distance);
  if (hasRings) rings(body, radius, color);
  if (name && showLabel) label(body, name);
  for (let i = 0; i < moons; i++) {
    planet({ look: 'moon', radius: radius * 0.27, distance: radius * (2.4 + i * 0.9), speed: 4 + i, around: body,
      showOrbit: false, showLabel: false });
  }
  onFrame((dt) => { pivot.rotation.y += dt * speed * 0.12 * (around ? 1 : 30 / Math.max(distance, 8)) ** (around ? 1 : 0.5); });
  return body;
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
