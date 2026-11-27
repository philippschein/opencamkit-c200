// SPDX-License-Identifier: Apache-2.0
// Camera controls: reads the camera's state from the server, builds one row per control on the
// cards, and sends changes back. While a change to a control is on its way, newer changes to the
// same control wait, and only the latest one is sent next.

import { $, api, el, toast } from './util.js';

// Display names, and which card each control goes on, in order.
const LABELS = {
  fov: 'Field of view', zoom_absolute: 'Zoom', pan_absolute: 'Pan', tilt_absolute: 'Tilt',
  brightness: 'Brightness', contrast: 'Contrast', saturation: 'Saturation', sharpness: 'Sharpness',
  gamma: 'Gamma', hue: 'Hue', hdr: 'HDR',
  auto_exposure: 'Exposure mode', exposure_time_absolute: 'Exposure time',
  white_balance_automatic: 'Auto white balance', white_balance_temperature: 'White balance',
  focus_automatic_continuous: 'Autofocus', focus_absolute: 'Focus',
  horizontal_flip: 'Mirror image', vertical_screen: 'Portrait mode',
  power_line_frequency: 'Power line frequency', anti_flicker: 'Anti-flicker (raw value)',
};
const GROUPS = {
  framing: ['fov', 'zoom_absolute', 'pan_absolute', 'tilt_absolute'],
  image: ['brightness', 'contrast', 'saturation', 'sharpness', 'gamma', 'hue', 'hdr'],
  exposure: ['auto_exposure', 'exposure_time_absolute', 'white_balance_automatic', 'white_balance_temperature'],
  focus: ['focus_automatic_continuous', 'focus_absolute'],
  other: ['horizontal_flip', 'vertical_screen', 'power_line_frequency', 'anti_flicker'],
};
const ORDER = Object.values(GROUPS).flat();

const FOV_PRESETS = [[65, 'Narrow'], [78, 'Medium'], [95, 'Wide']];
// Names for menu values v4l2-ctl doesn't list. The C200 runs in auto exposure without offering it as a choice.
const MENU_NAMES = { auto_exposure: { 0: 'Auto Mode', 1: 'Manual Mode', 2: 'Shutter Priority Mode', 3: 'Aperture Priority Mode' } };

// Raw values in display units: pan/tilt are in 1/3600 degrees, zoom in hundredths, exposure in 100 µs.
const degrees = value => { const d = Math.round(value / 360) / 10; return `${d > 0 ? '+' : ''}${d}°`; };
const FORMAT = {
  pan_absolute: degrees,
  tilt_absolute: degrees,
  zoom_absolute: value => `${(value / 100).toFixed(2)}×`,
  exposure_time_absolute: value => `${(value / 10).toFixed(1)} ms`,
  white_balance_temperature: value => `${value} K`,
};

const REFRESH_INTERVAL = 5000; // ms; picks up changes made by other apps
const REFRESH_AFTER_CHANGE = 350; // ms; automatic modes can enable or disable other controls

/** What the page knows about the controls. */
export const state = {
  controls: {}, // name -> the server's description; `value` follows the user's changes right away
  layout: '', // which controls the cards were built for
  pending: {}, // name -> the next value to send
  inflight: {}, // name -> true while a request for it is out
  dragging: null, // the slider being dragged; refreshes leave it alone
  refreshing: false,
  timer: 0,
};

/** name -> row widget: { el, update(control), show?(value) } */
export const rows = {};

export const label = name => LABELS[name] || name.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
const formatValue = (name, value) => (FORMAT[name] ? FORMAT[name](value) : String(value));
const cardFor = name => Object.keys(GROUPS).find(group => GROUPS[group].includes(name)) || 'other';
const sortKey = name => { const i = ORDER.indexOf(name); return i < 0 ? ORDER.length : i; };
const isBusy = name => state.dragging === name || name in state.pending || !!state.inflight[name];

// --- Talking to the server ---

/** Set a control. Changes made while a request is out are merged: only the latest is sent next. */
export function queueSet(name, value) {
  if (state.controls[name]) state.controls[name].value = value;
  state.pending[name] = value;
  if (!state.inflight[name]) sendPending(name);
}

async function sendPending(name) {
  state.inflight[name] = true;
  try {
    while (name in state.pending) {
      const value = state.pending[name];
      delete state.pending[name];
      try {
        const reply = await api('/api/set', { name, value });
        if (state.controls[name] && !(name in state.pending)) state.controls[name].value = reply.value;
      } catch (e) {
        toast(`${label(name)}: ${e.message}`);
      }
    }
  } finally {
    state.inflight[name] = false;
  }
  scheduleRefresh();
}

export function scheduleRefresh(delay = REFRESH_AFTER_CHANGE) {
  clearTimeout(state.timer);
  state.timer = setTimeout(refresh, delay);
}

/** Re-read every control from the camera. */
export async function refresh() {
  if (state.refreshing) return scheduleRefresh();
  state.refreshing = true;
  try {
    const cameraState = await api('/api/state');
    setStatus(true, `Connected · ${cameraState.device}`);
    render(cameraState);
  } catch {
    setStatus(false, 'Panel server not reachable. Run c200-ui again.');
  } finally {
    state.refreshing = false;
  }
}

// --- Cards ---

function render(cameraState) {
  const list = cameraState.controls;
  const layout = list.map(c => c.name + (c.ok ? '' : '!')).join(',');
  if (layout !== state.layout) {
    buildCards(list);
    state.layout = layout;
  }
  const failed = list.filter(c => !c.ok);
  showBanner(list.length && failed.length === list.length
    ? `Couldn't read the camera on ${cameraState.device}: ${failed[0].error}` : '');
  for (const control of list) {
    if (isBusy(control.name) && state.controls[control.name]) continue; // Don't undo what the user is doing.
    state.controls[control.name] = control;
    if (rows[control.name]) rows[control.name].update(control);
  }
}

/** (Re)build the cards' rows. Controls the camera doesn't answer are listed in a note instead. */
function buildCards(list) {
  for (const card of document.querySelectorAll('[data-group]')) {
    $('.rows', card).replaceChildren();
    card.hidden = true;
  }
  for (const name of Object.keys(rows)) delete rows[name];

  const missing = [];
  for (const control of [...list].sort((a, b) => sortKey(a.name) - sortKey(b.name))) {
    if (!control.ok) {
      missing.push(label(control.name));
      continue;
    }
    const row = makeRow(control);
    rows[control.name] = row;
    const card = $(`[data-group="${cardFor(control.name)}"]`);
    $('.rows', card).append(row.el);
    card.hidden = false;
  }

  const note = $('#unsupported');
  note.hidden = !missing.length || missing.length === list.length;
  note.textContent = `Not available on this camera: ${missing.join(', ')}`;
  if (!note.hidden) note.closest('[data-group]').hidden = false;
}

function setStatus(ok, text) {
  $('#dot').className = 'dot ' + (ok ? 'ok' : 'bad');
  $('#statusText').textContent = text;
}

function showBanner(text) {
  const banner = $('#banner');
  banner.textContent = text;
  banner.hidden = !text;
}

// --- Row widgets: each returns { el, update(control) }, sliders also show(value) ---

function makeRow(control) {
  if (control.kind === 'fov') return fovRow(control);
  if (control.kind === 'bool') return toggleRow(control);
  if (control.kind === 'menu') return menuRow(control);
  if (control.kind === 'int' && control.min !== undefined && control.max !== undefined) return sliderRow(control);
  return numberRow(control);
}

function sliderRow(control) {
  const { name } = control;
  const id = 'ctl-' + name;
  const output = el('output', { for: id });
  const reset = el('button', { class: 'reset', type: 'button', title: 'Reset to default', 'aria-label': `Reset ${label(name)}` }, '↺');
  const input = el('input', { type: 'range', id, min: control.min, max: control.max, step: control.step || 1 });
  const row = el('div', { class: 'row', title: control.description },
    el('div', { class: 'row-head' }, el('label', { for: id, text: label(name) }), output, reset), input);

  const show = value => {
    input.value = value;
    output.textContent = formatValue(name, value);
    reset.disabled = value === state.controls[name]?.default;
  };
  input.addEventListener('pointerdown', () => { state.dragging = name; });
  input.addEventListener('input', () => { const value = Number(input.value); show(value); queueSet(name, value); });
  reset.addEventListener('click', () => { const value = state.controls[name].default; show(value); queueSet(name, value); });

  return {
    el: row,
    show,
    update(current) {
      show(current.value);
      if (current.inactive) output.textContent = 'Auto'; // An automatic mode controls it.
      input.disabled = !!current.inactive;
      row.classList.toggle('inactive', !!current.inactive);
      reset.hidden = current.default === undefined || !!current.inactive;
    },
  };
}

function toggleRow(control) {
  const input = el('input', { type: 'checkbox', class: 'switch', role: 'switch' });
  const row = el('label', { class: 'row toggle', title: control.description },
    el('span', { class: 'name', text: label(control.name) }), input);
  input.addEventListener('change', () => queueSet(control.name, input.checked));
  return {
    el: row,
    update(current) {
      input.checked = !!current.value;
      input.disabled = !!current.inactive;
      row.classList.toggle('inactive', !!current.inactive);
    },
  };
}

function menuRow(control) {
  const { name } = control;
  const id = 'ctl-' + name;
  const select = el('select', { id });
  const row = el('div', { class: 'row inline', title: control.description }, el('label', { for: id, text: label(name) }), select);
  let items = []; // [value, label] pairs, as shown
  let settable = new Set(); // values the camera accepts
  let current = null;
  let shownItems = '';

  select.addEventListener('change', () => {
    const value = Number(select.value);
    // Some current values can't be set again (the C200's auto exposure), so leaving them is one-way.
    if (!settable.has(current)) {
      const from = (items.find(([v]) => v === current) || [, `value ${current}`])[1];
      const ok = confirm(`Your camera won't let this panel switch ${label(name).toLowerCase()} back to "${from}" afterwards. ` +
        'Unplugging and replugging the camera should restore it.\n\nSwitch anyway?');
      if (!ok) {
        select.value = String(current);
        return;
      }
    }
    current = value;
    queueSet(name, value);
  });

  return {
    el: row,
    update(latest) {
      items = (latest.menu || []).map(([value, text]) => [Number(value), text]);
      settable = new Set(items.map(([value]) => value));
      if (!settable.has(latest.value)) {
        items.unshift([latest.value, (MENU_NAMES[name] || {})[latest.value] || `Value ${latest.value}`]);
      }
      const signature = JSON.stringify(items);
      if (signature !== shownItems) { // Rebuilding the options would close an open dropdown.
        select.replaceChildren(...items.map(([value, text]) => el('option', { value, text })));
        shownItems = signature;
      }
      select.value = String(latest.value);
      current = latest.value;
      select.disabled = !!latest.inactive;
    },
  };
}

function fovRow(control) {
  const custom = el('span', { class: 'custom' });
  const buttons = FOV_PRESETS.map(([fov, text]) => el('button', {
    type: 'button', 'aria-pressed': 'false',
    onclick: () => { press(fov); queueSet(control.name, fov); },
  }, text, el('small', { text: `${fov}°` })));
  const press = value => {
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(FOV_PRESETS[i][0] === value)));
    custom.textContent = FOV_PRESETS.some(([preset]) => preset === value) ? '' : `Custom: ${value}°`;
  };
  const row = el('div', { class: 'row', title: control.description },
    el('div', { class: 'row-head' }, el('label', { text: label(control.name) }), custom),
    el('div', { class: 'seg', role: 'group', 'aria-label': label(control.name) }, ...buttons));
  return { el: row, update: current => press(current.value) };
}

/** A number field, for controls without a usable range (the vendor anti-flicker byte). */
function numberRow(control) {
  const { name } = control;
  const id = 'ctl-' + name;
  const min = control.kind === 'u8' ? 0 : control.min;
  const max = control.kind === 'u8' ? 255 : control.max;
  const input = el('input', { type: 'number', id, step: 1 });
  if (min !== undefined) input.min = min;
  if (max !== undefined) input.max = max;
  const row = el('div', { class: 'row inline', title: control.description }, el('label', { for: id, text: label(name) }), input);

  input.addEventListener('change', () => {
    const value = Number(input.value);
    if (input.value === '' || !Number.isInteger(value) || value < (min ?? -Infinity) || value > (max ?? Infinity)) {
      toast(`${label(name)} must be a whole number${min !== undefined ? ` from ${min} to ${max}` : ''}.`);
      input.value = state.controls[name].value;
      return;
    }
    queueSet(name, value);
  });
  return { el: row, update(current) { if (document.activeElement !== input) input.value = current.value; } };
}

// --- Start ---

export function initControls() {
  $('#refreshBtn').addEventListener('click', () => refresh());
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  const endDrag = () => {
    if (state.dragging) {
      state.dragging = null;
      scheduleRefresh();
    }
  };
  window.addEventListener('pointerup', endDrag);
  window.addEventListener('pointercancel', endDrag);
  setInterval(() => {
    if (!document.hidden && !state.dragging && !Object.keys(state.pending).length) refresh();
  }, REFRESH_INTERVAL);
  refresh();
}
