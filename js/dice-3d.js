/**
 * 3D dice throw (Three.js + cannon-es).
 * Result from physics: top face (d4: top vertex). d100 = percentile + d10.
 * Table rolls share a seed so initial state + fixed 60Hz steps match across clients.
 */
import * as THREE from "three";
import {
  World,
  Body,
  Box,
  Plane,
  Vec3,
  Material,
  ContactMaterial,
  ConvexPolyhedron,
  Sphere,
  SAPBroadphase,
} from "cannon-es";

const MAX_DICE = 16;
const DIE_SCALE = 0.58;
const SETTLE_SPEED = 0.35;
const SETTLE_SPIN = 0.4;
const SETTLE_HOLD_STEPS = 27; // ~450ms at 60Hz — wall-clock independent
const MAX_SIM_STEPS = 330; // ~5.5s at 60Hz
const FADE_MS = 700;
const HOLD_AFTER_MS = 2800;

const COLORS = {
  4: 0xb86a42,
  6: 0x3f6d8c,
  8: 0x4a7c59,
  10: 0x7a5aa3,
  12: 0xb07a2e,
  20: 0xa33c3c,
  100: 0x2f4f6b,
};

function clamp(n, a, b) {
  return Math.max(a, Math.min(b, n));
}

/** Deterministic RNG (mulberry32). */
function mulberry32(seed) {
  let a = seed >>> 0;
  return function rand() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Shared table-roll outcomes from seed (independent of physics faces). */
export function forcedPartsFromSeed(entries, seed) {
  const rng = mulberry32((seed >>> 0) ^ 0x91e10da9);
  const parts = [];
  let slots = 0;
  for (const e of entries || []) {
    const sides = Number(e.sides);
    const cost = sides === 100 ? 2 : 1;
    if (slots + cost > MAX_DICE) break;
    slots += cost;
    if (sides === 100) {
      const tens = Math.floor(rng() * 10) * 10;
      const units = Math.floor(rng() * 10);
      parts.push(tens === 0 && units === 0 ? 100 : tens + units);
    } else if (sides === 10) {
      const v = Math.floor(rng() * 10);
      parts.push(v === 0 ? 10 : v);
    } else if (Number.isFinite(sides) && sides > 0) {
      parts.push(1 + Math.floor(rng() * sides));
    }
  }
  return parts;
}

export function formatDiceText(parts) {
  if (!parts || !parts.length) return "";
  const sum = parts.reduce((a, b) => a + b, 0);
  return parts.join("+") + "=" + sum;
}

/** Opaque face texture for d6 only. */
function makeFaceTexture(text, bgHex, ink = "#fff8f0") {
  const size = 256;
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const ctx = c.getContext("2d");
  ctx.fillStyle = "#" + bgHex.toString(16).padStart(6, "0");
  ctx.fillRect(0, 0, size, size);
  ctx.fillStyle = ink;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  const s = String(text);
  ctx.font = `700 ${s.length > 1 ? 110 : 140}px system-ui, Segoe UI, sans-serif`;
  ctx.fillText(s, size / 2, size / 2 + 4);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 8;
  return tex;
}

/** Transparent number-only texture (no square plate). */
function makeNumberTexture(text, ink = "#fff8f0") {
  const size = 256;
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const ctx = c.getContext("2d");
  ctx.clearRect(0, 0, size, size);
  const s = String(text);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = `800 ${s.length > 2 ? 140 : s.length > 1 ? 168 : 200}px system-ui, Segoe UI, sans-serif`;
  ctx.lineJoin = "round";
  ctx.miterLimit = 2;
  ctx.strokeStyle = "rgba(0,0,0,0.65)";
  ctx.lineWidth = 18;
  ctx.strokeText(s, size / 2, size / 2 + 6);
  ctx.fillStyle = ink;
  ctx.fillText(s, size / 2, size / 2 + 6);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 8;
  tex.premultiplyAlpha = true;
  return tex;
}

function plasticMaterial(color) {
  return new THREE.MeshPhysicalMaterial({
    color,
    roughness: 0.34,
    metalness: 0.05,
    clearcoat: 0.55,
    clearcoatRoughness: 0.28,
    flatShading: true,
  });
}

function faceMaterial(text, color) {
  return new THREE.MeshPhysicalMaterial({
    map: makeFaceTexture(text, color),
    roughness: 0.36,
    metalness: 0.04,
    clearcoat: 0.45,
    clearcoatRoughness: 0.3,
  });
}

function numberMaterial(text) {
  return new THREE.MeshBasicMaterial({
    map: makeNumberTexture(text),
    transparent: true,
    alphaTest: 0.05,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
}

function extractFaces(geometry) {
  const geo = geometry.index ? geometry.toNonIndexed() : geometry;
  const pos = geo.attributes.position;
  const faces = [];
  const vA = new THREE.Vector3();
  const vB = new THREE.Vector3();
  const vC = new THREE.Vector3();
  const ab = new THREE.Vector3();
  const ac = new THREE.Vector3();
  const n = new THREE.Vector3();
  const c = new THREE.Vector3();

  for (let i = 0; i < pos.count; i += 3) {
    vA.fromBufferAttribute(pos, i);
    vB.fromBufferAttribute(pos, i + 1);
    vC.fromBufferAttribute(pos, i + 2);
    ab.subVectors(vB, vA);
    ac.subVectors(vC, vA);
    n.copy(ab).cross(ac);
    if (n.lengthSq() < 1e-12) continue;
    n.normalize();
    c.copy(vA).add(vB).add(vC).multiplyScalar(1 / 3);

    let merged = false;
    for (const f of faces) {
      if (f.normal.dot(n) > 0.94) {
        f.centroid.add(c);
        f._count += 1;
        f.corners.push(vA.clone(), vB.clone(), vC.clone());
        merged = true;
        break;
      }
    }
    if (!merged) {
      faces.push({
        normal: n.clone(),
        centroid: c.clone(),
        corners: [vA.clone(), vB.clone(), vC.clone()],
        _count: 1,
        value: 0,
      });
    }
  }

  faces.forEach((f) => {
    f.centroid.multiplyScalar(1 / f._count);
    f.normal.normalize();
    // Deduplicate corners for merged faces
    const uniq = [];
    const key = (v) => v.x.toFixed(4) + "," + v.y.toFixed(4) + "," + v.z.toFixed(4);
    const seen = new Set();
    for (const p of f.corners) {
      const k = key(p);
      if (seen.has(k)) continue;
      seen.add(k);
      uniq.push(p);
    }
    f.corners = uniq;
    delete f._count;
  });

  faces.sort((a, b) => {
    if (Math.abs(a.normal.y - b.normal.y) > 0.02) return b.normal.y - a.normal.y;
    return Math.atan2(a.normal.z, a.normal.x) - Math.atan2(b.normal.z, b.normal.x);
  });

  return faces;
}

function uniqueVertices(geometry) {
  const pos = geometry.attributes.position;
  const verts = [];
  const seen = new Set();
  for (let i = 0; i < pos.count; i++) {
    const v = new THREE.Vector3().fromBufferAttribute(pos, i);
    const k = v.x.toFixed(4) + "," + v.y.toFixed(4) + "," + v.z.toFixed(4);
    if (seen.has(k)) continue;
    seen.add(k);
    verts.push(v);
  }
  return verts;
}

function nearestVertex(point, vertices, tol = 0.08) {
  let best = null;
  let bestD = Infinity;
  for (const v of vertices) {
    const d = v.local.distanceTo(point);
    if (d < bestD) {
      bestD = d;
      best = v;
    }
  }
  return bestD < tol ? best : best;
}

function geometryToConvex(geometry) {
  const geo = geometry.index ? geometry.toNonIndexed() : geometry.clone();
  const pos = geo.attributes.position;
  const verts = [];
  const faces = [];
  const indexOf = new Map();

  function addVert(x, y, z) {
    const k = x.toFixed(5) + "," + y.toFixed(5) + "," + z.toFixed(5);
    if (indexOf.has(k)) return indexOf.get(k);
    const idx = verts.length;
    verts.push(new Vec3(x, y, z));
    indexOf.set(k, idx);
    return idx;
  }

  for (let i = 0; i < pos.count; i += 3) {
    const a = addVert(pos.getX(i), pos.getY(i), pos.getZ(i));
    const b = addVert(pos.getX(i + 1), pos.getY(i + 1), pos.getZ(i + 1));
    const c = addVert(pos.getX(i + 2), pos.getY(i + 2), pos.getZ(i + 2));
    if (a !== b && b !== c && c !== a) faces.push([a, b, c]);
  }

  return new ConvexPolyhedron({ vertices: verts, faces });
}

function orientLabelOnFace(plane, normal, towardOnFace) {
  const n = normal.clone().normalize();
  const z = new THREE.Vector3(0, 0, 1);
  plane.quaternion.setFromUnitVectors(z, n);
  const up = towardOnFace.clone().projectOnPlane(n);
  if (up.lengthSq() < 1e-8) return;
  up.normalize();
  const localUp = new THREE.Vector3(0, 1, 0).applyQuaternion(plane.quaternion);
  const q = new THREE.Quaternion().setFromUnitVectors(localUp, up);
  plane.quaternion.premultiply(q);
}

function addFaceLabels(group, faces, labelSize) {
  for (const face of faces) {
    const text = face.label != null ? face.label : face.value;
    const plane = new THREE.Mesh(new THREE.PlaneGeometry(labelSize, labelSize), numberMaterial(text));
    const n = face.normal.clone().normalize();
    plane.position.copy(face.centroid).addScaledVector(n, 0.02);
    plane.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), n);
    group.add(plane);
  }
}

/** d4: three numbers per face, one near each corner (vertex values). */
function addD4CornerLabels(group, faces, vertices, labelSize) {
  for (const face of faces) {
    const n = face.normal.clone().normalize();
    for (const corner of face.corners) {
      const vert = nearestVertex(corner, vertices);
      if (!vert) continue;
      const text = vert.value;
      const plane = new THREE.Mesh(
        new THREE.PlaneGeometry(labelSize, labelSize),
        numberMaterial(text)
      );
      // Sit near the corner, pulled toward face center so digits stay on the face
      plane.position
        .copy(corner)
        .lerp(face.centroid, 0.5)
        .addScaledVector(n, 0.022);
      const toward = face.centroid.clone().sub(plane.position);
      orientLabelOnFace(plane, n, toward);
      group.add(plane);
    }
  }
}

function createD10Geometry(radius) {
  const verts = [];
  verts.push(new THREE.Vector3(0, 0, 1));
  verts.push(new THREE.Vector3(0, 0, -1));
  for (let i = 0; i < 10; i++) {
    const b = (i % 2 ? 1 : -1) * 0.105;
    const a = (i / 5) * Math.PI;
    verts.push(new THREE.Vector3(Math.cos(a) * 0.94, Math.sin(a) * 0.94, b));
  }

  const facesIdx = [];
  for (let i = 0; i < 5; i++) {
    const a = 2 + i * 2;
    const b = 2 + ((i * 2 + 1) % 10);
    const c = 2 + ((i * 2 + 2) % 10);
    facesIdx.push([0, a, b], [0, b, c]);
  }
  for (let i = 0; i < 5; i++) {
    const a = 2 + ((i * 2 + 1) % 10);
    const b = 2 + ((i * 2 + 2) % 10);
    const c = 2 + ((i * 2 + 3) % 10);
    facesIdx.push([1, c, b], [1, b, a]);
  }

  const positions = [];
  const indices = [];
  verts.forEach((v) => positions.push(v.x * radius, v.y * radius, v.z * radius));
  facesIdx.forEach((f) => indices.push(f[0], f[1], f[2]));

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geo.setIndex(indices);
  geo.rotateX(-Math.PI / 2);
  geo.computeVertexNormals();
  return geo;
}

function createDieVisual(sides) {
  const color = COLORS[sides] || COLORS[6];
  const group = new THREE.Group();
  const scale = DIE_SCALE * (sides === 100 ? 1.06 : 1);
  let mesh;
  let faces;
  let shape;
  let vertices = null;

  if (sides === 6) {
    const vals = [5, 2, 1, 6, 3, 4];
    const mats = vals.map((v) => faceMaterial(v, color));
    const geo = new THREE.BoxGeometry(scale, scale, scale);
    mesh = new THREE.Mesh(geo, mats);
    faces = [
      { value: 5, label: 5, normal: new THREE.Vector3(1, 0, 0), centroid: new THREE.Vector3(scale / 2, 0, 0) },
      { value: 2, label: 2, normal: new THREE.Vector3(-1, 0, 0), centroid: new THREE.Vector3(-scale / 2, 0, 0) },
      { value: 1, label: 1, normal: new THREE.Vector3(0, 1, 0), centroid: new THREE.Vector3(0, scale / 2, 0) },
      { value: 6, label: 6, normal: new THREE.Vector3(0, -1, 0), centroid: new THREE.Vector3(0, -scale / 2, 0) },
      { value: 3, label: 3, normal: new THREE.Vector3(0, 0, 1), centroid: new THREE.Vector3(0, 0, scale / 2) },
      { value: 4, label: 4, normal: new THREE.Vector3(0, 0, -1), centroid: new THREE.Vector3(0, 0, -scale / 2) },
    ];
    shape = new Box(new Vec3(scale / 2, scale / 2, scale / 2));
    group.add(mesh);
  } else {
    let geo;
    let values;

    if (sides === 4) {
      geo = new THREE.TetrahedronGeometry(scale * 1.05, 0);
      values = [1, 2, 3, 4];
    } else if (sides === 8) {
      geo = new THREE.OctahedronGeometry(scale * 0.92, 0);
      values = [1, 2, 3, 4, 5, 6, 7, 8];
    } else if (sides === 12) {
      geo = new THREE.DodecahedronGeometry(scale * 0.82, 0);
      values = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
    } else if (sides === 20) {
      geo = new THREE.IcosahedronGeometry(scale * 0.88, 0);
      values = Array.from({ length: 20 }, (_, i) => i + 1);
    } else if (sides === 10 || sides === 100) {
      geo = createD10Geometry(scale * 0.95);
      values =
        sides === 10
          ? [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
          : [0, 10, 20, 30, 40, 50, 60, 70, 80, 90];
    } else {
      geo = new THREE.IcosahedronGeometry(scale * 0.88, 0);
      values = Array.from({ length: 20 }, (_, i) => i + 1);
    }

    mesh = new THREE.Mesh(geo, plasticMaterial(color));
    group.add(mesh);

    faces = extractFaces(geo);
    if (faces.length > values.length) faces = faces.slice(0, values.length);
    while (faces.length < values.length && faces.length > 0) {
      const last = faces[faces.length - 1];
      faces.push({
        normal: last.normal.clone(),
        centroid: last.centroid.clone(),
        corners: (last.corners || []).map((p) => p.clone()),
        value: 0,
      });
    }

    if (sides === 4) {
      const raw = uniqueVertices(geo);
      vertices = raw.map((p, i) => ({
        local: p.clone(),
        value: values[i] || i + 1,
      }));
      // Face value unused for reading; labels come from vertices
      faces.forEach((f, i) => {
        f.value = values[i];
        f.label = values[i];
      });
      addD4CornerLabels(group, faces, vertices, scale * 0.52);
    } else {
      faces.forEach((f, i) => {
        f.value = values[i];
        f.label = sides === 100 ? String(values[i]).padStart(2, "0") : values[i];
      });
      const labelSize =
        sides === 8 ? scale * 0.72 :
        sides === 12 ? scale * 0.62 :
        sides === 20 ? scale * 0.58 :
        scale * 0.7;
      addFaceLabels(group, faces, labelSize);
    }

    try {
      shape = geometryToConvex(geo);
    } catch (_) {
      shape = new Sphere(scale * 0.72);
    }
  }

  mesh.castShadow = true;
  mesh.receiveShadow = true;

  return { group, mesh, faces, shape, scale, color, sides, vertices };
}

function expandEntries(entries) {
  const out = [];
  let pairSeq = 0;
  for (const e of entries || []) {
    if (e.sides === 100) {
      const pairId = pairSeq++;
      out.push({ sides: 100, pairId });
      out.push({ sides: 10, pairId, unitOf100: true });
    } else {
      out.push({ sides: e.sides });
    }
  }
  return out.slice(0, MAX_DICE);
}

function combineD100(tens, units) {
  // tens: 0,10,...,90; units: 0..9; 00+0 => 100
  if (tens === 0 && units === 0) return 100;
  return tens + units;
}

export class Dice3D {
  static forcedPartsFromSeed(entries, seed) {
    return forcedPartsFromSeed(entries, seed);
  }

  static formatText(parts) {
    return formatDiceText(parts);
  }

  constructor(opts) {
    this.canvas = opts.canvas;
    this.onSettled = opts.onSettled || (() => {});
    this.onCleared = opts.onCleared || (() => {});

    this.renderer = new THREE.WebGLRenderer({
      canvas: this.canvas,
      alpha: true,
      antialias: true,
      powerPreference: "high-performance",
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x000000, 0);
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(32, 1, 0.1, 80);
    this.camera.position.set(0, 11.5, 14.5);
    this.camera.lookAt(0, 0.2, 0);

    this.scene.add(new THREE.HemisphereLight(0xfff2e0, 0x2a2218, 0.85));
    const key = new THREE.DirectionalLight(0xffe6c8, 1.15);
    key.position.set(4, 14, 6);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    key.shadow.camera.near = 1;
    key.shadow.camera.far = 40;
    key.shadow.camera.left = -10;
    key.shadow.camera.right = 10;
    key.shadow.camera.top = 10;
    key.shadow.camera.bottom = -10;
    this.scene.add(key);
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.25));

    this.floorMesh = new THREE.Mesh(
      new THREE.PlaneGeometry(30, 30),
      new THREE.ShadowMaterial({ opacity: 0.42 })
    );
    this.floorMesh.rotation.x = -Math.PI / 2;
    this.floorMesh.receiveShadow = true;
    this.scene.add(this.floorMesh);

    this.world = new World({
      gravity: new Vec3(0, -28, 0),
      allowSleep: true,
    });
    this.world.broadphase = new SAPBroadphase(this.world);
    this.world.defaultContactMaterial.friction = 0.36;
    this.world.defaultContactMaterial.restitution = 0.38;

    const floorMat = new Material("floor");
    const diceMat = new Material("dice");
    this.world.addContactMaterial(
      new ContactMaterial(floorMat, diceMat, {
        friction: 0.42,
        restitution: 0.42,
      })
    );
    this.diceMat = diceMat;

    const floorBody = new Body({ mass: 0, material: floorMat });
    floorBody.addShape(new Plane());
    floorBody.quaternion.setFromEuler(-Math.PI / 2, 0, 0);
    this.world.addBody(floorBody);

    const wallH = 6;
    const wallY = wallH / 2;
    const area = 5.2;
    [
      { pos: [0, wallY, -area], size: [area + 1, wallH, 0.3] },
      { pos: [0, wallY, area], size: [area + 1, wallH, 0.3] },
      { pos: [-area, wallY, 0], size: [0.3, wallH, area + 1] },
      { pos: [area, wallY, 0], size: [0.3, wallH, area + 1] },
    ].forEach((w) => {
      const b = new Body({ mass: 0, material: floorMat });
      b.addShape(new Box(new Vec3(w.size[0], w.size[1] / 2, w.size[2])));
      b.position.set(w.pos[0], w.pos[1], w.pos[2]);
      this.world.addBody(b);
    });

    this.dice = [];
    this.raf = 0;
    this.running = false;
    this.settled = false;
    this.settleSince = 0;
    this.startedAt = 0;
    this.opacity = 1;
    this.fadeTimer = 0;
    this.fadeRaf = 0;
    this.rollId = 0;
    this._forcedParts = null;
    this.clock = new THREE.Clock();

    this._onResize = () => this.resize();
    window.addEventListener("resize", this._onResize);
    this.resize();
    this.canvas.style.opacity = "0";
    this.canvas.style.pointerEvents = "none";
  }

  resize() {
    const parent = this.canvas.parentElement;
    const w = parent ? parent.clientWidth : window.innerWidth;
    const h = parent ? parent.clientHeight : window.innerHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  isBusy() {
    return this.running && !this.settled;
  }

  clear({ silent = false } = {}) {
    if (this.fadeTimer) {
      clearTimeout(this.fadeTimer);
      this.fadeTimer = 0;
    }
    if (this.fadeRaf) {
      cancelAnimationFrame(this.fadeRaf);
      this.fadeRaf = 0;
    }
    if (this.raf) {
      cancelAnimationFrame(this.raf);
      this.raf = 0;
    }
    for (const d of this.dice) {
      this.scene.remove(d.group);
      this.world.removeBody(d.body);
      d.group.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material) {
          const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
          mats.forEach((m) => {
            if (m.map) m.map.dispose();
            m.dispose();
          });
        }
      });
    }
    this.dice = [];
    this.running = false;
    this.settled = false;
    this.settleSince = 0;
    this.opacity = 1;
    this.canvas.style.opacity = "0";
    this.renderer.render(this.scene, this.camera);
    if (!silent) this.onCleared();
  }

  roll(entries, opts = {}) {
    const list = expandEntries(entries);
    if (!list.length) return false;

    const seed =
      opts && opts.seed != null && Number.isFinite(Number(opts.seed))
        ? Number(opts.seed) >>> 0
        : (Math.random() * 0x100000000) >>> 0;
    const rand = mulberry32(seed ^ 0xa5a5a5a5);

    this.rollId += 1;
    const myId = this.rollId;
    this._forcedParts = null;
    this._seed = seed;

    this.clear({ silent: true });
    this.resize();
    this.running = true;
    this.settled = false;
    this.settleSteps = 0;
    this.simSteps = 0;
    this.opacity = 1;
    this.canvas.style.opacity = "1";
    this.clock.start();

    const n = list.length;
    list.forEach((entry, i) => {
      const visual = createDieVisual(entry.sides);
      const body = new Body({
        mass: 1.2,
        material: this.diceMat,
        allowSleep: false,
        sleepSpeedLimit: 0.25,
        sleepTimeLimit: 0.35,
      });
      body.addShape(visual.shape);
      body.linearDamping = 0.12;
      body.angularDamping = 0.12;

      const col = (i - (n - 1) / 2) * 1.05;
      body.position.set(
        col + (rand() - 0.5) * 0.35,
        4.2 + rand() * 1.4 + i * 0.15,
        2.8 + (rand() - 0.5) * 0.6
      );
      body.velocity.set(
        (rand() - 0.5) * 3.5 - col * 0.35,
        -2 - rand() * 2,
        -6.5 - rand() * 3.5
      );
      body.angularVelocity.set(
        (rand() - 0.5) * 18,
        (rand() - 0.5) * 18,
        (rand() - 0.5) * 18
      );
      body.quaternion.set(rand(), rand(), rand(), rand());
      body.quaternion.normalize();

      this.world.addBody(body);
      this.scene.add(visual.group);

      this.dice.push({
        group: visual.group,
        mesh: visual.mesh,
        body,
        faces: visual.faces.map((f) => ({
          value: f.value,
          label: f.label,
          normal: f.normal.clone(),
          centroid: f.centroid.clone(),
        })),
        vertices: visual.vertices
          ? visual.vertices.map((v) => ({
              local: v.local.clone(),
              value: v.value,
            }))
          : null,
        sides: entry.sides,
        pairId: entry.pairId,
        unitOf100: !!entry.unitOf100,
        color: visual.color,
        result: null,
      });
    });

    const loop = () => {
      if (!this.running || myId !== this.rollId) return;

      if (!this.settled) {
        // Exactly one fixed step per frame so seed → same sim on every client.
        this.world.step(1 / 60);
        this.simSteps += 1;
        this._sync();
        this._checkSettle(myId);
      } else {
        this._sync();
      }

      this.renderer.render(this.scene, this.camera);
      this.raf = requestAnimationFrame(loop);
    };
    this.raf = requestAnimationFrame(loop);
    return true;
  }

  _sync() {
    for (const d of this.dice) {
      d.group.position.set(d.body.position.x, d.body.position.y, d.body.position.z);
      d.group.quaternion.set(
        d.body.quaternion.x,
        d.body.quaternion.y,
        d.body.quaternion.z,
        d.body.quaternion.w
      );
    }
  }

  _allQuiet() {
    return this.dice.every((d) => {
      const v = d.body.velocity.length();
      const w = d.body.angularVelocity.length();
      return v < SETTLE_SPEED && w < SETTLE_SPIN;
    });
  }

  _readTopFace(die) {
    const up = new THREE.Vector3(0, 1, 0);
    let best = die.faces[0];
    let bestDot = -Infinity;
    for (const f of die.faces) {
      const n = f.normal.clone().applyQuaternion(die.group.quaternion);
      const dot = n.dot(up);
      if (dot > bestDot) {
        bestDot = dot;
        best = f;
      }
    }
    return best ? best.value : 0;
  }

  /** d4: highest vertex wins. */
  _readD4(die) {
    let bestVal = 1;
    let bestY = -Infinity;
    for (const v of die.vertices || []) {
      const p = v.local
        .clone()
        .applyQuaternion(die.group.quaternion)
        .add(die.group.position);
      if (p.y > bestY) {
        bestY = p.y;
        bestVal = v.value;
      }
    }
    return bestVal;
  }

  _readDieRaw(die) {
    if (die.sides === 4) return this._readD4(die);
    return this._readTopFace(die);
  }

  _readDieResult(die) {
    const raw = this._readDieRaw(die);
    if (die.unitOf100) return raw; // 0..9
    if (die.sides === 100) return raw; // 0,10,...,90 for pairing
    if (die.sides === 10) return raw === 0 ? 10 : raw;
    return raw;
  }

  _collectResults() {
    const parts = [];
    const seenPairs = new Set();

    for (const d of this.dice) {
      if (d.pairId != null) {
        if (seenPairs.has(d.pairId)) continue;
        seenPairs.add(d.pairId);
        const tensDie = this.dice.find((x) => x.pairId === d.pairId && x.sides === 100);
        const unitsDie = this.dice.find((x) => x.pairId === d.pairId && x.unitOf100);
        const tens = tensDie ? this._readDieRaw(tensDie) : 0;
        const units = unitsDie ? this._readDieRaw(unitsDie) : 0;
        const total = combineD100(tens, units);
        if (tensDie) tensDie.result = total;
        if (unitsDie) unitsDie.result = total;
        parts.push(total);
      } else {
        const val = this._readDieResult(d);
        d.result = val;
        parts.push(val);
      }
    }
    return parts;
  }

  _checkSettle(myId) {
    if (this.settled || myId !== this.rollId) return;
    const quiet = this._allQuiet();
    const timedOut = this.simSteps >= MAX_SIM_STEPS;
    if (quiet) {
      this.settleSteps += 1;
      if (this.settleSteps < SETTLE_HOLD_STEPS && !timedOut) return;
    } else {
      this.settleSteps = 0;
      if (!timedOut) return;
    }
    this._finishSettled(myId);
  }

  _finishSettled(myId) {
    if (myId !== this.rollId) return;
    this.settled = true;

    for (const d of this.dice) {
      d.body.velocity.setZero();
      d.body.angularVelocity.setZero();
    }

    // Always read the faces that are actually up — same seed ⇒ same physics ⇒ same result.
    const parts = this._collectResults();
    this._forcedParts = null;
    const sum = parts.reduce((a, b) => a + b, 0);
    const text = parts.join("+") + "=" + sum;
    this.onSettled(text);

    this.fadeTimer = setTimeout(() => {
      if (myId !== this.rollId) return;
      this._fadeOut(myId);
    }, HOLD_AFTER_MS);
  }

  _fadeOut(myId) {
    if (myId !== this.rollId) return;
    const start = performance.now();
    const from = this.opacity;
    const step = (now) => {
      if (myId !== this.rollId) return;
      const t = clamp((now - start) / FADE_MS, 0, 1);
      this.opacity = from * (1 - t);
      this.canvas.style.opacity = String(this.opacity);
      if (t < 1) {
        this.fadeRaf = requestAnimationFrame(step);
      } else if (myId === this.rollId) {
        this.clear();
      }
    };
    this.fadeRaf = requestAnimationFrame(step);
  }
}
