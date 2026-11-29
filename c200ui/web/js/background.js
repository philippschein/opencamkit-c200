// SPDX-License-Identifier: Apache-2.0
// The Background card: the virtual camera switch, the effect and its settings, and the
// replacement images. Changes show right away and are sent to the server one request at a time.

import { $, api, apiUrl, el, toast } from './util.js';
import { state } from './controls.js';
import { isPreviewOn, startPreview } from './preview.js';

const card = $('#bgCard');
const vcamSwitch = $('#vcamSwitch');
const blurSlider = $('#bgBlur');
const dimSlider = $('#bgDim');
const qualitySelect = $('#bgQuality');
const colorInput = $('#bgColor');

const POLL_ACTIVE = 1000; // ms, while the engine starts or runs (for its fps)
const POLL_IDLE = 5000; // ms

const bg = {
  info: null, // the server's last description (see BackgroundEffects.describe)
  pending: null, // settings changes waiting to be sent, merged
  sending: false,
  pollTimer: 0,
  imagesShown: '', // which image list the tiles were built for
};

const percent = fraction => `${Math.round(fraction * 100)}%`;

// --- Talking to the server ---

/** Change settings: shown at once, sent in the background. */
function setBackground(changes) {
  if (!bg.info) return;
  Object.assign(bg.info.settings, changes);
  render(bg.info);
  bg.pending = { ...(bg.pending || {}), ...changes };
  if (!bg.sending) sendPending();
}

async function sendPending() {
  bg.sending = true;
  try {
    while (bg.pending) {
      const changes = bg.pending;
      bg.pending = null;
      try { render(await api('/api/background', changes)); }
      catch (e) { toast(`Background: ${e.message}`); }
    }
  } finally {
    bg.sending = false;
  }
}

async function poll() {
  clearTimeout(bg.pollTimer);
  if (!document.hidden && !bg.sending) {
    try { render(await api('/api/background')); } catch {}
  }
  const engineState = bg.info?.status?.state;
  const busy = engineState === 'starting' || engineState === 'running' || bg.info?.available === null;
  bg.pollTimer = setTimeout(poll, busy ? POLL_ACTIVE : POLL_IDLE);
}

async function uploadImage(file) {
  if (!file) return;
  try {
    const response = await fetch(apiUrl('/api/background/upload'), {
      method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    setBackground({ image: data.key });
  } catch (e) {
    toast(`Background image: ${e.message}`);
  }
}

// --- Showing it ---

function render(info) {
  const wasActive = bg.info ? bg.info.active : null;
  bg.info = info;
  const settings = info.settings;
  const usable = info.available === true;

  card.hidden = false;
  vcamSwitch.checked = settings.enabled;
  vcamSwitch.disabled = !usable;
  $('#vcamSub').textContent = info.vcamName ? `Shows up in video apps as “${info.vcamName}”` : '';
  for (const button of document.querySelectorAll('#bgModes button')) {
    button.setAttribute('aria-pressed', String(button.dataset.mode === settings.mode));
    button.disabled = !usable;
  }
  for (const row of card.querySelectorAll('[data-for]')) row.hidden = row.dataset.for !== settings.mode;
  if (state.dragging !== blurSlider.id) blurSlider.value = Math.round(settings.blur * 100);
  if (state.dragging !== dimSlider.id) dimSlider.value = Math.round(settings.dim * 100);
  $('#bgBlurOut').textContent = percent(settings.blur);
  $('#bgDimOut').textContent = percent(settings.dim);
  qualitySelect.value = settings.quality;
  qualitySelect.disabled = !usable;
  if (document.activeElement !== colorInput) colorInput.value = settings.color;
  renderImages(info.images, settings.image);
  renderStatus(info, usable);

  // The engine takes the camera over: switch the preview between its output and the plain camera.
  if (wasActive !== null && wasActive !== info.active && isPreviewOn()) startPreview();
}

function renderStatus(info, usable) {
  const engine = info.status;
  let status = '';
  let note = '';
  let problem = false;
  if (info.available === null) {
    status = 'Checking…';
  } else if (!usable) {
    note = info.reason;
    problem = true;
  } else if (engine.state === 'starting') {
    status = 'Starting…';
  } else if (engine.state === 'running') {
    status = engine.mode === 'off'
      ? `Camera only · ${Math.round(engine.fps)} fps`
      : `${engine.model} on ${engine.device} · ${Math.round(engine.fps)} fps`;
  } else if (engine.state === 'error') {
    note = engine.error;
    problem = true;
  }
  if (!note) {
    note = info.active ? `Pick “${info.vcamName}” as the camera in your video app.`
      : 'Turn on the virtual camera to use the effect in video calls.';
  }
  $('#bgStatus').textContent = status;
  $('#bgNote').textContent = note;
  $('#bgNote').classList.toggle('bad', problem);
  $('#vcamBadge').hidden = !info.active;
}

/** The image tiles, plus a "+" tile to add your own. Rebuilt only when the list changes. */
function renderImages(images, selected) {
  const box = $('#bgImages');
  const signature = JSON.stringify(images);
  if (signature !== bg.imagesShown) {
    bg.imagesShown = signature;
    const tiles = images.map(image => el('button', {
      type: 'button', class: 'thumb', title: image.label, 'data-key': image.key, 'aria-pressed': 'false',
      onclick: () => setBackground({ image: image.key }),
    }, el('img', { src: apiUrl(`/api/background/image?key=${encodeURIComponent(image.key)}`), alt: image.label, loading: 'lazy' })));
    const fileInput = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: '' });
    fileInput.addEventListener('change', () => {
      uploadImage(fileInput.files[0]);
      fileInput.value = '';
    });
    tiles.push(el('label', { class: 'thumb add', title: 'Use your own image' }, '+', fileInput));
    box.replaceChildren(...tiles);
  }
  for (const tile of box.querySelectorAll('[data-key]')) tile.setAttribute('aria-pressed', String(tile.dataset.key === selected));
}

// --- Start ---

export function initBackground() {
  vcamSwitch.addEventListener('change', () => setBackground({ enabled: vcamSwitch.checked }));
  for (const button of document.querySelectorAll('#bgModes button')) {
    button.addEventListener('click', () => {
      const changes = { mode: button.dataset.mode };
      // Picking an effect turns the virtual camera on; Off keeps it running with the plain picture.
      if (changes.mode !== 'off' && !bg.info.settings.enabled) changes.enabled = true;
      setBackground(changes);
    });
  }
  for (const [slider, setting] of [[blurSlider, 'blur'], [dimSlider, 'dim']]) {
    slider.addEventListener('pointerdown', () => { state.dragging = slider.id; });
    slider.addEventListener('input', () => setBackground({ [setting]: Number(slider.value) / 100 }));
  }
  qualitySelect.addEventListener('change', () => setBackground({ quality: qualitySelect.value }));
  colorInput.addEventListener('input', () => setBackground({ color: colorInput.value }));
  poll();
}
