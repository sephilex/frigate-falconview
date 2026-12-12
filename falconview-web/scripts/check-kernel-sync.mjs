#!/usr/bin/env node
/**
 * Compares copied kernel files in src/kernel/ against upstream web/src/.
 * Usage: node scripts/check-kernel-sync.mjs [--strict]
 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(SCRIPT_DIR, "..");
const REPO_ROOT = path.resolve(WEB_DIR, "..");
const KERNEL_DIR = path.join(WEB_DIR, "src", "kernel");
const STRICT = process.argv.includes("--strict");

const UPSTREAM_RE = /@upstream\s+([^\s@]+)@([0-9a-fA-F]{7,40})/g;

function walk(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walk(full));
    } else if (
      (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) &&
      !entry.name.includes(".test.")
    ) {
      results.push(full);
    }
  }
  return results.sort();
}

function gitLogSince(sha, relPath) {
  return execFileSync(
    "git",
    ["log", "--oneline", `${sha}..HEAD`, "--", relPath],
    { cwd: REPO_ROOT, encoding: "utf8" },
  ).trim();
}

function commitExists(sha) {
  try {
    execFileSync("git", ["cat-file", "-e", `${sha}^{commit}`], {
      cwd: REPO_ROOT,
      stdio: "ignore",
    });
    return true;
  } catch {
    return false;
  }
}

let hasIssues = false;
const files = walk(KERNEL_DIR);

for (const file of files) {
  const relFile = path.relative(WEB_DIR, file);
  const content = fs.readFileSync(file, "utf8");
  const matches = [...content.matchAll(UPSTREAM_RE)];

  if (matches.length === 0) {
    console.log(`LOCAL_HELPER  ${relFile}`);
    continue;
  }

  for (const match of matches) {
    const [, upstreamPath, sha] = match;
    const absUpstream = path.join(REPO_ROOT, upstreamPath);

    if (!fs.existsSync(absUpstream)) {
      console.error(`MISSING_SRC   ${relFile} -> ${upstreamPath}`);
      hasIssues = true;
      continue;
    }

    if (!commitExists(sha)) {
      console.error(`BAD_COMMIT    ${relFile} -> ${upstreamPath}@${sha}`);
      hasIssues = true;
      continue;
    }

    const log = gitLogSince(sha, upstreamPath);
    if (log) {
      const count = log.split("\n").length;
      console.warn(
        `CHANGED(${count})   ${relFile} <- ${upstreamPath}@${sha.slice(0, 8)}`,
      );
      for (const line of log.split("\n")) {
        console.warn(`              ${line}`);
      }
      if (STRICT) hasIssues = true;
    } else {
      console.log(
        `UP_TO_DATE    ${relFile} <- ${upstreamPath}@${sha.slice(0, 8)}`,
      );
    }
  }
}

if (hasIssues) {
  process.exit(1);
}
