// Tiny DOM helpers. All dynamic text goes through text nodes (never innerHTML).

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") el.className = value;
      else if (key === "dataset") Object.assign(el.dataset, value);
      else if (key === "style" && typeof value === "object") Object.assign(el.style, value);
      else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2).toLowerCase(), value);
      else if (value === true) el.setAttribute(key, "");
      else el.setAttribute(key, String(value));
    }
  }
  append(el, children);
  return el;
}

export function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

export function replace(el, ...children) {
  el.replaceChildren();
  append(el, children);
  return el;
}

/** Run a DOM rebuild while keeping page scroll and nested scroll offsets stable. */
export function keepScroll(fn, scrollers = []) {
  const y = window.scrollY;
  const offsets = scrollers.map((el) => (el ? el.scrollTop : 0));
  fn();
  scrollers.forEach((el, i) => { if (el) el.scrollTop = offsets[i]; });
  if (Math.abs(window.scrollY - y) > 1) window.scrollTo(window.scrollX, y);
}

/**
 * Keyed child reconciliation: keep existing elements (and their focus / hover state), create
 * missing ones, drop stale ones and only move nodes that are out of order.
 * @param entries array of [key, create(): Element, update(el): void]
 */
export function reconcile(parent, entries, cache) {
  const wanted = new Set();
  entries.forEach(([key, create, update], index) => {
    wanted.add(key);
    let el = cache.get(key);
    if (!el) {
      el = create();
      cache.set(key, el);
    }
    update(el);
    if (parent.children[index] !== el) parent.insertBefore(el, parent.children[index] || null);
  });
  for (const [key, el] of [...cache]) {
    if (!wanted.has(key)) {
      el.remove();
      cache.delete(key);
    }
  }
  while (parent.children.length > entries.length) parent.lastElementChild.remove();
}
