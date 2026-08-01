/**
 * Barrel. One import line per game instead of nine.
 *
 *   import { Engine, Input, attachInput, AssetKit, HUD, FXKit, AudioKit, THREE } from '../engine/index.js';
 *
 * `boot.js` is re-exported wholesale because a game that needs `THREE.Vector3` should not have to
 * know that three itself is vendored two directories away — the whole point of boot.js is that the
 * import specifier appears in exactly one file.
 */

export * from './boot.js';
export * from './core.js';
export * from './input.js';
export * from './assets.js';
export * from './world.js';
export * from './physics.js';
export * from './ai.js';
export * from './ui.js';
export * from './fx.js';
export * from './audio.js';
