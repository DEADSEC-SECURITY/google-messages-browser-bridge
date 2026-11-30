const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../bridge/console/console.js"), "utf8");

async function consoleWith(pairingResponse) {
  const elements = new Map();
  const destinations = [];
  const fetches = [];
  vm.runInNewContext(source, {
    AbortSignal,
    document: {
      getElementById(id) {
        const element = {
          dataset: {},
          addEventListener(name, listener) { this[name] = listener; },
        };
        elements.set(id, element);
        return element;
      },
    },
    async fetch(path, options) {
      fetches.push([path, options]);
      if (path === "status") return {ok: true, json: async () => ({connected: false, busy: false})};
      return pairingResponse;
    },
    setInterval() {},
    window: {
      addEventListener() {},
      location: {replace: (destination) => destinations.push(destination)},
    },
  });
  await new Promise(setImmediate);
  return {elements, destinations, fetches};
}

test("an expired proxy session starts top-level sign-in without following the POST redirect", async () => {
  const {elements, destinations, fetches} = await consoleWith({type: "opaqueredirect", ok: false});
  await elements.get("start").click();
  assert.equal(fetches[1][0], "session");
  assert.equal(fetches[1][1].method, "POST");
  assert.equal(fetches[1][1].redirect, "manual");
  assert.deepEqual(destinations, ["/"]);
  assert.equal(elements.get("notice").textContent, "");
});

test("a failed Google pairing request leaves the owner on the console", async () => {
  const {elements, destinations} = await consoleWith({type: "basic", ok: false, status: 503});
  await elements.get("start").click();
  assert.deepEqual(destinations, []);
  assert.match(elements.get("notice").textContent, /Could not open Google Messages pairing/);
  assert.equal(elements.get("badge").textContent, "Google pairing needed");
});
