// Hardware visibility races with a simulated async bridge and deterministic timers.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {fileURLToPath} from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const source = fs.readFileSync(path.join(root, "src/web/shell/features.js"), "utf8");
const settle = async () => { await Promise.resolve(); await Promise.resolve(); };

class ReadingNode {
  children = [];
  text = "";
  title = "";
  hidden = false;
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.text = ""; this.children = children; }
  set textContent(text) { this.replaceChildren(); this.text = text; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(""); }
}

function fixture({session = 1, begin, renderReadings = false} = {}) {
  const requests = [];
  const pauses = [];
  const comparisonPauses = [];
  const lifetimes = [];
  const draws = [];
  const timers = new Map();
  const monitor = new ReadingNode();
  const stamp = new ReadingNode();
  let now = 10000;
  let nextTimer = 0;
  let sessions = 0;
  let focused = true;
  let dialog = false;
  const windowEvents = new Map();
  const context = vm.createContext({
    addEventListener(name, callback) { windowEvents.set(name, callback); },
    document: {hidden: false, hasFocus: () => focused, querySelector: () => dialog, addEventListener() {},
      createElement: () => new ReadingNode()},
    Date: class extends Date { static now() { return now; } },
    el: id => id === "sample-time" ? stamp : monitor,
    api: {
      begin_hardware() { sessions++; return begin ? begin() : Promise.resolve(session); },
      hardware_status(generation, currentSession, revision, focused) {
        return new Promise((resolve, reject) => {
          requests.push({generation, session: currentSession, revision, focused, resolve, reject});
        });
      },
      suspend_monitor_comparison(...args) { comparisonPauses.push(args); return Promise.resolve(); },
      pause_hardware(generation, currentSession) {
        pauses.push({generation, session: currentSession});
        return Promise.resolve();
      }
    },
    setTimeout(callback, delay) {
      const id = ++nextTimer;
      timers.set(id, {callback, delay});
      return id;
    },
    clearTimeout(id) { timers.delete(id); }
  });
  context.window = context;
  context.monitorComparison = {lifetime: (...args) => lifetimes.push(args), sampleToken: () => 0, observe() {}};
  vm.runInContext(source, context, {filename: "shell/features.js"});
  if (!renderReadings) context.showHardware = data => { draws.push(data); monitor.hidden = false; };
  const visible = value => {
    context.document.hidden = !value;
    context.syncMonitor();
  };
  return {context, requests, pauses, comparisonPauses, lifetimes, draws, timers, monitor, stamp, visible,
    setNow(value) { now = value; },
    get sessions() { return sessions; },
    focus(value) { focused = value; windowEvents.get(value ? "focus" : "blur")(); },
    dialog(value) { dialog = value; context.syncMonitor(); },
    runTimer() {
      assert.equal(timers.size, 1);
      const [id, timer] = [...timers][0];
      timers.delete(id);
      assert.equal(timer.delay, 2000);
      timer.callback();
    }};
}

const results = [];
async function test(name, run) {
  try {
    await run();
    results.push("PASS " + name);
  } catch (error) {
    results.push("FAIL " + name + "\n" + (error.stack || error));
    process.exitCode = 1;
  }
}

await test("one renderer handshake and one in-flight sample per visible generation", async () => {
  const f = fixture();
  await Promise.all([f.context.startMonitor(), f.context.startMonitor()]);
  assert.equal(f.sessions, 1);
  assert.equal(f.requests.length, 1);
  f.context.syncMonitor();
  f.context.sampleHardware();
  assert.equal(f.requests.length, 1);
  f.requests[0].resolve({sample: "first"});
  await settle();
  assert.equal(f.draws.length, 1);
  f.runTimer();
  assert.equal(f.requests.length, 2);
  f.context.sampleHardware();
  assert.equal(f.requests.length, 2);
  assert.equal(f.timers.size, 0);
  f.requests[1].resolve({sample: "second"});
  await settle();
  assert.equal(f.timers.size, 1);
});

await test("a result arriving while hidden is discarded without restarting polling", async () => {
  const f = fixture();
  await f.context.startMonitor();
  f.visible(false);
  assert.deepEqual(f.pauses, [{generation: 2, session: 1}]);
  f.requests[0].resolve({sample: "before-hide"});
  await settle();
  assert.equal(f.draws.length, 0);
  assert.equal(f.timers.size, 0);
});

await test("restore immediately requests fresh data while the old sample is pending", async () => {
  const f = fixture();
  await f.context.startMonitor();
  f.visible(false);
  f.visible(true);
  assert.deepEqual(f.requests.map(r => r.generation), [1, 3]);
  f.requests[1].resolve({sample: "after-restore"});
  await settle();
  f.requests[0].resolve({sample: "before-hide"});
  await settle();
  assert.deepEqual(f.draws, [{sample: "after-restore"}]);
  assert.equal(f.timers.size, 1);
});

await test("an old rejection cannot hide a fresh result or schedule another timer", async () => {
  const f = fixture();
  await f.context.startMonitor();
  f.visible(false);
  f.visible(true);
  f.requests[1].resolve({sample: "after-restore"});
  await settle();
  f.requests[0].reject(new Error("old renderer request failed"));
  await settle();
  assert.equal(f.monitor.hidden, false);
  assert.equal(f.timers.size, 1);
});

await test("a queued timer from before hiding cannot start another current sample", async () => {
  const f = fixture();
  await f.context.startMonitor();
  f.requests[0].resolve({sample: "first"});
  await settle();
  const oldTimer = [...f.timers.values()][0].callback;
  f.visible(false);
  f.visible(true);
  oldTimer();
  assert.equal(f.requests.length, 2);
  assert.equal(f.timers.size, 0);
});

await test("native and document visibility events agree without duplicate transitions", async () => {
  const f = fixture();
  await f.context.startMonitor();
  await f.context.desktopEvent({type: "visibility", visible: false});
  f.visible(false);
  f.visible(true);
  assert.equal(f.pauses.length, 1);
  assert.equal(f.requests.length, 1);
  await f.context.desktopEvent({type: "visibility", visible: true});
  assert.deepEqual(f.requests.map(r => r.generation), [1, 3]);
});

await test("blur cancels only comparison and does not change the passive sample loop", async () => {
  const f = fixture();
  await f.context.syncMonitor();
  await settle();
  const before = f.requests[0];
  f.focus(false);
  assert.equal(f.pauses.length, 0);
  assert.deepEqual(f.comparisonPauses, [[before.generation, before.session, before.revision + 1]]);
  assert.deepEqual(f.lifetimes.at(-1), [null, null, before.revision + 1]);
  before.resolve({sample: "arrived after blur"});
  await settle();
  assert.equal(f.draws.length, 1);
  f.runTimer();
  const background = f.requests[1];
  assert.equal(background.generation, before.generation);
  assert.equal(background.focused, false);
  assert.equal(background.revision, before.revision + 1);
  background.resolve({sample: "background"});
  await settle();
  assert.equal(f.draws.length, 2);
  f.focus(true);
  assert.equal(f.requests.length, 2);
  assert.deepEqual(f.lifetimes.at(-1), [before.generation, before.session, before.revision + 2]);
  f.runTimer();
  assert.equal(f.requests[2].revision, before.revision + 2);
  assert.equal(f.requests[2].focused, true);
  assert.equal(f.sessions, 1);
});

await test("an overlay does not suspend passive sampling but clears comparison state", async () => {
  const f = fixture();
  await f.context.startMonitor();
  f.dialog(true);
  assert.equal(f.pauses.length, 0);
  assert.equal(f.comparisonPauses.length, 1);
  f.requests[0].resolve({sample: "under dialog"});
  await settle();
  assert.equal(f.draws.length, 1);
  f.dialog(false);
  f.runTimer();
  assert.equal(f.requests[1].generation, f.requests[0].generation);
  assert.equal(f.requests[1].focused, true);
});

await test("a genuinely hidden monitor clears readings and resumes with only fresh data", async () => {
  const f = fixture({renderReadings: true});
  const sample = (observed, temperature, gpuTemperature) => ({
    gpu: [{name: "GPU", temperature: gpuTemperature}],
    sampleMs: 20,
    expiresAt: observed + 5000,
    sensorSnapshot: {status: "available", observed_at_ms: observed, metrics: [
      {target: "system.thermal_zone", metric: "temperature", status: "available", value: temperature}
    ]}
  });
  // Supply the timing object used by the full desktop renderer, but retain
  // production showHardware, focus handlers and expiry/poll timers.
  f.context.sessionTimings = {};
  await f.context.startMonitor();
  f.requests[0].resolve(sample(10000, 55, 48));
  await settle();
  assert.match(f.monitor.textContent, /55\.0 ℃/);
  assert.match(f.monitor.textContent, /48 ℃/);
  assert.match(f.stamp.title, /20 ms/);
  assert.equal(f.timers.size, 2);

  f.visible(false);
  assert.equal(f.context.document.hidden, true);
  assert.equal(f.monitor.hidden, false);
  assert.equal(f.stamp.textContent, "后台采样中");
  assert.doesNotMatch(f.monitor.textContent, /55\.0 ℃|48 ℃/);
  assert.equal(f.stamp.title, "");
  f.setNow(30000);
  assert.doesNotMatch(f.monitor.textContent, /55\.0 ℃|48 ℃/);
  assert.equal(f.requests.length, 1);
  assert.equal(f.pauses.length, 1);
  assert.equal(f.timers.size, 0);

  f.visible(true);
  assert.equal(f.requests.length, 2);
  assert.match(f.monitor.textContent, /正在读取/);
  f.requests[1].resolve(sample(30000, 62, 51));
  await settle();
  assert.match(f.monitor.textContent, /62\.0 ℃/);
  assert.match(f.monitor.textContent, /51 ℃/);
  assert.doesNotMatch(f.monitor.textContent, /55\.0 ℃|48 ℃/);
  assert.equal(f.timers.size, 2);
});

await test("a reloaded renderer negotiates a new session with its own generation", async () => {
  const old = fixture({session: 7});
  await old.context.startMonitor();
  old.visible(false);
  old.visible(true);
  const fresh = fixture({session: 8});
  await fresh.context.startMonitor();
  assert.equal(fresh.requests[0].generation, 1);
  assert.equal(fresh.requests[0].session, 8);
});

await test("visibility changes during the initial handshake are applied when it returns", async () => {
  let ready;
  const f = fixture({begin: () => new Promise(resolve => { ready = resolve; })});
  const starting = f.context.startMonitor();
  f.visible(false);
  ready(12);
  await starting;
  assert.equal(f.requests.length, 0);
  assert.deepEqual(f.pauses, [{generation: 1, session: 12}]);
  f.visible(true);
  assert.equal(f.requests[0].generation, 2);
  assert.equal(f.requests[0].session, 12);
});

console.log(results.join("\n"));
if (process.exitCode) console.error("\nHardware monitor lifecycle tests failed.");
