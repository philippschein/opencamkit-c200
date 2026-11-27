// SPDX-License-Identifier: Apache-2.0
// Starts each part of the panel. URL parameters (set by the app window, see window.py):
//   ?app      hide the page header; the window has its own title bar
//   ?preview  start the live preview right away

import { initBackground } from './background.js';
import { initControls, refresh } from './controls.js';
import { initFraming } from './framing.js';
import { initPreview, startPreview } from './preview.js';

const params = new URLSearchParams(location.search);
if (params.has('app')) document.documentElement.classList.add('app');

initFraming();
initPreview();
if (params.has('preview')) startPreview();
initBackground();
initControls();

// The app window's refresh button calls this.
window.c200 = { refresh };
