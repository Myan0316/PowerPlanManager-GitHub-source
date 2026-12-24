import assert from "node:assert/strict";
import test from "node:test";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const js = readFileSync(new URL("../../../src/web/monitoring/monitor-cpu-history.js", import.meta.url), "utf8");
const window = {document: {getElementById: () => null}};
window.window = window;
vm.runInNewContext(js, window);
const create = () => window.createMonitorCpuHistory();
const point = (at, value, source = "windows.system_times") => ({
  cpuHistoryBasis: "single_group_system_times", expiresAt: at + 5000, sensorSnapshot: {
    status: "available", observed_at_ms: at, metrics: [{
      target: "cpu.total", metric: "utilization", source, status: "available",
      observed_at_ms: at, unit: "%", value,
    }],
  },
});
const count = view => view.points.length;

test("only fresh unique observations, including 0 and 100", () => {
  const model = create();
  assert.equal(model.observe(point(10000, 0), 10001, 9999).state, "ready");
  assert.equal(model.observe(point(10000, 0), 12000, 11999).state, "duplicate");
  assert.equal(count(model.view()), 1);
  assert.equal(model.view().points[0].value, 0);
  assert.equal(model.observe(point(14000, 100), 14002, 14000).state, "ready");
  assert.equal(count(model.view()), 2);
  assert.equal(model.view().points.at(-1).value, 100);
  assert.equal(model.observe(point(16000, 100), 16002, 16000).state, "ready");
  assert.equal(count(model.view()), 3);
});

test("fixed count and retention through the existing expiry deadline", () => {
  const fast = create();
  for (let i = 0; i < 120; i++) fast.observe(point(10000+i*100, 50), 10000+i*100, 10000+i*100);
  assert.equal(count(fast.view()), 60);
  const slow = create();
  for (let i = 0; i < 130; i++) slow.observe(point(10000+i*3000, 50), 10000+i*3000, 10000+i*3000);
  const rows = slow.view().points;
  assert.ok(rows.length < 60 && rows.length > 2);
  assert.ok(rows.at(-1).at + 5000 - rows[0].at <= 120000);
});

test("unverified current scope, provider, missing or expired read clears history", () => {
  for (const [packet, state] of [
    [null, "missing"],
    [{...point(12000, 25), cpuHistoryBasis: undefined}, "source"],
    [{...point(12000, 25), cpuHistoryBasis: "unverified_scope"}, "source"],
    [{...point(12000, 25), cpuHistoryBasis: "unverified_delta"}, "missing"],
    [point(12000, 25, "different_provider"), "source"],
    [point(12000, 101), "unverified"],
    [point(7000, 20), "expired"],
  ]) {
    const model = create();
    model.observe(point(10000, 15), 10000, 10000);
    const viewed = model.observe(packet, 12000, 12000);
    assert.equal(viewed.state, state);
    assert.equal(count(viewed), 0);
  }
});

test("receipt chronology, duplicate conflicts and reset cannot seed a stale list", () => {
  const model = create();
  model.observe(point(10000, 15), 10000, 10000);
  assert.equal(model.observe(point(10000, 17), 11000, 11000).state, "unverified");
  assert.equal(count(model.observe(point(10000, 15), 11001, 11000)), 0);
  assert.equal(model.observe(point(11500, 15), 12000, 11999).state, "time");
  assert.equal(model.observe(point(12010, 15), 12000, 11999).state, "time");
  assert.equal(model.observe(point(11999, 15), 11999, 11990).state, "time");
  assert.equal(count(model.observe(point(12001, 15), 12001, 12000)), 1);
  model.clear("expired");
  assert.equal(count(model.observe(point(12001, 15), 13000, 12990)), 0);
});

test("ambiguous metrics cannot be substituted for CPU utilization", () => {
  const model = create();
  const sample = point(10000, 20);
  sample.sensorSnapshot.metrics.push({...sample.sensorSnapshot.metrics[0], value:25});
  assert.equal(model.observe(sample, 10000, 10000).state, "missing");
  const thermal = point(11000, 60);
  thermal.sensorSnapshot.metrics[0] = {...thermal.sensorSnapshot.metrics[0], target:"system.thermal_zone"};
  assert.equal(model.observe(thermal, 11000, 11000).state, "missing");
});

test("chart projection uses recorded time and a fixed 0–100 scale without interpolation", () => {
  const project = points => JSON.parse(JSON.stringify(window.projectMonitorCpuHistory(points)));
  assert.deepEqual(project([]), []);
  assert.deepEqual(project([{at: 18000, value: 0}]), [{x: 160, y: 53}]);
  assert.deepEqual(project([
    {at: 10000, value: 0}, {at: 12000, value: 100}, {at: 18000, value: 50},
  ]), [{x: 4, y: 53}, {x: 82, y: 7}, {x: 316, y: 30}]);
});
