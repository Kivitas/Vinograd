#!/usr/bin/env node
// Build the single-file offline reviewer from tools/offline_review/src/*.ts.
//
//   node tools/build_viewer.mjs          write tools/offline_review/viewer.html
//   node tools/build_viewer.mjs --test   also bundle the Node unit tests
//
// esbuild is a build-time dev dependency (tools/offline_review/package.json).
// The built page has no runtime dependencies and no network access.
import { createRequire } from "node:module";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "..");
const review = join(root, "tools", "offline_review");
const require = createRequire(join(review, "package.json"));

function loadEsbuild() {
  try {
    return require("esbuild");
  } catch {
    console.error("esbuild is missing. Run: npm ci --prefix tools/offline_review");
    process.exit(2);
  }
}

const esbuild = loadEsbuild();
const testMode = process.argv.includes("--test");

const result = await esbuild.build({
  entryPoints: [join(review, "src", "viewer.ts")],
  bundle: true,
  format: "iife",
  target: ["es2020"],
  minify: false,
  legalComments: "inline",
  write: false,
  logLevel: "warning",
});
const script = result.outputFiles[0].text;
if (/<\/(script)/i.test(script)) {
  console.error("built script contains a closing script tag; refusing to inline it");
  process.exit(1);
}
const template = readFileSync(join(review, "template.html"), "utf8");
if (!template.includes("/*__VINOGRAD_SCRIPT__*/")) {
  console.error("template.html is missing the script marker");
  process.exit(1);
}
const page = template.replace("/*__VINOGRAD_SCRIPT__*/", () => script);
writeFileSync(join(review, "viewer.html"), page, "utf8");
console.log(JSON.stringify({ wrote: "tools/offline_review/viewer.html", bytes: Buffer.byteLength(page) }));

if (testMode) {
  const testBundle = await esbuild.build({
    entryPoints: [join(review, "src", "unit.test.ts")],
    bundle: true,
    platform: "node",
    format: "esm",
    target: ["node18"],
    write: false,
    logLevel: "warning",
  });
  const out = join(root, "build");
  mkdirSync(out, { recursive: true });
  const target = join(out, "viewer-unit.mjs");
  writeFileSync(target, testBundle.outputFiles[0].text, "utf8");
  console.log(JSON.stringify({ wrote: "build/viewer-unit.mjs" }));
}
