// SPDX-License-Identifier: Apache-2.0
// Small helpers the other modules share: DOM shortcuts, the server API and the toast.

export const $ = (selector, root = document) => root.querySelector(selector);

export const clamp = (value, min, max) => Math.min(max ?? value, Math.max(min ?? value, value));

/**
 * Create an element. `props` sets attributes, except: `class` (className), `text` (textContent)
 * and `on<event>` (an event listener). Children may be nodes or strings; null ones are skipped.
 */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children.filter(child => child != null));
  return node;
}

// The server makes a new random token at every start and puts it in this page's URL (?token=).
// Every /api request has to carry it; other programs on the computer don't know it.
const TOKEN = new URLSearchParams(location.search).get('token') || '';

/** An /api address with the token added, for fetch() and for <img> sources alike. */
export function apiUrl(path) {
  return `${path}${path.includes('?') ? '&' : '?'}token=${encodeURIComponent(TOKEN)}`;
}

/** GET `path`, or POST `body` as JSON to it. Resolves to the JSON reply; rejects with the server's error. */
export async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  const response = await fetch(apiUrl(path), options);
  let data = {};
  try { data = await response.json(); } catch {}
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

let toastTimer = 0;

/** Show a short message at the bottom of the page for a few seconds. */
export function toast(message) {
  const box = $('#toast');
  box.textContent = message;
  box.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove('show'), 4500);
}
