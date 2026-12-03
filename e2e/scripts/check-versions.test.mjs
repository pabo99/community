import assert from "node:assert/strict";
import { test } from "node:test";

import { checkVersions } from "./check-versions.mjs";

const DIGEST = "a".repeat(64);
const V = "1.65.2";

function fixture(overrides = {}) {
  return {
    pkg: { devDependencies: { "@playwright/test": V, typescript: "5.9.3" } },
    lock: {
      packages: {
        "node_modules/@playwright/test": { version: V },
        "node_modules/playwright": { version: V },
        "node_modules/playwright-core": { version: V },
      },
    },
    dockerfile: `FROM mcr.microsoft.com/playwright:v${V}-noble@sha256:${DIGEST}\nWORKDIR /e2e\n`,
    installed: V,
    ...overrides,
  };
}

test("a coherent setup passes", () => {
  assert.deepEqual(checkVersions(fixture()), []);
});

test("a coherent setup passes without the installed check", () => {
  assert.deepEqual(checkVersions(fixture({ installed: null })), []);
});

test("an image/package version mismatch is reported", () => {
  const dockerfile = `FROM mcr.microsoft.com/playwright:v1.65.1-noble@sha256:${DIGEST}\n`;
  const errors = checkVersions(fixture({ dockerfile }));
  assert.equal(errors.length, 1);
  assert.match(errors[0], /Version mismatch.*v1\.65\.1.*1\.65\.2/);
});

test("a version range in package.json is rejected", () => {
  const pkg = { devDependencies: { "@playwright/test": "^1.65.2" } };
  const errors = checkVersions(fixture({ pkg }));
  assert.ok(errors.some((error) => /exact version/.test(error)));
});

test("a missing distribution tag is rejected", () => {
  const dockerfile = `FROM mcr.microsoft.com/playwright:v${V}@sha256:${DIGEST}\n`;
  const errors = checkVersions(fixture({ dockerfile }));
  assert.ok(errors.some((error) => /distribution tag/.test(error)));
});

test("a missing digest is rejected", () => {
  const dockerfile = `FROM mcr.microsoft.com/playwright:v${V}-noble\n`;
  const errors = checkVersions(fixture({ dockerfile }));
  assert.ok(errors.some((error) => /digest/.test(error)));
});

test("a floating tag is rejected", () => {
  const dockerfile = `FROM mcr.microsoft.com/playwright:latest\n`;
  assert.ok(checkVersions(fixture({ dockerfile })).length > 0);
});

test("zero or several Playwright FROM lines are rejected", () => {
  assert.ok(checkVersions(fixture({ dockerfile: "FROM node:22\n" })).length > 0);
  const twice = `FROM mcr.microsoft.com/playwright:v${V}-noble@sha256:${DIGEST}\nFROM mcr.microsoft.com/playwright:v${V}-noble@sha256:${DIGEST}\n`;
  assert.ok(checkVersions(fixture({ dockerfile: twice })).length > 0);
});

test("a lockfile that resolves another version is reported", () => {
  const lock = fixture().lock;
  lock.packages["node_modules/playwright-core"].version = "1.65.1";
  const errors = checkVersions(fixture({ lock }));
  assert.equal(errors.length, 1);
  assert.match(errors[0], /playwright-core.*1\.65\.1/);
});

test("a package missing from the lockfile is reported", () => {
  const lock = { packages: {} };
  assert.equal(checkVersions(fixture({ lock })).length, 3);
});

test("an installed package that differs from the pin is reported", () => {
  const errors = checkVersions(fixture({ installed: "1.65.1" }));
  assert.equal(errors.length, 1);
  assert.match(errors[0], /Installed @playwright\/test is 1\.65\.1/);
});

test("a missing @playwright/test declaration is reported", () => {
  const errors = checkVersions(fixture({ pkg: { devDependencies: {} } }));
  assert.ok(errors.some((error) => /not declared/.test(error)));
});
