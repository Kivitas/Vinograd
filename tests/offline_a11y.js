// Browser half of tests/test_offline_accessibility.py: axe-core scans and a keyboard-only walkthrough.
// Usage: node offline_a11y.js <axe.min.js> <page.html>...  Prints one JSON object per page.
"use strict";
const fs = require("fs");
const { chromium } = require("playwright");

const [axePath, ...pages] = process.argv.slice(2);
const axeSource = fs.readFileSync(axePath, "utf8");
const problems = [];
const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const check = (condition, message) => { if (!condition) problems.push(message); };

async function open(browser, page, options = {}) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, ...options });
  const tab = await context.newPage();
  tab.on("pageerror", error => problems.push("page error: " + error));
  await tab.addInitScript(() => {
    window.__violations = [];
    document.addEventListener("securitypolicyviolation", event => window.__violations.push(event.violatedDirective));
  });
  await tab.goto("file://" + page, { timeout: 120000 });
  await tab.waitForFunction(() => performance.getEntriesByName("offline-first-frame").length > 0,
    null, { timeout: 120000 });
  return tab;
}

async function close(tab, label) {
  const violations = await tab.evaluate(() => window.__violations);
  check(violations.length === 0, label + ": CSP violations " + violations);
  await tab.context().close();
}

async function scan(tab, label) {
  // Evaluated over the debugging protocol, so the page keeps its own CSP.
  await tab.evaluate(axeSource);
  const found = await tab.evaluate(async tags => {
    const result = await window.axe.run(document, { rules: { "target-size": { enabled: true } } });
    return result.violations.map(v => ({
      id: v.id, impact: v.impact, count: v.nodes.length, first: String(v.nodes[0].target),
      wcag: v.tags.some(tag => tags.includes(tag)),
    }));
  }, WCAG_TAGS);
  // Any violation of a WCAG 2.0-2.2 A/AA rule fails, whatever its impact; best-practice rules
  // fail when serious or critical.
  return found.filter(v => v.wcag || v.impact === "serious" || v.impact === "critical").map(v => ({ label, ...v }));
}

const layout = () => {
  const small = [...document.querySelectorAll("a[href], button, input, select, summary, [tabindex='0']")]
    .filter(node => node.checkVisibility() && !node.classList.contains("skip-link"))
    .map(node => ({ node, box: node.getBoundingClientRect() }))
    .filter(({ box }) => box.width < 24 || box.height < 24)
    .map(({ node, box }) => (node.id || node.tagName) + " " + box.width + "x" + box.height);
  const clipped = [...document.querySelectorAll(".panel, .controls, .chart, header")]
    .filter(node => node.checkVisibility() && node.scrollWidth > node.clientWidth + 1)
    .map(node => (node.id || node.className || node.tagName) + " " + node.scrollWidth + ">" + node.clientWidth);
  return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth, small, clipped };
};

// WCAG 1.4.11 for what axe does not measure: canvas colours, control borders and the focus ring.
const nonTextContrast = () => {
  const style = getComputedStyle(document.documentElement);
  const luminance = name => {
    const hex = style.getPropertyValue(name).trim();
    const [r, g, b] = [1, 3, 5].map(at => parseInt(hex.slice(at, at + 2), 16) / 255)
      .map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4);
    return .2126 * r + .7152 * g + .0722 * b;
  };
  const pairs = [
    ...["data", "event", "cursor", "track", "gap", "text"].map(n => ["--plot-" + n, "--plot-background"]),
    ["--plot-event", "--panel"], ["--plot-gap", "--panel"],
    ["--control-border", "--inset"], ["--control-border", "--panel"],
    ["--gold", "--panel"], ["--gold", "--inset"], ["--gold", "--background"],
  ];
  return pairs.map(([a, b]) => {
    const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y);
    return { pair: a + " on " + b, ratio: (high + .05) / (low + .05) };
  }).filter(item => !(item.ratio >= 3));
};

const focused = () => {
  const node = document.activeElement;
  if (!node || node === document.body) return null;
  node.dataset.visit ??= String(window.__next = (window.__next || 0) + 1);
  const box = node.getBoundingClientRect();
  const style = getComputedStyle(node);
  const hit = document.elementFromPoint(
    Math.min(innerWidth - 1, Math.max(0, box.left + box.width / 2)),
    Math.min(innerHeight - 1, Math.max(0, box.top + Math.min(box.height / 2, 12))));
  return {
    key: node.dataset.visit,
    name: node.id || node.getAttribute("aria-label") || node.textContent.trim().slice(0, 40),
    ring: style.outlineStyle !== "none" && parseFloat(style.outlineWidth) >= 2,
    unobscured: hit === node || node.contains(hit) || (hit !== null && hit.contains(node)),
    order: [...document.querySelectorAll("*")].indexOf(node),
  };
};

// Tab (or Shift+Tab) until focus leaves the document or repeats; a trap shows up as a repeat.
async function walk(tab, key, label) {
  const seen = [];
  for (let presses = 0; presses < 400; presses++) {
    await tab.keyboard.press(key);
    const current = await tab.evaluate(focused);
    if (current === null) return seen;
    if (seen.some(item => item.key === current.key)) {
      check(current.key === seen[0].key, label + ": focus trap at " + current.name);
      return seen;
    }
    check(current.ring, label + ": no visible focus on " + current.name);
    check(current.unobscured, label + ": focus obscured on " + current.name);
    const previous = seen.at(-1);
    if (previous) {
      const forward = key === "Tab";
      check(forward ? current.order > previous.order : current.order < previous.order,
        label + ": illogical order " + previous.name + " -> " + current.name);
    }
    seen.push(current);
  }
  check(false, label + ": focus never left the page");
  return seen;
}

async function tabTo(tab, selector) {
  await tab.evaluate(() => document.activeElement?.blur());
  await tab.evaluate(() => window.getSelection().removeAllRanges());
  for (let presses = 0; presses < 400; presses++) {
    await tab.keyboard.press("Tab");
    if (await tab.evaluate(css => document.activeElement?.matches(css), selector)) return;
  }
  throw new Error("not reachable by Tab: " + selector);
}

async function keyboard(browser, page, label) {
  const tab = await open(browser, page);
  const value = id => tab.evaluate(name => document.getElementById(name).value, id);
  const text = id => tab.evaluate(name => document.getElementById(name).textContent, id);
  const attribute = (id, name) => tab.evaluate(([a, b]) => document.getElementById(a).getAttribute(b), [id, name]);
  const window_ = async () => [Number(await value("start")), Number(await value("end"))];
  const press = async (...keys) => { for (const key of keys) await tab.keyboard.press(key); };

  // Skip link: first stop, visible when focused, moves focus past the header.
  await press("Tab");
  check(await tab.evaluate(() => {
    const link = document.activeElement;
    return link.classList.contains("skip-link") && link.getBoundingClientRect().top >= 0;
  }), label + ": the first Tab stop is not a visible skip link");
  await press("Enter");
  check(await tab.evaluate(() => document.activeElement.id === "timeline-section"), label + ": skip link target");

  // Every visible control is reached, in document order, forwards and backwards.
  await tab.goto("file://" + page);
  await tab.waitForFunction(() => performance.getEntriesByName("offline-first-frame").length > 0);
  await tab.evaluate(() => document.querySelectorAll("details").forEach(node => { node.open = true; }));
  const expected = await tab.evaluate(() => [...document.querySelectorAll(
    "a[href], button, input, select, summary, [tabindex='0']")]
    .filter(node => node.checkVisibility() && !node.disabled).length);
  const forward = await walk(tab, "Tab", label + " Tab");
  check(forward.length >= expected, label + `: Tab reached ${forward.length} of ${expected} controls`);
  await tab.evaluate(() => document.activeElement?.blur());
  const backward = await walk(tab, "Shift+Tab", label + " Shift+Tab");
  check(backward.length >= expected, label + `: Shift+Tab reached ${backward.length} of ${expected} controls`);

  // Charts: name, text alternative, and step, zoom and pan from the keyboard.
  const charts = await tab.evaluate(() => [...document.querySelectorAll("#chart-list article:not([hidden]) canvas")].map(canvas => ({
    name: canvas.getAttribute("aria-label"),
    described: canvas.getAttribute("aria-describedby").split(" ")
      .map(id => document.getElementById(id)?.textContent.trim() ?? ""),
  })));
  check(charts.length > 0, label + ": no charts");
  for (const chart of charts) {
    check(chart.name && chart.described.length >= 3 && chart.described.every(Boolean),
      label + ": chart without a name or text alternative " + chart.name);
  }
  check(/recorded event/.test(await attribute("phase-strip", "aria-label")), label + ": timeline overview text");

  for (const selector of ["#timeline", "#chart-list canvas"]) {
    await tabTo(tab, selector);
    const at = label + " " + selector;
    await press("0", "Home");
    const first = await value("timeline");
    await press("ArrowRight");
    const second = await value("timeline");
    check(Number(second) > Number(first), at + ": ArrowRight did not step forward");
    await press("ArrowLeft");
    check(await value("timeline") === first, at + ": ArrowLeft did not step back");
    await press("End");
    check(Number(await value("timeline")) > Number(second), at + ": End");
    await press("Home", "PageUp");
    check(Number(await value("timeline")) > Number(first), at + ": PageUp");
    const full = await window_();
    await press("+");
    const zoomed = await window_();
    check(zoomed[1] - zoomed[0] < (full[1] - full[0]) * .6, at + ": plus did not zoom in");
    await press("Shift+ArrowRight");
    const later = await window_();
    check(later[0] > zoomed[0], at + ": Shift+ArrowRight did not pan");
    await press("Shift+ArrowLeft");
    check((await window_())[0] < later[0], at + ": Shift+ArrowLeft did not pan");
    await press("-", "0");
    check(String(await window_()) === String(full), at + ": 0 did not restore the full window");
  }

  // Buttons: activation, and focus stays put when a control reaches its limit.
  await tabTo(tab, "#zoom-in");
  await press("Enter");
  check((await window_())[1] - (await window_())[0] > 0 && await attribute("zoom-out", "aria-disabled") === "false",
    label + ": Zoom in button");
  await tabTo(tab, "#later");
  await press("Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter",
    "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter",
    "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter", "Enter",
    "Enter", "Enter", "Enter", "Enter", "Enter", "Enter");
  check(await attribute("later", "aria-disabled") === "true"
    && await tab.evaluate(() => document.activeElement.id === "later"), label + ": focus lost at the window end");
  await tabTo(tab, "#reset");
  await press("Enter");

  await tabTo(tab, "#play");
  await press("Space");
  check(await text("play") === "Pause", label + ": Space did not start playback");
  await press("Space");
  check(await text("play") === "Play", label + ": Space did not pause playback");

  // Window form, including its error message.
  await tabTo(tab, "#start");
  await press("Control+a");
  await tab.keyboard.type("3");
  await press("Tab", "Control+a");
  await tab.keyboard.type("1");
  await press("Enter");
  check(/ordered window/.test(await text("window-error")) && await attribute("start", "aria-invalid") === "true",
    label + ": no error for a reversed window");
  await press("Control+a");
  await tab.keyboard.type("4");
  await press("Enter");
  check(await text("window-error") === "" && String(await window_()) === "3,4", label + ": window form");
  await tabTo(tab, "#reset");
  await press("Enter");

  // Channels, map and event list.
  await tabTo(tab, "#channel-picker input");
  await press("Space");
  check(await tab.evaluate(() => document.querySelector("#chart-list article").hidden), label + ": channel toggle");
  await press("Space");
  const map = () => tab.evaluate(() => document.getElementById("map").toDataURL());
  await tabTo(tab, "#map");
  const fitted = await map();
  await press("ArrowRight");
  check(await map() !== fitted, label + ": arrow keys did not pan the map");
  await press("0", "+");
  check(await map() !== fitted, label + ": plus did not zoom the map");
  await press("0");
  check(await map() === fitted, label + ": 0 did not fit the track");
  await tabTo(tab, "#event-rows button");
  await press("Enter");
  check(await tab.evaluate(() => document.activeElement.getAttribute("aria-current") === "time"),
    label + ": event button");

  // Live region: one polite message for a burst of steps, and throttled during playback.
  await tab.evaluate(() => {
    window.__spoken = [];
    const region = document.getElementById("announcer");
    new MutationObserver(() => window.__spoken.push(region.textContent))
      .observe(region, { childList: true, characterData: true, subtree: true });
  });
  check(await attribute("announcer", "aria-live") === "polite", label + ": announcer is not polite");
  check(await attribute("selected-time", "aria-live") === "off", label + ": the time output must not be live");
  await tab.waitForTimeout(1800);
  await tabTo(tab, "#timeline");
  await tab.evaluate(() => { window.__spoken.length = 0; });
  await press("Home");
  for (let i = 0; i < 12; i++) await press("ArrowRight");
  await tab.waitForTimeout(2000);
  let spoken = await tab.evaluate(() => window.__spoken);
  check(spoken.length >= 1 && spoken.length <= 2, label + `: ${spoken.length} announcements for one burst`);
  check(/^Cursor .*Window /.test(spoken.at(-1) ?? ""), label + ": announcement text " + spoken.at(-1));
  check(spoken.at(-1)?.startsWith("Cursor " + await text("selected-time")), label + ": stale announcement");
  await tab.evaluate(() => { window.__spoken.length = 0; });
  await tabTo(tab, "#play");
  await press("Space");
  await tab.waitForTimeout(2500);
  spoken = await tab.evaluate(() => window.__spoken);
  check(spoken.length <= 1, label + `: ${spoken.length} announcements in 2.5 s of playback`);
  await reviewFeatures(tab, label, tabTo, press);
  await close(tab, label + " keyboard");
}

// Layout export and import, chart order, and data quality links, all from the keyboard.
async function reviewFeatures(tab, label, tabTo, press) {
  const order = () => tab.evaluate(() => [...document.querySelectorAll("#chart-list article:not([hidden]) h3")]
    .map(node => node.textContent));
  const status = () => tab.evaluate(() => document.getElementById("layout-status").textContent);
  await tabTo(tab, "#reset");
  await press("Enter");
  const initial = await order();

  await tabTo(tab, "#chart-list article button[aria-label$=' down']");
  await press("Enter");
  const moved = await order();
  check(moved[0] === initial[1] && moved[1] === initial[0], label + ": Move down did not reorder " + moved.slice(0, 2));
  check(await tab.evaluate(() => /^Move .* chart down$/.test(document.activeElement.getAttribute("aria-label"))),
    label + ": focus lost after moving a chart");
  check(/moved to position 2 of/.test(await status()), label + ": no message after moving a chart");

  await tabTo(tab, "#layout-export");
  const [download] = await Promise.all([tab.waitForEvent("download"), press("Enter")]);
  const exported = fs.readFileSync(await download.path(), "utf8");
  check(download.suggestedFilename() === "vinograd-layout.json" && JSON.parse(exported).version === 1,
    label + ": layout export");

  // The native file chooser is the browser's own keyboard-operable dialog; waiting for it to open
  // made this walkthrough flaky under load. Check instead that the labelled, enabled file input is
  // reached and focused by Tab, then hand it the file directly.
  const choose = async content => {
    await tabTo(tab, "#layout-file");
    check(await tab.evaluate(() => {
      const input = document.activeElement;
      return input.id === "layout-file" && input.type === "file" && !input.disabled && input.labels.length > 0;
    }), label + ": the layout file input is not keyboard operable");
    await tab.evaluate(() => { document.getElementById("layout-status").textContent = ""; });
    await tab.locator("#layout-file").setInputFiles({
      name: "layout.json", mimeType: "application/json", buffer: Buffer.from(content),
    });
    await tab.waitForFunction(() => /import/i.test(document.getElementById("layout-status").textContent));
  };
  await tabTo(tab, "#reset");
  await press("Enter");
  await choose('{"format":"vinograd-layout","version":99}');
  check(/Unsupported layout version 99/.test(await status()), label + ": unknown version message " + await status());
  check(String(await order()) === String(initial), label + ": a refused layout changed the page");
  await choose(exported);
  check(String(await order()) === String(moved), label + ": import did not restore the chart order");

  await tabTo(tab, "#quality-rows a");
  await press("Enter");
  check(await tab.evaluate(() => document.activeElement.id === "timeline-section" && location.hash.startsWith("#t0=")),
    label + ": data quality link");
}

async function preferences(browser, page, label) {
  // Reduced motion: playback moves in half-second jumps.
  let tab = await open(browser, page, { reducedMotion: "reduce" });
  await tab.click("#play");
  const positions = await tab.evaluate(() => new Promise(resolve => {
    const seen = new Set();
    const started = performance.now();
    const sample = now => {
      seen.add(document.getElementById("selected-time").textContent);
      if (now - started < 1300) requestAnimationFrame(sample);
      else resolve(seen.size);
    };
    requestAnimationFrame(sample);
  }));
  check(positions >= 2 && positions <= 4, label + `: ${positions} cursor positions with reduced motion`);
  await close(tab, label + " reduced motion");

  // Forced colours: the canvases use system colours, and switching schemes repaints them.
  const ink = () => {
    const canvas = document.querySelector("#chart-list canvas");
    const { data } = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
    let light = 0;
    let dark = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] < 200) continue;
      const level = (data[i] + data[i + 1] + data[i + 2]) / 3;
      if (level > 180) light++;
      if (level < 90) dark++;
    }
    return { light, dark };
  };
  for (const colorScheme of ["light", "dark"]) {
    tab = await open(browser, page, { forcedColors: "active", colorScheme });
    const drawn = await tab.evaluate(ink);
    check(colorScheme === "light" ? drawn.dark > 50 : drawn.light > 50,
      label + `: forced colours (${colorScheme}) ` + JSON.stringify(drawn));
    await close(tab, label + " forced colours");
  }
  tab = await open(browser, page, { colorScheme: "dark" });
  check((await tab.evaluate(ink)).light > 50, label + ": dark trace");
  await tab.emulateMedia({ colorScheme: "light" });
  await tab.waitForTimeout(200);
  check((await tab.evaluate(ink)).light === 0, label + ": charts not repainted for light");
  await close(tab, label + " scheme change");
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const page of pages) {
      const label = page.split("/").pop();
      problems.length = 0;
      const axe = [];
      let scans = 0;
      // 320 CSS px is the reflow width; 640 at scale 2 is a 1280 px window at 200% zoom.
      for (const colorScheme of ["light", "dark"]) {
        for (const [width, deviceScaleFactor] of [[1280, 1], [640, 2], [320, 1]]) {
          const name = `${label} ${colorScheme} ${width}px`;
          const tab = await open(browser, page, { colorScheme, deviceScaleFactor, viewport: { width, height: 800 } });
          axe.push(...await scan(tab, name));
          await tab.evaluate(() => document.querySelectorAll("details").forEach(node => { node.open = true; }));
          axe.push(...await scan(tab, name + " expanded"));
          scans += 2;
          const measured = await tab.evaluate(layout);
          check(measured.overflow <= 0, name + ": page scrolls sideways by " + measured.overflow);
          check(measured.small.length === 0, name + ": targets under 24px " + measured.small);
          check(measured.clipped.length === 0, name + ": content wider than its box " + measured.clipped);
          const faint = await tab.evaluate(nonTextContrast);
          check(faint.length === 0, name + ": non-text contrast " + JSON.stringify(faint));
          await close(tab, name);
        }
      }
      await keyboard(browser, page, label);
      await preferences(browser, page, label);
      console.log(JSON.stringify({ page: label, scans, axe, problems }));
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error, problems); process.exit(1); });
