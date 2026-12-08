// Minimal DOM used by the repeatable T001 interaction tests.
// It intentionally implements only the APIs used by src/web/*.js.
export class FakeDocument {
  constructor() {
    this._ids = new Map();
    this.activeElement = null;
    this.documentElement = new FakeNode(this, "html");
    this.body = new FakeNode(this, "body");
    this.body.parentNode = this.documentElement;
    this.documentElement.children.push(this.body);
  }
  createElement(tag) { return new FakeNode(this, tag); }
  createTextNode(text) { return new FakeText(text); }
  createDocumentFragment() { return new FakeFragment(this); }
  getElementById(id) { return this._ids.get(String(id)) || null; }
  registerTree(node) {
    if (!(node instanceof FakeNode)) return;
    if (node.id) this._ids.set(node.id, node);
    for (const child of node.children) this.registerTree(child);
  }
  unregisterTree(node) {
    if (!(node instanceof FakeNode)) return;
    if (node.id && this._ids.get(node.id) === node) this._ids.delete(node.id);
    for (const child of node.children) this.unregisterTree(child);
  }
  querySelector(selector) { return query(this.body, selector, true); }
  querySelectorAll(selector) { return query(this.body, selector, false); }
}

export class FakeNode {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.listeners = new Map();
    this.attributes = new Map();
    this.dataset = {};
    this.style = {setProperty() {}, removeProperty() {}};
    this._id = "";
    this._className = "";
    this._text = "";
    this._value = "";
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.open = false;
    this.inert = false;
    this.type = "";
    this.min = undefined;
    this.max = undefined;
    this.step = undefined;
  }
  get id() { return this._id; }
  set id(value) {
    if (this._id && this.ownerDocument._ids.get(this._id) === this) {
      this.ownerDocument._ids.delete(this._id);
    }
    this._id = String(value ?? "");
    if (this._id && this.isConnected()) this.ownerDocument._ids.set(this._id, this);
  }
  get className() { return this._className; }
  set className(value) { this._className = String(value ?? ""); }
  get value() { return this._value; }
  set value(value) { this._value = String(value ?? ""); }
  get classList() {
    const node = this;
    const parts = () => node._className.split(/\s+/).filter(Boolean);
    return {
      add(...names) { node._className = [...new Set([...parts(), ...names])].join(" "); },
      remove(...names) { node._className = parts().filter(item => !names.includes(item)).join(" "); },
      contains(name) { return parts().includes(name); },
      toggle(name, force) {
        const has = parts().includes(name);
        const want = force === undefined ? !has : !!force;
        if (want && !has) this.add(name);
        if (!want && has) this.remove(name);
        return want;
      }
    };
  }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
  set textContent(value) {
    for (const child of this.children) this.ownerDocument.unregisterTree(child);
    this.children = [];
    this._text = String(value ?? "");
  }
  get firstChild() { return this.children[0] || null; }
  get childNodes() { return this.children; }
  isConnected() {
    let node = this;
    while (node) {
      if (node === this.ownerDocument.documentElement) return true;
      node = node.parentNode;
    }
    return false;
  }
  append(...nodes) {
    for (const raw of nodes) {
      if (raw === null || raw === undefined) continue;
      if (raw instanceof FakeFragment) {
        this.append(...raw.children.slice());
        continue;
      }
      const node = raw instanceof FakeNode || raw instanceof FakeText
        ? raw : new FakeText(String(raw));
      if (node.parentNode) node.parentNode._removeChild(node);
      this.children.push(node);
      node.parentNode = this;
      if (this.isConnected()) this.ownerDocument.registerTree(node);
    }
  }
  appendChild(node) { this.append(node); return node; }
  _removeChild(node) {
    const index = this.children.indexOf(node);
    if (index < 0) return;
    this.ownerDocument.unregisterTree(node);
    this.children.splice(index, 1);
    node.parentNode = null;
  }
  replaceChildren(...nodes) {
    for (const child of this.children.slice()) this._removeChild(child);
    this._text = "";
    this.append(...nodes);
  }
  remove() { this.parentNode?._removeChild(this); }
  setAttribute(name, value) {
    const text = String(value);
    this.attributes.set(name, text);
    if (name === "id") this.id = text;
    else if (name === "class") this.className = text;
    else if (name === "hidden") this.hidden = true;
    else if (name === "disabled") this.disabled = true;
    else if (name.startsWith("data-")) {
      this.dataset[name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = text;
    }
  }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  hasAttribute(name) { return this.attributes.has(name); }
  removeAttribute(name) {
    this.attributes.delete(name);
    if (name === "hidden") this.hidden = false;
    if (name === "disabled") this.disabled = false;
    if (name.startsWith("data-")) {
      delete this.dataset[name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())];
    }
  }
  addEventListener(type, listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(listener);
  }
  removeEventListener(type, listener) {
    this.listeners.set(type, (this.listeners.get(type) || []).filter(item => item !== listener));
  }
  dispatchEvent(event) {
    const detail = event;
    detail.target ||= this;
    detail.currentTarget = this;
    if (detail.defaultPrevented === undefined) detail.defaultPrevented = false;
    if (typeof detail.preventDefault !== "function") {
      detail.preventDefault = function () { this.defaultPrevented = true; };
    }
    if (typeof detail.stopPropagation !== "function") detail.stopPropagation = function () {};
    const handler = this["on" + detail.type];
    if (typeof handler === "function") handler.call(this, detail);
    for (const listener of (this.listeners.get(detail.type) || []).slice()) {
      listener.call(this, detail);
    }
    return !detail.defaultPrevented;
  }
  click() {
    if (this.disabled) return false;
    this.dispatchEvent({type: "click"});
    return true;
  }
  focus() { this.ownerDocument.activeElement = this; }
  blur() { if (this.ownerDocument.activeElement === this) this.ownerDocument.activeElement = null; }
  querySelector(selector) { return query(this, selector, true); }
  querySelectorAll(selector) { return query(this, selector, false); }
  closest(selector) {
    let node = this;
    while (node) {
      if (matches(node, selector)) return node;
      node = node.parentNode;
    }
    return null;
  }
  showModal() { this.open = true; }
  close() {
    if (!this.open) return;
    this.open = false;
    this.dispatchEvent({type: "close"});
  }
  getBoundingClientRect() { return {width: 860, height: 630, top: 0, left: 0}; }
  scrollIntoView() {}
  cloneNode(deep = false) {
    const clone = new FakeNode(this.ownerDocument, this.tagName);
    clone._id = this._id;
    clone._className = this._className;
    clone._text = this._text;
    for (const [name, value] of this.attributes) clone.attributes.set(name, value);
    Object.assign(clone.dataset, this.dataset);
    clone.value = this.value;
    clone.checked = this.checked;
    clone.disabled = this.disabled;
    clone.hidden = this.hidden;
    clone.open = this.open;
    clone.inert = this.inert;
    clone.type = this.type;
    clone.min = this.min;
    clone.max = this.max;
    clone.step = this.step;
    if (deep) {
      for (const child of this.children) clone.append(child.cloneNode(true));
    }
    return clone;
  }
}

export class FakeText {
  constructor(text) {
    this.nodeType = 3;
    this._text = String(text ?? "");
    this.parentNode = null;
  }
  get textContent() { return this._text; }
  set textContent(value) { this._text = String(value ?? ""); }
  cloneNode() { return new FakeText(this._text); }
}

export class FakeFragment {
  constructor(document) {
    this.ownerDocument = document;
    this.children = [];
  }
  append(...nodes) {
    for (const raw of nodes) {
      if (raw === null || raw === undefined) continue;
      const node = raw instanceof FakeNode || raw instanceof FakeText || raw instanceof FakeFragment
        ? raw : new FakeText(String(raw));
      if (node instanceof FakeFragment) {
        this.append(...node.children.slice());
        continue;
      }
      if (node.parentNode) {
        const index = node.parentNode.children.indexOf(node);
        if (index >= 0) node.parentNode.children.splice(index, 1);
      }
      this.children.push(node);
      node.parentNode = this;
    }
  }
  get firstChild() { return this.children[0] || null; }
  _removeChild(node) {
    const index = this.children.indexOf(node);
    if (index >= 0) this.children.splice(index, 1);
    node.parentNode = null;
  }
  cloneNode() {
    const clone = new FakeFragment(this.ownerDocument);
    for (const child of this.children) clone.append(child.cloneNode(true));
    return clone;
  }
}

function classMatches(node, name) { return node.classList.contains(name); }

function matches(node, selector) {
  if (!(node instanceof FakeNode)) return false;
  selector = selector.trim();
  if (selector.startsWith(".")) return classMatches(node, selector.slice(1));
  if (selector.startsWith("#")) return node.id === selector.slice(1);
  const attribute = selector.match(/^\[([^=\]]+)(?:="?([^"\]]*)"?)?\]$/);
  if (attribute) {
    if (!node.hasAttribute(attribute[1])) return false;
    return attribute[2] === undefined || node.getAttribute(attribute[1]) === attribute[2];
  }
  return node.tagName === selector.toUpperCase();
}

function query(root, selector, first) {
  const found = [];
  function walk(node) {
    for (const child of node.children) {
      if (!(child instanceof FakeNode)) continue;
      if (matches(child, selector)) {
        found.push(child);
        if (first) return true;
      }
      if (walk(child) && first) return true;
    }
    return false;
  }
  walk(root);
  return first ? (found[0] || null) : found;
}
