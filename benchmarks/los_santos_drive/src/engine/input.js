/**
 * Input: keyboard, mouse, pointer lock, gamepad — behind an action-binding layer.
 *
 * Two constraints shape this file. First, the game must be playable by a script that dispatches
 * real key events at `window` and moves the mouse *without* pointer lock, so nothing may be gated
 * behind `locked`. Second, `preventDefault` is a loaded gun: swallowing Ctrl/Cmd/F-keys makes a
 * page impossible to reload or debug, so only actual game keys are swallowed.
 */
import { THREE } from './boot.js';

/** Keys the browser would otherwise scroll/tab/zoom with. Everything else is left alone. */
const SWALLOW = new Set([
  'KeyW', 'KeyA', 'KeyS', 'KeyD', 'KeyQ', 'KeyE', 'KeyR', 'KeyF', 'KeyC', 'KeyV', 'KeyX', 'KeyZ',
  'KeyG', 'KeyH', 'KeyB', 'KeyM', 'KeyN', 'KeyT', 'KeyP',
  'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Space', 'Tab',
  'ShiftLeft', 'ShiftRight', 'ControlLeft', 'AltLeft',
  'Digit1', 'Digit2', 'Digit3', 'Digit4', 'Digit5', 'Digit6', 'Digit7', 'Digit8', 'Digit9', 'Digit0',
]);

const FORWARD = ['KeyW', 'ArrowUp'];
const BACK = ['KeyS', 'ArrowDown'];
const LEFT = ['KeyA', 'ArrowLeft'];
const RIGHT = ['KeyD', 'ArrowRight'];

const _vec = new THREE.Vector2();

export class Input {
  /**
   * @param {object} [opts]
   * @param {HTMLElement|Window} [opts.target=window]  keyboard listener target
   * @param {HTMLElement} [opts.canvas]                pointer-lock + mouse target
   * @param {boolean} [opts.preventDefault=true]
   */
  constructor(opts = {}) {
    this.target = opts.target ?? window;
    this.canvas = opts.canvas ?? document.querySelector('canvas') ?? document.body;
    this.preventDefault = opts.preventDefault !== false;

    this.mouse = {x: 0, y: 0, dx: 0, dy: 0, wheel: 0, buttons: new Set()};
    this.sensitivity = 1.0;
    this.gamepad = null;

    this.#h = {
      keydown: (e) => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;   // never intercept browser shortcuts
        if (!this.#held.has(e.code)) { this.#held.add(e.code); this.#pressed.add(e.code); }
        this.#emit('keydown', e.code);
        if (this.preventDefault && SWALLOW.has(e.code) && !e.repeat) e.preventDefault();
      },
      keyup: (e) => {
        this.#held.delete(e.code);
        this.#released.add(e.code);
        this.#emit('keyup', e.code);
      },
      blur: () => {
        // Alt-tab must not leave the player sprinting forever.
        for (const code of this.#held) this.#released.add(code);
        this.#held.clear();
        this.mouse.buttons.clear();
      },
      mousemove: (e) => {
        this.mouse.x = e.clientX;
        this.mouse.y = e.clientY;
        // movementX/Y is what pointer lock provides; it is also populated when unlocked in every
        // current browser, and Playwright's synthetic moves set it — so one path covers both.
        const dx = e.movementX ?? 0, dy = e.movementY ?? 0;
        if (dx || dy) {
          this.mouse.dx += dx * this.sensitivity;
          this.mouse.dy += dy * this.sensitivity;
        } else if (this.#lastX !== null) {
          this.mouse.dx += (e.clientX - this.#lastX) * this.sensitivity;
          this.mouse.dy += (e.clientY - this.#lastY) * this.sensitivity;
        }
        this.#lastX = e.clientX; this.#lastY = e.clientY;
      },
      mousedown: (e) => {
        const code = `Mouse${e.button}`;
        if (!this.#held.has(code)) { this.#held.add(code); this.#pressed.add(code); }
        this.mouse.buttons.add(e.button);
        this.#emit('click', e.button);
      },
      mouseup: (e) => {
        const code = `Mouse${e.button}`;
        this.#held.delete(code);
        this.#released.add(code);
        this.mouse.buttons.delete(e.button);
      },
      wheel: (e) => {
        this.mouse.wheel += Math.sign(e.deltaY);
        this.#emit('wheel', Math.sign(e.deltaY));
        if (this.preventDefault) e.preventDefault();
      },
      contextmenu: (e) => { if (this.preventDefault) e.preventDefault(); },
      lockchange: () => {
        this.#locked = document.pointerLockElement === this.canvas;
        this.#emit(this.#locked ? 'lock' : 'unlock');
      },
      lockerror: () => { this.#locked = false; this.#emit('unlock'); },
      gamepadconnected: () => this.#pollPad(),
    };

    const t = this.target;
    t.addEventListener('keydown', this.#h.keydown);
    t.addEventListener('keyup', this.#h.keyup);
    window.addEventListener('blur', this.#h.blur);
    window.addEventListener('mousemove', this.#h.mousemove);
    window.addEventListener('mousedown', this.#h.mousedown);
    window.addEventListener('mouseup', this.#h.mouseup);
    window.addEventListener('wheel', this.#h.wheel, {passive: false});
    this.canvas.addEventListener('contextmenu', this.#h.contextmenu);
    document.addEventListener('pointerlockchange', this.#h.lockchange);
    document.addEventListener('pointerlockerror', this.#h.lockerror);
    window.addEventListener('gamepadconnected', this.#h.gamepadconnected);
  }

  #h;
  #held = new Set(); #pressed = new Set(); #released = new Set();
  #prevPressed = new Set(); #prevReleased = new Set();
  #bindings = new Map();
  #listeners = new Map();
  #locked = false;
  #lastX = null; #lastY = null;

  // ---- queries -------------------------------------------------------------------------------

  /** Held right now. Accepts KeyboardEvent.code and 'Mouse0'..'Mouse2'. */
  down(code) { return this.#held.has(code); }
  /** True only during the frame the key went down. */
  pressed(code) { return this.#prevPressed.has(code); }
  released(code) { return this.#prevReleased.has(code); }

  /** WASD/arrows as a normalised vector: x = strafe (+right), y = forward (+forward). */
  moveVector(target = _vec) {
    let x = 0, y = 0;
    if (FORWARD.some((c) => this.#held.has(c))) y += 1;
    if (BACK.some((c) => this.#held.has(c))) y -= 1;
    if (RIGHT.some((c) => this.#held.has(c))) x += 1;
    if (LEFT.some((c) => this.#held.has(c))) x -= 1;
    const pad = this.gamepad;
    if (pad) {
      if (Math.abs(pad.axes[0]) > 0.15) x += pad.axes[0];
      if (Math.abs(pad.axes[1]) > 0.15) y -= pad.axes[1];
    }
    const len = Math.hypot(x, y);
    target.x = len > 1 ? x / len : x;
    target.y = len > 1 ? y / len : y;
    return target;
  }

  // ---- actions -------------------------------------------------------------------------------

  /** bind('fire', ['Mouse0', 'Space']) — games talk about actions, not scancodes. */
  bind(action, codes) { this.#bindings.set(action, Array.isArray(codes) ? codes : [codes]); }
  bindAll(map) { for (const k in map) this.bind(k, map[k]); }
  action(name) {
    const codes = this.#bindings.get(name);
    return codes ? codes.some((c) => this.#held.has(c)) : false;
  }
  actionPressed(name) {
    const codes = this.#bindings.get(name);
    return codes ? codes.some((c) => this.#prevPressed.has(c)) : false;
  }
  actionReleased(name) {
    const codes = this.#bindings.get(name);
    return codes ? codes.some((c) => this.#prevReleased.has(c)) : false;
  }

  // ---- pointer lock --------------------------------------------------------------------------

  get locked() { return this.#locked; }
  /** Must come from a user gesture. Failure is not an error — mouse look is an enhancement. */
  requestLock() {
    const r = this.canvas.requestPointerLock?.();
    if (r?.catch) r.catch(() => {});
  }
  exitLock() { if (this.#locked) document.exitPointerLock?.(); }

  on(event, fn) {
    if (!this.#listeners.has(event)) this.#listeners.set(event, []);
    this.#listeners.get(event).push(fn);
    return fn;
  }
  off(event, fn) {
    const list = this.#listeners.get(event);
    if (!list) return;
    const i = list.indexOf(fn);
    if (i >= 0) list.splice(i, 1);
  }
  #emit(event, arg) {
    const list = this.#listeners.get(event);
    if (list) for (const fn of list) fn(arg);
  }

  #pollPad() {
    const pads = navigator.getGamepads?.();
    const pad = pads && [...pads].find((p) => p && p.connected);
    this.gamepad = pad
      ? {connected: true, axes: pad.axes, buttons: pad.buttons.map((b) => b.pressed)}
      : null;
  }

  // ---- frame bookkeeping ---------------------------------------------------------------------

  /**
   * Snapshot this frame's edges before any game code reads them. Events that arrive mid-frame land
   * in the next snapshot rather than being seen by half the callbacks — which is why a key pressed
   * and released inside one frame still reports both `pressed()` and `released()`.
   */
  beginFrame() {
    this.#prevPressed = this.#pressed;
    this.#prevReleased = this.#released;
    this.#pressed = new Set();
    this.#released = new Set();
    this.#pollPad();
  }

  endFrame() {
    this.mouse.dx = 0;
    this.mouse.dy = 0;
    this.mouse.wheel = 0;
  }

  dispose() {
    const t = this.target;
    t.removeEventListener('keydown', this.#h.keydown);
    t.removeEventListener('keyup', this.#h.keyup);
    window.removeEventListener('blur', this.#h.blur);
    window.removeEventListener('mousemove', this.#h.mousemove);
    window.removeEventListener('mousedown', this.#h.mousedown);
    window.removeEventListener('mouseup', this.#h.mouseup);
    window.removeEventListener('wheel', this.#h.wheel);
    this.canvas.removeEventListener('contextmenu', this.#h.contextmenu);
    document.removeEventListener('pointerlockchange', this.#h.lockchange);
    document.removeEventListener('pointerlockerror', this.#h.lockerror);
    window.removeEventListener('gamepadconnected', this.#h.gamepadconnected);
    this.#held.clear(); this.#bindings.clear(); this.#listeners.clear();
  }
}

/**
 * Hand the Input to the Engine, which snapshots its edges around the callback lists.
 *
 * This is a one-liner rather than two `engine.onUpdate` registrations because registration order
 * would then decide correctness: a game that added its own update callback first would read last
 * frame's edges. The engine calls `beginFrame`/`endFrame` at fixed points in the tick instead.
 */
export function attachInput(engine, input) {
  engine.input = input;
  return () => { if (engine.input === input) engine.input = null; };
}
