import assert from "node:assert/strict";
import { randomBytes, randomUUID } from "node:crypto";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";
import { exporter, database } from "../exporter/index.ts";
import config from "../exporter/neon.ts";
import {
  acceptedConnections,
  acceptedMetadata,
  metadata,
  rejectedConnections,
  rejectedMetadata,
} from "./metadata.ts";

const key = () => randomBytes(32).toString("hex");
const env = {
  EXPORT_HOST: "ep-local.a1.aws-ap-southeast-1.aws.neon.tech",
  EXPORT_DATABASE: "megalogin",
  EXPORT_PASSWORD: key(),
  CLEANUP_PASSWORD: key(),
  EXPORT_BUCKET: "synthetic-bucket",
  EXPORT_ACCESS_ID: key(),
  EXPORT_ACCESS_SECRET: key(),
  WAKE_EXPORT_WEB_KEY: key(),
  WAKE_EXPORT_WORKER_KEY: key(),
  SWEEP_TRIGGER_ID: `trigger-${randomUUID()}`,
};
function sweep(minute = 15) {
  const invocation_id = randomUUID();
  const at = new Date();
  at.setUTCHours(at.getUTCHours() - 1, minute, 0, 0);
  return new Request("https://function.invalid/sweep", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Neon-Trigger-Invocation-Id": invocation_id,
    },
    body: JSON.stringify({
      version: 1,
      invocation_id,
      trigger: { type: "schedule", name: "sweep", id: env.SWEEP_TRIGGER_ID },
      data: { scheduled_at: at.toISOString().replace(".000Z", "Z") },
    }),
  });
}

for (const fields of acceptedMetadata) {
  test(`exporter drains once with metadata [${Object.keys(fields)}]`, async () => {
    let calls = 0;
    const settings = { ...env, ...fields };
    const response = await exporter(settings, async () => ++calls).fetch(sweep());
    assert.equal(response.status, 202);
    assert.equal(calls, 1);
    for (const role of ["backup", "cleanup"] as const) {
      const params = database(settings, role);
      assert.equal(params.host, env.EXPORT_HOST);
      assert.equal(params.user, `phase4_${role}`);
    }
  });
}

test("pinned host URLs leave both restricted direct database clients unchanged", async () => {
  for (const fields of acceptedConnections) {
    const settings = { ...env, ...metadata, ...fields };
    let calls = 0;
    const response = await exporter(settings, async () => ++calls).fetch(sweep());
    assert.equal(response.status, 202);
    assert.equal(calls, 1);
    for (const role of ["backup", "cleanup"] as const) {
      const params = database(settings, role);
      assert.equal(params.host, env.EXPORT_HOST);
      assert.equal(params.port, 5432);
      assert.equal(params.database, env.EXPORT_DATABASE);
      assert.equal(params.user, `phase4_${role}`);
      assert.ok(
        params.password === (role === "backup" ? env.EXPORT_PASSWORD : env.CLEANUP_PASSWORD),
      );
      assert.ok(params.ssl.rejectUnauthorized);
      assert.ok(!("connectionString" in params));
    }
  }
});

test("exporter rejects malformed metadata and unexpected authority before draining", async () => {
  let calls = 0;
  for (const fields of [
    ...rejectedMetadata,
    ...rejectedConnections,
    { EXPORT_HOST: "ep-local-.a1.ap-southeast-1.aws.neon.tech" },
    { EXPORT_HOST: "ep-local.-a1.ap-southeast-1.aws.neon.tech" },
    { APP_DB_ENDPOINT_SHA256: key() },
    { ...metadata, WAKE_SCHEDULER_KEY: key() },
    { ...metadata, WAKE_DUE_KEY: key() },
  ]) {
    const handler = exporter({ ...env, ...fields }, async () => ++calls);
    const response = await handler.fetch(sweep());
    assert.equal(response.status, 503);
    assert.equal(await response.text(), "");
    assert.equal(calls, 0);
  }
});

test("only a validated independent sweep or signed empty hint may drain", async () => {
  let calls = 0;
  const run = (req: Request, settings: NodeJS.ProcessEnv = env) =>
    exporter(settings, async () => ++calls).fetch(req);
  const forged = sweep();
  forged.headers.delete("X-Neon-Trigger-Invocation-Id");
  for (const req of [
    forged,
    sweep(0),
    new Request("https://function.invalid/v1/drain", { method: "POST" }),
    new Request("https://function.invalid/v1/due", { method: "POST" }),
  ]) {
    assert.equal((await run(req)).status, 403);
  }
  for (const name of [
    "DATABASE_URL",
    "DATABASE_URL_UNPOOLED",
    "PGUSER",
    "PGSSLMODE",
    "CREDENTIAL_PRIVATE_KEY",
    "BACKUP_PRIVATE_KEY",
    "WAKE_DUE_KEY",
    "AWS_ENDPOINT_URL_S3",
    "AWS_ACCESS_KEY_ID",
    "NODE_TLS_REJECT_UNAUTHORIZED",
    "S3_ENDPOINT",
    "POSTGRES_USER",
  ]) {
    assert.equal((await run(sweep(), { ...env, [name]: "" })).status, 503);
  }
  for (const changes of [
    { EXPORT_BUCKET: "name.invalid" },
    { EXPORT_HOST: "ep-x-pooler.a1.aws-ap-southeast-1.aws.neon.tech" },
    { EXPORT_HOST: "127.0.0.1" },
    { EXPORT_ACCESS_ID: "" },
    { CLEANUP_PASSWORD: env.EXPORT_PASSWORD },
    { WAKE_EXPORT_WORKER_KEY: env.WAKE_EXPORT_WEB_KEY },
  ]) {
    assert.equal((await run(sweep(), { ...env, ...changes })).status, 503);
  }
  assert.equal(calls, 0);
  for (const minute of [15, 45]) assert.equal((await run(sweep(minute))).status, 202);
  assert.equal(calls, 2);
  for (const role of ["backup", "cleanup"] as const) {
    const params = database(env, role);
    assert.equal(params.user, `phase4_${role}`);
    assert.equal(params.host, env.EXPORT_HOST);
    assert.equal(params.ssl.rejectUnauthorized, true);
  }
});
test("integration: the actual ESM bundle loads and runs only export paths", async () => {
  assert.deepEqual(Object.keys(config.functions ?? {}), ["exporter"]);
  assert.deepEqual(config.triggers, {
    sweep: {
      function: "exporter",
      functionPath: "/sweep",
      enabled: false,
      type: "schedule",
      cron: "15,45 * * * *",
    },
  });
  const dir = await mkdtemp(join(tmpdir(), "export-bundle-"));
  try {
    const outfile = join(dir, "exporter.mjs");
    const { metafile } = await build({
      entryPoints: ["exporter/index.ts"],
      bundle: true,
      format: "esm",
      platform: "node",
      target: "node24",
      banner: {
        js: "import {createRequire} from 'node:module'; const require=createRequire(import.meta.url);",
      },
      outfile,
      metafile: true,
    });
    assert.ok(!Object.keys(metafile.inputs).some((p) => p.startsWith("scheduler/")));
    const built = await import(pathToFileURL(outfile).href);
    assert.equal(
      (await built.default.fetch(new Request("https://function.invalid/"))).status,
      503,
    );
    const response = await built.exporter(env, async () => 1).fetch(sweep());
    assert.equal(response.status, 202);
    assert.equal(await response.text(), "");
    const failed = await built
      .exporter(env, async () => {
        throw Error("provider-canary");
      })
      .fetch(sweep());
    assert.equal(failed.status, 503);
    assert.equal(await failed.text(), "");
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
