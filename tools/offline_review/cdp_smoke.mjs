// Minimal Chrome DevTools Protocol driver used to smoke-test the generated
// viewer in environments where Playwright cannot open a page.
// Usage: node cdp_smoke.mjs <chrome-binary> <page-file> [script]
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const [chrome, pageFile] = process.argv.slice(2);
const profile = mkdtempSync(join(tmpdir(), "cdp-"));
const child = spawn(chrome, [
  "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--headless",
  "--remote-debugging-port=0", "--user-data-dir=" + profile,
  "--window-size=1400,1000", "about:blank",
], { stdio: ["ignore", "ignore", "pipe"], env: process.env });

let wsUrl = await new Promise((resolve, reject) => {
  let buffer = "";
  const timer = setTimeout(() => reject(new Error("no devtools url: " + buffer)), 20000);
  child.stderr.on("data", chunk => {
    buffer += chunk;
    const match = /DevTools listening on (ws:\/\/\S+)/.exec(buffer);
    if (match) { clearTimeout(timer); resolve(match[1]); }
  });
});

const ws = new WebSocket(wsUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 1;
const pending = new Map();
const events = [];
ws.onmessage = message => {
  const data = JSON.parse(message.data);
  if (data.id && pending.has(data.id)) {
    const { resolve, reject } = pending.get(data.id);
    pending.delete(data.id);
    if (data.error) reject(new Error(JSON.stringify(data.error)));
    else resolve(data.result);
  } else if (data.method) events.push(data);
};
function send(method, params = {}, sessionId) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
}

const { targetId } = await send("Target.createTarget", { url: "about:blank" });
const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
const call = (method, params) => send(method, params, sessionId);
await call("Runtime.enable");
await call("Page.enable");
await call("Page.addScriptToEvaluateOnNewDocument", {
  source: `window.__violations = []; window.__alerts = 0; window.alert = () => { window.__alerts++; };
    document.addEventListener("securitypolicyviolation",
      event => window.__violations.push(event.violatedDirective + " " + event.blockedURI));`,
});
if (process.env.VINOGRAD_AXE) {
  await call("Page.addScriptToEvaluateOnNewDocument", { source: readFileSync(process.env.VINOGRAD_AXE, "utf8") });
}
const pageUrl = pageFile.startsWith("file://") ? pageFile : "file://" + pageFile;
await call("Page.navigate", { url: pageUrl });
await new Promise(resolve => setTimeout(resolve, 2500));

const expression = process.argv[4] || `(() => {
  const chart = document.querySelector("#chart-list canvas");
  const { data } = chart.getContext("2d").getImageData(0, 0, chart.width, chart.height);
  let traced = 0;
  for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 0 && data[i + 1] > 180 && data[i] < 200) traced++;
  return JSON.stringify({
    title: document.getElementById("review-title").textContent,
    banner: document.getElementById("integrity-banner").textContent,
    traced,
    charts: document.querySelectorAll("#chart-list canvas").length,
    summaries: document.querySelectorAll(".chart-summary").length,
    tables: document.querySelectorAll("#chart-list table").length,
    quality: document.querySelectorAll("#quality-list li").length,
    hash: location.hash,
    firstPlot: performance.getEntriesByName("offline-first-plot").length,
    firstFrame: performance.getEntriesByName("offline-first-frame").length,
    scripts: document.scripts.length,
  });
})()`;
const result = await Promise.race([
  call("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }),
  new Promise(resolve => setTimeout(() => resolve({ timeout: true }), 30000)),
]);
console.log(result.result?.value ?? JSON.stringify(result));
if (result.exceptionDetails) console.error(JSON.stringify(result.exceptionDetails));
ws.close();
child.kill();
process.exit(0);
