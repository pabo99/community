#!/usr/bin/env node
// Version-coupling check for the E2E runner.
//
// Playwright looks for the exact browser build that matches its npm version. If
// the npm package and the Docker image drift apart, it fails at launch with a
// confusing "browser not found" error. This check fails earlier and clearly.
//
// Enforced rules:
//   1. Every dependency in package.json is an exact version (no ranges).
//   2. The Dockerfile has exactly one FROM line for the official Playwright
//      image, written as  mcr.microsoft.com/playwright:v<X.Y.Z>-<distro>@sha256:<digest>
//      (exact version, explicit distribution tag, immutable digest).
//   3. That version equals the @playwright/test version in package.json.
//   4. package-lock.json resolves @playwright/test, playwright and
//      playwright-core to that same version.
//   5. With --installed: the package actually installed in node_modules matches.
//
// Usage: node scripts/check-versions.mjs [--dockerfile <path>] [--installed]

import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const EXACT_VERSION = /^\d+\.\d+\.\d+$/;
const IMAGE_FROM =
  /^FROM\s+mcr\.microsoft\.com\/playwright:v(\d+\.\d+\.\d+)-([a-z]+)@sha256:([0-9a-f]{64})(?:\s+AS\s+\S+)?\s*$/;
const ANY_PLAYWRIGHT_FROM = /^FROM\s+mcr\.microsoft\.com\/playwright\b/;
const PLAYWRIGHT_PACKAGES = ["@playwright/test", "playwright", "playwright-core"];

/**
 * Pure check; returns a list of human-readable problems (empty when coherent).
 * @param {{pkg: any, lock: any, dockerfile: string, installed?: string | null}} input
 * @returns {string[]}
 */
export function checkVersions({ pkg, lock, dockerfile, installed = null }) {
  const errors = [];

  const declared = { ...(pkg.dependencies ?? {}), ...(pkg.devDependencies ?? {}) };
  for (const [name, range] of Object.entries(declared)) {
    if (!EXACT_VERSION.test(range)) {
      errors.push(`package.json: "${name}" must be an exact version, found "${range}".`);
    }
  }

  const expected = declared["@playwright/test"];
  if (expected === undefined) {
    errors.push('package.json: "@playwright/test" is not declared.');
    return errors;
  }

  const fromLines = dockerfile.split(/\r?\n/).filter((line) => ANY_PLAYWRIGHT_FROM.test(line));
  if (fromLines.length !== 1) {
    errors.push(
      `Dockerfile: expected exactly one FROM of the official Playwright image, found ${fromLines.length}.`,
    );
  } else {
    const match = IMAGE_FROM.exec(fromLines[0]);
    if (match === null) {
      errors.push(
        "Dockerfile: the FROM line must be exactly " +
          "mcr.microsoft.com/playwright:v<X.Y.Z>-<distro>@sha256:<64 hex> " +
          `(exact version, explicit distribution tag, digest). Found: "${fromLines[0]}".`,
      );
    } else if (match[1] !== expected) {
      errors.push(
        `Version mismatch: Dockerfile image is v${match[1]} but package.json pins @playwright/test ${expected}.`,
      );
    }
  }

  for (const name of PLAYWRIGHT_PACKAGES) {
    const entry = lock?.packages?.[`node_modules/${name}`];
    if (entry === undefined) {
      errors.push(`package-lock.json: "${name}" is not resolved.`);
    } else if (entry.version !== expected) {
      errors.push(
        `package-lock.json: "${name}" resolves to ${entry.version}, expected ${expected}.`,
      );
    }
  }

  if (installed !== null && installed !== expected) {
    errors.push(
      `Installed @playwright/test is ${installed} but package.json pins ${expected} (run npm ci).`,
    );
  }

  return errors;
}

function main(argv) {
  const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
  const dockerfileIndex = argv.indexOf("--dockerfile");
  const dockerfilePath =
    dockerfileIndex === -1 ? resolve(root, "Dockerfile") : resolve(argv[dockerfileIndex + 1] ?? "");

  let installed = null;
  if (argv.includes("--installed")) {
    const installedPath = resolve(root, "node_modules/@playwright/test/package.json");
    installed = existsSync(installedPath)
      ? JSON.parse(readFileSync(installedPath, "utf8")).version
      : "(not installed)";
  }

  // The Dockerfile is not part of the final image (it is only bind-mounted during
  // the build), so running this inside the runner needs it mounted explicitly.
  if (!existsSync(dockerfilePath)) {
    console.error(
      `version check could not run: Dockerfile not found at ${dockerfilePath}. ` +
        "Pass --dockerfile <path>, or mount it read-only " +
        "(docker run -v ./e2e/Dockerfile:/e2e/Dockerfile:ro ...).",
    );
    process.exit(2);
  }

  const errors = checkVersions({
    pkg: JSON.parse(readFileSync(resolve(root, "package.json"), "utf8")),
    lock: JSON.parse(readFileSync(resolve(root, "package-lock.json"), "utf8")),
    dockerfile: readFileSync(dockerfilePath, "utf8"),
    installed,
  });

  if (errors.length > 0) {
    for (const error of errors) {
      console.error(`version check FAILED: ${error}`);
    }
    process.exit(1);
  }
  console.log("version check OK: package.json, lockfile, Dockerfile image and installed package agree.");
}

if (process.argv[1] !== undefined && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2));
}
