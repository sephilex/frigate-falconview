#!/usr/bin/env node
/**
 * Verifies every /BASE_PATH/ occurrence in dist/ starts with /BASE_PATH/fv/
 * and matches nginx sub_filter rewrite patterns.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(SCRIPT_DIR, "..");
const REPO_ROOT = path.resolve(WEB_DIR, "..");
const DIST_DIR = path.join(WEB_DIR, "dist");
const NGINX_CONF = path.join(
  REPO_ROOT,
  "docker",
  "main",
  "rootfs",
  "usr",
  "local",
  "nginx",
  "conf",
  "nginx.conf",
);

const TEXT_EXTS = new Set([".html", ".js", ".css", ".webmanifest", ".json"]);

function walk(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walk(full));
    } else if (TEXT_EXTS.has(path.extname(entry.name))) {
      out.push(full);
    }
  }
  return out.sort();
}

if (!fs.existsSync(DIST_DIR)) {
  console.error("dist/ directory not found; run npm run build first.");
  process.exit(1);
}

const files = walk(DIST_DIR);
let totalMatches = 0;
let badMatches = 0;

for (const file of files) {
  const rel = path.relative(WEB_DIR, file);
  const text = fs.readFileSync(file, "utf8");
  const re = /\/BASE_PATH\/[^\s"'`)]*/g;
  for (const match of text.matchAll(re)) {
    totalMatches += 1;
    const token = match[0];
    if (!token.startsWith("/BASE_PATH/fv/")) {
      console.error(`BAD_PREFIX    ${rel}: ${token}`);
      badMatches += 1;
    }
  }
}

if (totalMatches === 0) {
  console.error(
    "No /BASE_PATH/fv/ tokens found in dist/; expected --base=/BASE_PATH/fv/.",
  );
  process.exit(1);
}

if (fs.existsSync(NGINX_CONF)) {
  const nginx = fs.readFileSync(NGINX_CONF, "utf8");
  const required = [
    "'href=\"/BASE_PATH/fv/'",
    "'url(/BASE_PATH/fv/'",
    "'\"/BASE_PATH/fv/'",
    "'return\"/BASE_PATH/fv/\"'",
  ];
  for (const needle of required) {
    if (!nginx.includes(needle)) {
      console.error(`MISSING_NGINX_SUB_FILTER  ${needle} not in nginx.conf`);
      badMatches += 1;
    }
  }
}

console.log(
  `Checked ${files.length} dist files: ${totalMatches} /BASE_PATH/fv/ tokens, ${badMatches} errors.`,
);

if (badMatches > 0) {
  process.exit(1);
}
