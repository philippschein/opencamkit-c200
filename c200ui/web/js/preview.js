// SPDX-License-Identifier: Apache-2.0
// The live preview: an <img> showing the server's MJPEG stream. That's the camera itself, or the
// virtual camera's output while background effects run.

import { $, api, apiUrl } from './util.js';

const image = $('#preview');
const message = $('#stageMsg');
const messageText = $('#stageText');
const startButton = $('#startBtn');
const stopButton = $('#stopBtn');

let previewOn = false;
let firstFrameTimer = 0;

export const isPreviewOn = () => previewOn;

export function startPreview() {
  endPreview();
  previewOn = true;
  showMessage('Starting preview…');
  image.src = apiUrl('/api/preview.mjpg?t=' + Date.now());
  // Not every browser engine fires `load` for multipart images, so watch for the first frame instead.
  firstFrameTimer = setInterval(() => {
    if (!previewOn || !image.naturalWidth) return;
    clearInterval(firstFrameTimer);
    image.hidden = false;
    message.hidden = true;
    stopButton.hidden = false;
  }, 150);
}

export function stopPreview() {
  endPreview(true);
  showMessage('Live preview is off.', 'Start preview');
}

/** Stop showing the stream. With `releaseCamera`, also tell the server to end it and free the camera. */
function endPreview(releaseCamera = false) {
  // Some browser engines keep a multipart stream open after `src` is removed, so the server ends it.
  if (releaseCamera && previewOn) api('/api/preview/stop', {}).catch(() => {});
  previewOn = false;
  clearInterval(firstFrameTimer);
  image.removeAttribute('src');
  stopButton.hidden = true;
}

/** Show `text` over the preview area, with an optional button labelled `buttonText`. */
function showMessage(text, buttonText) {
  image.hidden = true;
  message.hidden = false;
  messageText.textContent = text;
  startButton.hidden = !buttonText;
  if (buttonText) startButton.textContent = buttonText;
}

export function initPreview() {
  image.addEventListener('error', async () => {
    if (!previewOn) return;
    endPreview();
    let reason = '';
    try { reason = (await api('/api/preview-error')).error; } catch {}
    showMessage(`${reason || "Couldn't start the preview."} The controls still work.`, 'Try again');
  });
  startButton.addEventListener('click', startPreview);
  stopButton.addEventListener('click', stopPreview);
  window.addEventListener('pagehide', () => endPreview());
}
