const CHECKPOINT = Number(globalThis.__WHITEOUT_CHECKPOINT || 5);
const HAS = (n) => CHECKPOINT >= n;

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const lerp = (a, b, t) => a + (b - a) * t;
const invLerp = (a, b, v) => (v - a) / (b - a);
const smoothstep = (a, b, v) => {
  const t = clamp(invLerp(a, b, v), 0, 1);
  return t * t * (3 - 2 * t);
};
const easeInOut = (t) => t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;

const ROUTE_POINTS = [
  new THREE.Vector3(0, 6, 28),
  new THREE.Vector3(0, 8, 12),
  new THREE.Vector3(3, 12, -8),
  new THREE.Vector3(8, 20, -30),
  new THREE.Vector3(5, 28, -54),
  new THREE.Vector3(-4, 36, -78),
  new THREE.Vector3(-7, 46, -102),
  new THREE.Vector3(-6, 61, -126),
  new THREE.Vector3(-3, 71, -150),
  new THREE.Vector3(-1, 82, -174),
  new THREE.Vector3(0, 92, -194),
];

const MARKERS = {
  checkpoint1: 0.22,
  anchor: 0.36,
  ridgeStart: 0.38,
  crevasseExit: 0.52,
  highCamp: 0.54,
  iceFaceStart: 0.60,
  shelter: 0.72,
  summitZone: 0.81,
};

const VISUAL = {
  sky: new THREE.Color('#8db9ff'),
  fog: new THREE.Color('#d7ebff'),
  snow: new THREE.Color('#f3f8ff'),
  ice: new THREE.Color('#8fd7ff'),
  warm: new THREE.Color('#ffcc8a'),
  stormFog: new THREE.Color('#d8e5ef'),
  ridge: new THREE.Color('#c8d7e8'),
  rock: new THREE.Color('#495868'),
};

const TRACK_WIDTH = 3.8;
const ROUTE_CURVE = new THREE.CatmullRomCurve3(ROUTE_POINTS, false, 'catmullrom', 0.14);
const ROUTE_LENGTH = ROUTE_CURVE.getLength();
const UP = new THREE.Vector3(0, 1, 0);
const TMP_A = new THREE.Vector3();
const TMP_B = new THREE.Vector3();
const TMP_C = new THREE.Vector3();
const TMP_D = new THREE.Vector3();

function routeFrame(progress) {
  const p = clamp(progress, 0, 1);
  const point = ROUTE_CURVE.getPointAt(p, TMP_A).clone();
  const tangent = ROUTE_CURVE.getTangentAt(p, TMP_B).clone().normalize();
  const right = TMP_C.crossVectors(tangent, UP).clone().normalize();
  const up = TMP_D.crossVectors(right, tangent).clone().normalize();
  return { point, tangent, right, up };
}

const G = {
  scene: null,
  camera: null,
  renderer: null,
  frame: 0,
  elapsed: 0,
  started: false,
  paused: false,
  victory: false,
  gameOver: false,
  fps: 60,
  quality: 'high',
  metersPerSecond: 7.6,
  progress: 0,
  lateral: 0,
  lateralVelocity: 0,
  jumpOffset: 0,
  jumpVelocity: 0,
  playerGrounded: true,
  playerSpeed: 0,
  playerMesh: null,
  playerFacing: 0,
  checkpointIndex: 0,
  checkpointsTotal: 4,
  slipEvents: 0,
  falling: false,
  respawns: 0,
  stamina: 100,
  warmth: 100,
  oxygen: 100,
  battery: 100,
  atCamp: true,
  inShelter: false,
  onIceFace: false,
  braceMode: false,
  anchorsRemaining: HAS(2) ? 2 : 0,
  anchorsPlaced: 0,
  ropeClipped: false,
  windActive: false,
  windBandIndex: 0,
  gustStrength: 0,
  crevasseCrossed: false,
  stormActive: false,
  visibilityM: 180,
  summitZone: false,
  weatherMastPlanted: false,
  sampleProgress: 0,
  hudObjective: 'Press Enter to begin the ascent.',
  startStamp: 0,
  simTime: 0,
  lastCheckpointProgress: 0,
  campRecoveryFlash: 0,
  routeRibbonVisible: CHECKPOINT < 3,
  jumpAvailable: CHECKPOINT < 3,
  inputLatched: new Map(),
  keyHeld: Object.create(null),
  overlay: null,
  bars: {},
  labels: {},
  ribbon: null,
  anchorBeacon: null,
  mast: null,
  snow: null,
  stormShell: null,
  fogBaseDensity: 0.012,
  sun: null,
  hemi: null,
  campLights: [],
  checkpointMeshes: [],
  shelterMesh: null,
  summitBeacon: null,
  frameClock: performance.now(),
  fpsAccumulator: 0,
  fpsFrames: 0,
};

function pressLatched(code) {
  const deadline = G.inputLatched.get(code);
  if (!deadline) return false;
  G.inputLatched.delete(code);
  return deadline >= performance.now();
}

function isHeld(code) {
  return !!G.keyHeld[code];
}

function holdIntent(...codes) {
  return codes.some((code) => isHeld(code));
}

function worldPositionFromProgress(progress, lateral = 0, jumpOffset = 0) {
  const frame = routeFrame(progress);
  return frame.point.clone().addScaledVector(frame.right, lateral).addScaledVector(frame.up, jumpOffset);
}

function altitudeAt(progress) {
  return routeFrame(progress).point.y;
}

function zone(progress, center, radius) {
  return Math.abs(progress - center) <= radius;
}
