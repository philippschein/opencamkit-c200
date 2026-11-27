// SPDX-License-Identifier: Apache-2.0
// Framing shortcuts: the pad and zoom buttons over the preview, and the keyboard, move pan, tilt
// and zoom one step at a time. Holding a button keeps moving.

import { clamp } from './util.js';
import { queueSet, rows, state } from './controls.js';

const ZOOM_STEP = 20; // pan and tilt use the camera's own step (1°)
const HOLD_DELAY = 400; // ms before a held button starts repeating
const HOLD_REPEAT = 120; // ms between repeats

// [control, direction]
const MOVES = {
  up: ['tilt_absolute', 1],
  down: ['tilt_absolute', -1],
  left: ['pan_absolute', -1],
  right: ['pan_absolute', 1],
};
const KEYS = {
  ArrowLeft: MOVES.left,
  ArrowRight: MOVES.right,
  ArrowUp: MOVES.up,
  ArrowDown: MOVES.down,
  '+': ['zoom_absolute', 1],
  '=': ['zoom_absolute', 1],
  '-': ['zoom_absolute', -1],
};

/** Move a slider control one step in `direction` (+1 or -1), within its range. */
function nudge(name, direction) {
  const control = state.controls[name];
  const row = rows[name];
  if (!control || !row || !row.show || control.inactive) return;
  const step = name === 'zoom_absolute' ? ZOOM_STEP : (control.step || 1);
  const value = clamp(control.value + direction * step, control.min, control.max);
  if (value === control.value) return;
  row.show(value);
  queueSet(name, value);
}

/** Put pan and tilt back to their defaults (straight ahead). */
function center() {
  for (const name of ['pan_absolute', 'tilt_absolute']) {
    const control = state.controls[name];
    const row = rows[name];
    if (!control || !row) continue;
    const value = control.default ?? 0;
    row.show(value);
    queueSet(name, value);
  }
}

/** Run `action` on press, then repeatedly while the button is held. Enter and Space press it once. */
function repeatWhileHeld(button, action) {
  let timer = 0;
  const stop = () => {
    clearTimeout(timer);
    timer = 0;
  };
  button.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    event.preventDefault();
    stop();
    action();
    const repeat = delay => { timer = setTimeout(() => { action(); repeat(HOLD_REPEAT); }, delay); };
    repeat(HOLD_DELAY);
  });
  for (const type of ['pointerup', 'pointerleave', 'pointercancel']) button.addEventListener(type, stop);
  button.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      action();
    }
  });
}

export function initFraming() {
  for (const button of document.querySelectorAll('[data-move]')) {
    const move = button.dataset.move;
    if (move === 'center') button.addEventListener('click', center);
    else repeatWhileHeld(button, () => nudge(...MOVES[move]));
  }
  for (const button of document.querySelectorAll('[data-zoom]')) {
    repeatWhileHeld(button, () => nudge('zoom_absolute', Number(button.dataset.zoom)));
  }
  document.addEventListener('keydown', event => {
    // Leave keys alone while typing or adjusting a form control, and when a modifier is held.
    if (event.ctrlKey || event.metaKey || event.altKey || event.target.closest?.('input, select, textarea')) return;
    if (event.key === '0') {
      event.preventDefault();
      center();
    } else if (KEYS[event.key]) {
      event.preventDefault();
      nudge(...KEYS[event.key]);
    }
  });
}
