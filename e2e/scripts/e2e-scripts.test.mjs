// Behavioral and static tests of the E2E shell scripts (M1-14b).
// They run offline: Docker is replaced by a stub `docker` first on PATH, and the
// scripts are copied into a temporary tree so no real e2e directory is touched.
// Run with `make test-e2e-scripts` or `npm run test:scripts`.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import {
  chmodSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { after, describe, test } from "node:test";
import { fileURLToPath } from "node:url";

const SCRIPTS_DIR = dirname(fileURLToPath(import.meta.url));
const REAL_E2E_DIR = dirname(SCRIPTS_DIR);
const SCRIPT_FILES = ["e2e-lib.sh", "test-e2e.sh", "e2e-clean.sh", "e2e-prune.sh"];
const SENTINEL = "SENTINEL-must-never-reach-docker";

const tempRoots = [];
after(() => {
  for (const dir of tempRoots) rmSync(dir, { recursive: true, force: true });
});

function read(name) {
  return readFileSync(join(SCRIPTS_DIR, name), "utf8");
}

/**
 * Builds <tmp>/e2e (scripts + compose + env) and <tmp>/bin/docker (a stub that
 * appends its arguments to <tmp>/docker.log and its environment variable names
 * to <tmp>/docker.env). `behavior` is a shell `case` body keyed on "$*".
 */
function makeTree(behavior = "") {
  const root = mkdtempSync(join(tmpdir(), "e2e-test-"));
  tempRoots.push(root);
  const e2e = join(root, "e2e");
  mkdirSync(join(e2e, "scripts"), { recursive: true });
  for (const file of SCRIPT_FILES) {
    cpSync(join(SCRIPTS_DIR, file), join(e2e, "scripts", file));
    chmodSync(join(e2e, "scripts", file), 0o755);
  }
  cpSync(join(REAL_E2E_DIR, "docker-compose.e2e.yml"), join(e2e, "docker-compose.e2e.yml"));
  cpSync(join(REAL_E2E_DIR, "e2e.env"), join(e2e, "e2e.env"));
  mkdirSync(join(root, "bin"));
  const stub = `#!/bin/sh
echo "$*" >> "${root}/docker.log"
env | cut -d= -f1 | sort >> "${root}/docker.env"
case "$*" in
  *"context inspect"*) echo "unix:///var/run/docker.sock"; exit 0 ;;
${behavior}
esac
exit 0
`;
  writeFileSync(join(root, "bin", "docker"), stub, { mode: 0o755 });
  return { root, e2e, log: () => (existsSync(join(root, "docker.log")) ? readFileSync(join(root, "docker.log"), "utf8") : "") };
}

function cleanEnv(tree, extra = {}) {
  return {
    PATH: `${join(tree.root, "bin")}:${process.env.PATH}`,
    HOME: process.env.HOME ?? "/tmp",
    ...extra,
  };
}

function bash(script, args = [], env = process.env) {
  return spawnSync("bash", ["-c", script, "_", ...args], { env, encoding: "utf8" });
}

const SOURCE_LIB = `source "${join(SCRIPTS_DIR, "e2e-lib.sh")}";`;

describe("run id validation", () => {
  const valid = ["a", "local", "20261203t141500-a1b2c3", "run-1", "a-b-c", "a--b", "0", "ab", "x".repeat(40)];
  const invalid = [
    "",
    "..",
    ".",
    "../x",
    "a/b",
    "/",
    "/etc",
    "a b",
    "*",
    "a*",
    "$(id)",
    "a;b",
    "A",
    "Upper",
    "-x",
    "_x",
    "a_",
    "a-_b",
    "a_-b",
    "a__b",
    "run_1",
    "x-",
    "x--",
    "-",
    "_",
    "a.b",
    "a\tb",
    "a?",
    "[a]",
    "x".repeat(41),
    "a\nb",
    "a\n",
  ];
  for (const id of valid) {
    test(`accepts ${JSON.stringify(id)}`, () => {
      assert.equal(bash(`${SOURCE_LIB} e2e_validate_run_id "$1"`, [id]).status, 0);
    });
  }
  for (const id of invalid) {
    test(`rejects ${JSON.stringify(id)}`, () => {
      assert.notEqual(bash(`${SOURCE_LIB} e2e_validate_run_id "$1"`, [id]).status, 0);
    });
  }
  test("rejects a missing argument and extra arguments", () => {
    assert.notEqual(bash(`${SOURCE_LIB} e2e_validate_run_id`).status, 0);
    assert.notEqual(bash(`${SOURCE_LIB} e2e_validate_run_id a b`).status, 0);
  });
  test("generated ids are valid, distinct and 22 characters long", () => {
    const ids = new Set();
    for (let i = 0; i < 5; i += 1) {
      const out = bash(`${SOURCE_LIB} id="$(e2e_generate_run_id)"; e2e_validate_run_id "$id" && echo "$id"`);
      assert.equal(out.status, 0);
      const id = out.stdout.trim();
      assert.match(id, /^[0-9]{8}t[0-9]{6}-[0-9a-f]{6}$/);
      ids.add(id);
    }
    assert.ok(ids.size > 1);
  });
});

describe("naming", () => {
  test("project name and exact image references derive from the run id", () => {
    const out = bash(`${SOURCE_LIB} e2e_project_name "$1"; e2e_image_refs "$1"`, ["abc-1-x"]);
    assert.equal(out.status, 0);
    assert.deepEqual(out.stdout.trim().split("\n"), [
      "community-e2e-abc-1-x",
      "community-e2e-abc-1-x-api:abc-1-x",
      "community-e2e-abc-1-x-frontend:abc-1-x",
      "community-e2e-abc-1-x-runner:abc-1-x",
    ]);
  });
  test("names are refused for invalid ids and stay within Docker limits", () => {
    assert.notEqual(bash(`${SOURCE_LIB} e2e_project_name "$1"`, ["../x"]).status, 0);
    assert.notEqual(bash(`${SOURCE_LIB} e2e_image_refs "$1"`, ["A b"]).status, 0);
    assert.notEqual(bash(`${SOURCE_LIB} e2e_project_name "$1"`, ["a_"]).status, 0);
    const id = "x".repeat(40);
    const out = bash(`${SOURCE_LIB} e2e_project_name "$1"`, [id]).stdout.trim();
    assert.ok(out.length <= 54);
  });
  test("different run ids never share a project, image or artifact path", () => {
    const out = bash(
      `${SOURCE_LIB} for i in one two; do e2e_project_name $i; e2e_image_refs $i; e2e_run_dir logs $i; done`,
    ).stdout.trim().split("\n");
    assert.equal(new Set(out).size, out.length);
  });
});

describe("environment scrub", () => {
  const polluted = {
    DATABASE_URL: SENTINEL,
    TEST_DATABASE_URL: SENTINEL,
    COMPOSE_PROJECT_NAME: SENTINEL,
    COMPOSE_FILE: SENTINEL,
    COMPOSE_ENV_FILES: SENTINEL,
    COMPOSE_PROFILES: SENTINEL,
    POSTGRES_PASSWORD: SENTINEL,
    POSTGRES_DB: SENTINEL,
    SUPERADMIN_GITHUB_IDS: SENTINEL,
    TEST_AUTH_ENABLED: "false",
    ENVIRONMENT: "production",
    API_BIND_ADDRESS: "0.0.0.0",
    VITE_API_PROXY_TARGET: SENTINEL,
    GITHUB_OAUTH_CLIENT_SECRET: SENTINEL,
    DOCKER_BUILDKIT: "0",
    BUILDX_BUILDER: SENTINEL,
    HTTP_PROXY: SENTINEL,
  };
  test("only allow-listed variable names reach docker, with a polluted environment", () => {
    const tree = makeTree();
    const result = bash(
      `${SOURCE_LIB} E2E_RUN_ID=scrub1 E2E_UID=1000 E2E_GID=1000; e2e_init_env; e2e_docker version; e2e_compose config -q`,
      [],
      cleanEnv(tree, polluted),
    );
    assert.equal(result.status, 0, result.stderr);
    const names = new Set(readFileSync(join(tree.root, "docker.env"), "utf8").split("\n").filter(Boolean));
    const allowed = new Set(["PATH", "HOME", "E2E_RUN_ID", "E2E_UID", "E2E_GID", "PWD", "OLDPWD", "SHLVL", "_", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR"]);
    for (const name of names) assert.ok(allowed.has(name), `unexpected variable reached docker: ${name}`);
    for (const name of Object.keys(polluted)) assert.ok(!names.has(name), name);
    assert.ok(!tree.log().includes(SENTINEL));
  });
  test("every Compose call carries --project-directory, -f, --env-file and -p", () => {
    const tree = makeTree();
    const result = bash(
      `${SOURCE_LIB} E2E_RUN_ID=flags1 E2E_UID=1000 E2E_GID=1000; e2e_init_env; e2e_compose ps`,
      [],
      cleanEnv(tree),
    );
    assert.equal(result.status, 0, result.stderr);
    const line = tree.log().split("\n").find((l) => l.startsWith("compose "));
    assert.ok(line);
    assert.match(line, /--project-directory \S*\/e2e /);
    assert.match(line, /-f \S*\/e2e\/docker-compose\.e2e\.yml/);
    assert.match(line, /--env-file \S*\/e2e\/e2e\.env /);
    assert.match(line, /-p community-e2e-flags1 ps$/);
  });
  test("the ignored-variable report lists names only", () => {
    const out = bash(`${SOURCE_LIB} e2e_ignored_ambient_names`, [], { ...cleanEnv(makeTree()), ...polluted });
    assert.match(out.stdout, /DATABASE_URL/);
    assert.ok(!out.stdout.includes(SENTINEL));
  });
});

describe("entry point (stubbed docker)", () => {
  function run(tree, env = {}, args = []) {
    return spawnSync("bash", [join(tree.e2e, "scripts", "test-e2e.sh"), ...args], {
      env: cleanEnv(tree, env),
      encoding: "utf8",
    });
  }
  const noDirs = (tree) => ["test-results", "playwright-report", "logs"].every((d) => !existsSync(join(tree.e2e, d)));

  for (const [name, env] of [
    ["an invalid run id", { E2E_RUN_ID: "../x" }],
    ["an upper-case run id", { E2E_RUN_ID: "Abc" }],
    ["an over-long run id", { E2E_RUN_ID: "x".repeat(41) }],
    ["a non-numeric timeout", { E2E_RUN_ID: "ok1", E2E_RUN_TIMEOUT: "abc" }],
    ["a too small timeout", { E2E_RUN_ID: "ok1", E2E_RUN_TIMEOUT: "5" }],
    ["a too large timeout", { E2E_RUN_ID: "ok1", E2E_RUN_TIMEOUT: "99999" }],
    ["a remote DOCKER_HOST", { E2E_RUN_ID: "ok1", DOCKER_HOST: "tcp://example.invalid:2375" }],
  ]) {
    test(`rejects ${name} with status 2 before creating anything or calling docker`, () => {
      const tree = makeTree();
      const result = run(tree, env);
      assert.equal(result.status, 2, result.stderr);
      assert.ok(noDirs(tree));
      assert.ok(!tree.log().includes("down"));
      assert.ok(!tree.log().includes(" run "));
    });
  }

  test("refuses to reuse the artifact directories of an existing run", () => {
    const tree = makeTree();
    mkdirSync(join(tree.e2e, "logs", "dup1"), { recursive: true });
    const result = run(tree, { E2E_RUN_ID: "dup1" });
    assert.equal(result.status, 2);
    assert.match(result.stderr, /already exists/);
    assert.ok(!tree.log().includes("down"));
  });

  test("refuses a symlinked artifact root", () => {
    const tree = makeTree();
    mkdirSync(join(tree.root, "elsewhere"));
    symlinkSync(join(tree.root, "elsewhere"), join(tree.e2e, "test-results"));
    const result = run(tree, { E2E_RUN_ID: "sym1" });
    assert.equal(result.status, 2);
    assert.deepEqual(readdirSync(join(tree.root, "elsewhere")), []);
  });

  test("success: runs the suite, preserves diagnostics, tears down and exits 0", () => {
    const tree = makeTree();
    const result = run(tree, { E2E_RUN_ID: "ok1", ...{ ENVIRONMENT: "production" } }, ["--", "tests/x.spec.ts"]);
    assert.equal(result.status, 0, result.stderr);
    const log = tree.log();
    assert.match(log, /-p community-e2e-ok1 build api frontend playwright/);
    assert.match(log, /-p community-e2e-ok1 run -T playwright npx playwright test tests\/x\.spec\.ts/);
    assert.match(log, /-p community-e2e-ok1 down --volumes --remove-orphans --timeout 10/);
    for (const root of ["test-results", "playwright-report", "logs"]) {
      assert.ok(existsSync(join(tree.e2e, root, "ok1")), root);
    }
    const summary = readFileSync(join(tree.e2e, "logs", "ok1", "result.txt"), "utf8");
    assert.match(summary, /runner_exit_code=0/);
    assert.match(result.stderr, /ignoring ambient variables \(names only, scrubbed\): ENVIRONMENT/);
    assert.ok(!log.includes("production"));
  });

  test("generates a valid run id when none is given", () => {
    const tree = makeTree();
    const result = run(tree);
    assert.equal(result.status, 0, result.stderr);
    const ids = readdirSync(join(tree.e2e, "logs"));
    assert.equal(ids.length, 1);
    assert.match(ids[0], /^[0-9]{8}t[0-9]{6}-[0-9a-f]{6}$/);
  });

  test("the runner exit code is propagated and teardown still runs", () => {
    const tree = makeTree(`  *" run "*) exit 7 ;;`);
    const result = run(tree, { E2E_RUN_ID: "fail1" });
    assert.equal(result.status, 7);
    assert.match(tree.log(), /-p community-e2e-fail1 down --volumes --remove-orphans/);
    assert.match(readFileSync(join(tree.e2e, "logs", "fail1", "result.txt"), "utf8"), /runner_exit_code=7/);
  });

  test("a build failure fails the run and still tears down", () => {
    const tree = makeTree(`  *" build "*) exit 5 ;;`);
    const result = run(tree, { E2E_RUN_ID: "bfail1" });
    assert.equal(result.status, 5);
    assert.ok(!tree.log().includes(" run -T"));
    assert.match(tree.log(), /-p community-e2e-bfail1 down /);
  });

  test("residual resources after teardown make the run fail", () => {
    const tree = makeTree(`  *"ps -a -q"*) echo deadbeef ;;`);
    const result = run(tree, { E2E_RUN_ID: "resid1" });
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /may remain/);
  });

  test("SIGTERM during the run stops the child and still cleans up (exit 143)", async () => {
    const tree = makeTree(`  *" run "*) exec sleep 30 ;;`);
    const child = spawn("bash", [join(tree.e2e, "scripts", "test-e2e.sh")], {
      env: cleanEnv(tree, { E2E_RUN_ID: "sig1" }),
      stdio: "ignore",
    });
    const exited = new Promise((resolve) => child.on("exit", (code, signal) => resolve({ code, signal })));
    const deadline = Date.now() + 20_000;
    while (!tree.log().includes(" run -T") && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 100));
    }
    assert.ok(tree.log().includes(" run -T"), "the run phase did not start");
    child.kill("SIGTERM");
    const { code } = await exited;
    assert.equal(code, 143);
    assert.match(tree.log(), /-p community-e2e-sig1 down --volumes --remove-orphans/);
    assert.ok(existsSync(join(tree.e2e, "logs", "sig1", "result.txt")));
  });
});

describe("e2e-clean.sh", () => {
  const ROOTS = ["test-results", "playwright-report", "logs"];
  function clean(tree, id, env = {}) {
    return spawnSync("bash", [join(tree.e2e, "scripts", "e2e-clean.sh"), ...(id === undefined ? [] : [id])], {
      env: cleanEnv(tree, env),
      encoding: "utf8",
    });
  }
  function populate(tree, ...ids) {
    for (const root of ROOTS) {
      for (const id of ids) {
        mkdirSync(join(tree.e2e, root, id, "nested"), { recursive: true });
        writeFileSync(join(tree.e2e, root, id, "nested", "file.txt"), id);
      }
    }
  }

  test("removes only the three directories of the given run", () => {
    const tree = makeTree();
    populate(tree, "run1", "run2");
    mkdirSync(join(tree.e2e, "scripts", "keep"));
    const result = clean(tree, "run1");
    assert.equal(result.status, 0, result.stderr);
    for (const root of ROOTS) {
      assert.ok(!existsSync(join(tree.e2e, root, "run1")));
      assert.ok(existsSync(join(tree.e2e, root, "run2", "nested", "file.txt")));
    }
    assert.ok(existsSync(join(tree.e2e, "scripts", "keep")));
    assert.ok(existsSync(join(tree.e2e, "docker-compose.e2e.yml")));
  });

  test("an unknown run is a no-op", () => {
    const tree = makeTree();
    populate(tree, "run2");
    assert.equal(clean(tree, "nope").status, 0);
    assert.ok(existsSync(join(tree.e2e, "logs", "run2")));
  });

  for (const id of ["..", ".", "../x", "../../etc", "/", "/tmp", "a b", "*", "run*", "$(id)", "A", "x".repeat(41), "-rf", "a\nb", ""]) {
    test(`rejects ${JSON.stringify(id)} and deletes nothing`, () => {
      const tree = makeTree();
      populate(tree, "run1");
      mkdirSync(join(tree.root, "outside"));
      writeFileSync(join(tree.root, "outside", "precious"), "x");
      const result = clean(tree, id);
      assert.equal(result.status, 2, result.stderr);
      assert.ok(existsSync(join(tree.e2e, "logs", "run1", "nested", "file.txt")));
      assert.ok(existsSync(join(tree.root, "outside", "precious")));
      assert.ok(existsSync(join(tree.e2e, "e2e.env")));
    });
  }

  test("requires exactly one argument", () => {
    const tree = makeTree();
    assert.equal(clean(tree, undefined).status, 2);
    const two = spawnSync("bash", [join(tree.e2e, "scripts", "e2e-clean.sh"), "a", "b"], { env: cleanEnv(tree), encoding: "utf8" });
    assert.equal(two.status, 2);
  });

  test("refuses a symlinked run directory and leaves its target intact", () => {
    const tree = makeTree();
    populate(tree, "run1");
    mkdirSync(join(tree.root, "target"));
    writeFileSync(join(tree.root, "target", "precious"), "x");
    rmSync(join(tree.e2e, "logs", "run1"), { recursive: true });
    symlinkSync(join(tree.root, "target"), join(tree.e2e, "logs", "run1"));
    const result = clean(tree, "run1");
    assert.equal(result.status, 2);
    assert.match(result.stderr, /symbolic link/);
    assert.ok(existsSync(join(tree.root, "target", "precious")));
    // Nothing was removed from the other roots either (checks run before any rm).
    assert.ok(existsSync(join(tree.e2e, "test-results", "run1")));
  });

  test("refuses a symlinked artifact root", () => {
    const tree = makeTree();
    mkdirSync(join(tree.root, "target", "run1"), { recursive: true });
    writeFileSync(join(tree.root, "target", "run1", "precious"), "x");
    symlinkSync(join(tree.root, "target"), join(tree.e2e, "logs"));
    const result = clean(tree, "run1");
    assert.equal(result.status, 2);
    assert.ok(existsSync(join(tree.root, "target", "run1", "precious")));
  });

  test("a symlink inside a run directory is removed without following it", () => {
    const tree = makeTree();
    populate(tree, "run1");
    mkdirSync(join(tree.root, "target"));
    writeFileSync(join(tree.root, "target", "precious"), "x");
    symlinkSync(join(tree.root, "target"), join(tree.e2e, "logs", "run1", "link"));
    symlinkSync(join(tree.root, "target", "precious"), join(tree.e2e, "logs", "run1", "filelink"));
    const result = clean(tree, "run1");
    assert.equal(result.status, 0, result.stderr);
    assert.ok(!existsSync(join(tree.e2e, "logs", "run1")));
    assert.ok(existsSync(join(tree.root, "target", "precious")));
  });

  test("refuses while the run's Compose project still has containers", () => {
    const tree = makeTree(`  *"ps -a -q"*) echo deadbeef ;;`);
    populate(tree, "run1");
    const result = clean(tree, "run1");
    assert.equal(result.status, 2);
    assert.match(result.stderr, /still has containers/);
    assert.ok(existsSync(join(tree.e2e, "logs", "run1")));
  });
});

describe("e2e-prune.sh", () => {
  test("dry run lists only valid community-e2e projects and never the development project", () => {
    const tree = makeTree(
      `  *"ps -a --filter label=community.e2e=true"*) printf 'community\\ncommunity-e2e-old1\\ncommunity-e2e-\\ncommunity-e2e-../x\\nother-e2e-x\\n' ;;`,
    );
    const result = spawnSync("bash", [join(tree.e2e, "scripts", "e2e-prune.sh")], { env: cleanEnv(tree), encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /would remove project community-e2e-old1/);
    assert.ok(!/would remove project community\b[^-]/.test(result.stdout + " "));
    assert.ok(!result.stdout.includes("other-e2e"));
    assert.ok(!tree.log().includes(" down "), "a dry run must not tear anything down");
  });
  test("CONFIRM=1 tears down exactly the matching project", () => {
    const tree = makeTree(
      `  *"ps -a --filter label=community.e2e=true"*) printf 'community\\ncommunity-e2e-old1\\n' ;;`,
    );
    const result = spawnSync("bash", [join(tree.e2e, "scripts", "e2e-prune.sh")], { env: cleanEnv(tree, { CONFIRM: "1" }), encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr);
    const downs = tree.log().split("\n").filter((l) => /\bdown\b/.test(l));
    assert.equal(downs.length >= 1, true);
    for (const line of downs) assert.match(line, /-p community-e2e-old1 down/);
  });
});

describe("static properties of the scripts", () => {
  const all = Object.fromEntries(SCRIPT_FILES.map((f) => [f, read(f)]));
  const code = (text) => text.split("\n").filter((l) => !l.trimStart().startsWith("#")).join("\n");

  test("executable scripts use strict mode and are not sourced from the environment", () => {
    for (const f of SCRIPT_FILES.filter((n) => n !== "e2e-lib.sh")) {
      assert.match(all[f], /^#!\/usr\/bin\/env bash\n/, f);
      assert.match(all[f], /^set -euo pipefail$/m, f);
    }
  });
  test("the entry point installs a cleanup trap before building and tears down", () => {
    const s = all["test-e2e.sh"];
    assert.match(s, /^trap .*EXIT$/m);
    assert.match(s, /^trap .*INT$/m);
    assert.match(s, /^trap .*TERM$/m);
    assert.ok(s.indexOf("trap '") < s.indexOf("build api frontend playwright"));
    assert.ok(s.indexOf("collect_diagnostics\n  if ! e2e_teardown_project") > 0, "diagnostics are collected before teardown");
    assert.match(all["e2e-lib.sh"], /down --volumes --remove-orphans --timeout/);
  });
  test("no sudo, eval, global prune or unscoped removal anywhere", () => {
    for (const [f, text] of Object.entries(all)) {
      const c = code(text);
      assert.ok(!/\bsudo\b/.test(c), `${f}: sudo`);
      assert.ok(!/\beval\b/.test(c), `${f}: eval`);
      assert.ok(!/(system|volume|network|image|builder|container) prune/.test(c), `${f}: prune`);
      assert.ok(!/rm -f?r?f? \$\(|docker (rm|kill|stop) .*\$\(/.test(c), `${f}: global removal`);
      assert.ok(!/\bchmod\b|\bchown\b/.test(c), `${f}: ownership changes`);
    }
    // `rm` is only used by the clean script, never recursively on a bare variable.
    assert.ok(!/(^|[;&|(\s])rm\s/m.test(code(all["test-e2e.sh"])));
    assert.ok(!/(^|[;&|(\s])rm\s+-/m.test(code(all["e2e-lib.sh"])), "rm with options in the library");
    assert.match(code(all["e2e-clean.sh"]), /rm -rf --one-file-system -- "\$dir"/);
  });
  test("Compose is only invoked through the scrubbed, fully-qualified prefix", () => {
    for (const [f, text] of Object.entries(all)) {
      const hits = code(text).split("\n").filter((l) => /\bdocker compose\b/.test(l));
      if (f === "e2e-lib.sh") {
        assert.equal(hits.length, 1);
        const block = code(text).slice(code(text).indexOf("E2E_COMPOSE_CMD=(env -i"));
        for (const flag of ["--project-directory", "-f ", "--env-file", "-p "]) {
          assert.ok(block.slice(0, 400).includes(flag), flag);
        }
      } else {
        assert.equal(hits.length, 0, `${f} calls docker compose directly`);
      }
    }
  });
  test("every plain docker call goes through the scrubbed wrapper", () => {
    for (const [f, text] of Object.entries(all)) {
      const offenders = code(text)
        .split("\n")
        .filter((l) => /(^|[\s;(|&])docker\s+(ps|network|volume|image|inspect|context|build|run|rm|stop|kill|compose)\b/.test(l))
        .filter((l) => !/env -i/.test(l));
      assert.deepEqual(offenders, [], f);
    }
  });
  test("the scrub allow-list is explicit and bounded", () => {
    const lib = all["e2e-lib.sh"];
    assert.match(lib, /E2E_ENV_ARGS=\("PATH=\$\{PATH\}" "HOME=/);
    assert.match(lib, /for name in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG XDG_RUNTIME_DIR/);
    assert.ok(!/(^|[^A-Z_])COMPOSE_[A-Z_]+=/m.test(code(lib)));
  });
  test("Compose project and artifact scoping is exact (labels, not patterns)", () => {
    const lib = code(all["e2e-lib.sh"]);
    assert.match(lib, /label=com\.docker\.compose\.project=\$E2E_PROJECT/);
    assert.ok(!/--filter "?name=/.test(lib));
    assert.match(lib, /community\.e2e\.run/);
  });
  test("the frontend image serves the production build with vite preview on loopback", () => {
    const dockerfile = code(readFileSync(join(REAL_E2E_DIR, "frontend.Dockerfile"), "utf8"));
    assert.ok(dockerfile.includes('"preview", "--host", "127.0.0.1", "--port", "4173", "--strictPort"'));
    assert.match(dockerfile, /RUN npm run build/);
    assert.match(dockerfile, /^USER node$/m);
    assert.ok(!/npm run dev|vite dev/.test(dockerfile));
  });
});
