import assert from "node:assert/strict";
import { createHash, randomBytes, randomUUID } from "node:crypto";
import { once } from "node:events";
import { createServer } from "node:http";
import test from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { build } from "esbuild";
import { scheduler } from "../scheduler/index.ts";
import config from "../scheduler/neon.ts";
import {
  acceptedConnections,
  acceptedMetadata,
  metadata,
  rejectedConnections,
  rejectedMetadata,
} from "./metadata.ts";

const ids = {
  monthly: `trigger-${randomUUID()}`,
  reconcile: `trigger-${randomUUID()}`,
  missed: `trigger-${randomUUID()}`,
};
const env = {
  APP_DB_ENDPOINT_SHA256: createHash("sha256").update("ep-local").digest("hex"),
  WAKE_DISPATCHER_URL: "https://synthetic-dispatcher.up.railway.app",
  WAKE_SCHEDULER_KEY: randomBytes(32).toString("hex"),
  MONTHLY_TRIGGER_ID: ids.monthly,
  RECONCILE_TRIGGER_ID: ids.reconcile,
  MISSED_TRIGGER_ID: ids.missed,
};
const header = "X-Neon-Trigger-Invocation-Id";
const date = "2026-12-22T17:00:00Z";
const wall = Date.parse("2026-12-23T16:05:00Z");
const diagnostic = "synthetic diagnostic";
function request(name: keyof typeof ids = "monthly", scheduled_at = date) {
  const invocation_id = randomUUID();
  return new Request("https://function.invalid/schedule", {
    method: "POST",
    headers: { "Content-Type": "application/json", [header]: invocation_id },
    body: JSON.stringify({
      version: 1,
      invocation_id,
      trigger: { id: ids[name], name, type: "schedule" },
      data: { scheduled_at },
      previous_attempts: [
        {
          status_code: 503,
          timestamp: date,
          response_body: diagnostic,
          response_body_truncated: false,
        },
      ],
      previous_attempts_omitted: 10,
    }),
  });
}

// External callers can set the header locally. Only the provider edge strips it.
function publicIngress(incoming: Request) {
  for (const name of [...incoming.headers.keys()]) {
    if (name.startsWith("x-neon-")) incoming.headers.delete(name);
  }
  return incoming;
}

function fixture(statuses: (number | Error | Response)[] = [202], oversleep = 0) {
  const calls: Request[] = [];
  const sent: number[] = [];
  let elapsed = 0;
  const runtime = {
    wall: () => wall + elapsed,
    monotonic: () => elapsed,
    sleep: async (ms: number) => {
      elapsed += ms + oversleep;
    },
    send: async (req: Request) => {
      calls.push(req);
      sent.push(elapsed);
      elapsed += 100;
      const next = statuses.shift() ?? 202;
      if (next instanceof Error) throw next;
      return next instanceof Response
        ? next
        : new Response(null, {
            status: next,
            headers: { "Content-Length": "0", "Retry-After": "900" },
          });
    },
  };
  const run = (req = request(), settings: NodeJS.ProcessEnv = env) =>
    scheduler(settings, runtime).fetch(req);
  const advanceTo = (instant: string) => {
    elapsed = Date.parse(instant) - wall;
  };
  return { run, calls, sent, advanceTo };
}

for (const fields of acceptedMetadata) {
  test(`scheduler wakes only the configured dispatcher with metadata [${Object.keys(fields)}]`, async () => {
    const { run, calls } = fixture();
    assert.equal((await run(request(), { ...env, ...fields })).status, 202);
    assert.deepEqual(
      calls.map((call) => call.url),
      [`${env.WAKE_DISPATCHER_URL}/v1/due`],
    );
  });
}

test("scheduler requires the application digest even without injected URLs", async () => {
  const { APP_DB_ENDPOINT_SHA256, ...rest } = env;
  const { run, calls } = fixture();
  assert.equal((await run(request(), rest)).status, 503);
  for (const value of [
    "",
    "a".repeat(63),
    "0".repeat(65),
    "g".repeat(64),
    APP_DB_ENDPOINT_SHA256.toUpperCase(),
  ]) {
    assert.equal(
      (await run(request(), { ...rest, APP_DB_ENDPOINT_SHA256: value })).status,
      503,
    );
  }
  assert.equal(calls.length, 0);
});

test("pinned host URLs never change scheduler destination or request body", async () => {
  for (const fields of acceptedConnections) {
    const { run, calls } = fixture();
    assert.equal((await run(request(), { ...env, ...metadata, ...fields })).status, 202);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, `${env.WAKE_DISPATCHER_URL}/v1/due`);
    assert.equal(await calls[0].text(), "");
  }
});

test("scheduler rejects malformed metadata and unexpected authority before sending", async () => {
  const { run, calls } = fixture();
  for (const fields of [
    ...rejectedMetadata,
    ...rejectedConnections,
    { EXPORT_HOST: "ep-local.a1.ap-southeast-1.aws.neon.tech" },
    { ...metadata, EXPORT_PASSWORD: "synthetic" },
    { ...metadata, WAKE_EXPORT_WEB_KEY: randomBytes(32).toString("hex") },
  ]) {
    const response = await run(request(), { ...env, ...fields });
    assert.equal(response.status, 503);
    assert.equal(await response.text(), "");
    assert.equal(calls.length, 0);
  }
});

test("untrusted ingress, authority leakage and schedule mismatches make zero calls", async () => {
  const { run, calls } = fixture();
  for (const req of [
    publicIngress(request()),
    request("reconcile"),
    request("missed"),
    request("monthly", "2026-12-22T17:20:00Z"),
    request("missed", "2026-12-23T16:00:00Z"),
  ]) {
    const result = await run(req);
    assert.ok(!result.ok);
    assert.equal(await result.text(), "");
  }
  for (const key of [
    "DATABASE_URL",
    "DATABASE_URL_UNPOOLED",
    "PGHOST",
    "BACKUP_DSN",
    "AWS_ACCESS_KEY_ID",
    "S3_REGION",
    "BUCKET",
    "CREDENTIAL_PRIVATE_KEY",
    "WAKE_DUE_KEY",
    "WAKE_WORKER_URL",
    "WAKE_QUEUED_KEY",
    "MIGRATION_URL",
    "MEGA_PASSWORD",
    "NODE_TLS_REJECT_UNAUTHORIZED",
    "EXPORT_URL",
    "STORAGE",
    "NEON_API_KEY",
  ]) {
    assert.ok(!(await run(request(), { ...env, [key]: "" })).ok);
  }
  for (const changed of [
    ...[
      "",
      "http://synthetic.up.railway.app",
      "https://bad.invalid",
      "https://a.b.up.railway.app",
      "https://synthetic.up.railway.app:443",
      "https://user@synthetic.up.railway.app",
      "https://synthetic.up.railway.app/",
      "https://synthetic.up.railway.app?x=1",
      "https://synthetic.up.railway.app@other.invalid",
    ].map((WAKE_DISPATCHER_URL) => ({ WAKE_DISPATCHER_URL })),
    { MONTHLY_TRIGGER_ID: "" },
    { MONTHLY_TRIGGER_ID: undefined },
    { MISSED_TRIGGER_ID: ids.monthly },
    { WAKE_SCHEDULER_KEY: "short" },
  ]) {
    assert.ok(!(await run(request(), { ...env, ...changed })).ok);
  }
  assert.equal(calls.length, 0);
});

test("a cold start and lost response retry one fixed empty POST with fresh signatures", async () => {
  const { run, calls, sent } = fixture([502, new Error(diagnostic), 202]);
  const result = await run();
  assert.equal(result.status, 202);
  assert.equal(await result.text(), "");
  assert.deepEqual(sent, [0, 2000, 6000]);
  for (const call of calls) {
    assert.equal(call.url, "https://synthetic-dispatcher.up.railway.app/v1/due");
    assert.equal(call.redirect, "manual");
    assert.equal(call.method, "POST");
    assert.equal(await call.text(), "");
    assert.equal(call.headers.has(header), false);
    assert.ok(!JSON.stringify([...call.headers]).includes(diagnostic));
  }
  assert.equal(new Set(calls.map((c) => c.headers.get("X-Wake-Event"))).size, 1);
  assert.equal(new Set(calls.map((c) => c.headers.get("X-Wake-Nonce"))).size, 3);
  assert.deepEqual(
    calls.map((c) => Number(c.headers.get("X-Wake-Timestamp"))),
    sent.map((ms) => (wall + ms) / 1000),
  );
});

test("each occurrence has one stable event independent of provider diagnostics and delivery order", async () => {
  const { run, calls, advanceTo } = fixture();
  for (const req of [
    request("missed", "2026-12-23T16:05:00Z"),
    request(),
    request("reconcile", "2026-12-22T17:20:00Z"),
    request(),
  ]) {
    assert.equal((await run(req)).status, 202);
  }
  const ids = calls.map((call) => call.headers.get("X-Wake-Event"));
  assert.equal(ids[1], ids[3]);
  assert.equal(new Set(ids).size, 3);

  const january = request("monthly", "2027-01-22T17:00:00Z");
  advanceTo("2027-01-22T17:00:00Z");
  assert.equal((await run(january.clone())).status, 202);
  advanceTo("2027-01-22T17:10:00Z");
  assert.equal((await run(january)).status, 202);
  const next = calls[4].headers.get("X-Wake-Event");
  assert.ok(next && !ids.includes(next));
  assert.equal(calls[5].headers.get("X-Wake-Event"), next);
});

test("never follow redirects, accept unexpected replies or extend the application budget", async () => {
  for (const code of [200, 204, 307, 400, 401, 403, 404]) {
    const { run, calls } = fixture([code]);
    assert.equal((await run()).status, 503);
    assert.equal(calls.length, 1);
  }
  const { run, sent } = fixture([new Response("1", { status: 202 }), 429, 503]);
  const failed = await run();
  assert.equal(failed.status, 503);
  assert.equal(failed.headers.get("Retry-After"), null);
  assert.equal(await failed.text(), "");
  assert.deepEqual(sent, [0, 2000, 6000]);
  const stalled = fixture([503], 6000);
  assert.equal((await stalled.run()).status, 503);
  assert.deepEqual(stalled.sent, [0]);
});

test("integration: a stalled dispatcher is aborted before retrying", async () => {
  const calls: number[] = [];
  const server = createServer((_req, res) => {
    calls.push(performance.now());
    if (calls.length === 1) return;
    res.writeHead(202, { "Content-Length": "0" }).end();
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const address = server.address();
    assert.ok(address && typeof address !== "string");
    const firstSignals: AbortSignal[] = [];
    const handler = scheduler(env, {
      wall: () => wall,
      monotonic: () => performance.now(),
      sleep: (ms) => sleep(ms),
      send: (req) => {
        firstSignals.push(req.signal);
        return fetch(`http://127.0.0.1:${address.port}/v1/due`, {
          method: req.method,
          headers: req.headers,
          redirect: req.redirect,
          signal: AbortSignal.any([req.signal, AbortSignal.timeout(4000)]),
        });
      },
    });
    assert.equal((await handler.fetch(request())).status, 202);
    assert.equal(calls.length, 2);
    assert.equal(firstSignals[0].aborted, true);
    assert.ok(calls[1] - calls[0] < 3000);
  } finally {
    server.closeAllConnections();
    server.close();
  }
});

test("integration: scheduler entry and disabled schedules are isolated", async () => {
  const triggers = config.triggers;
  assert.deepEqual(Object.keys(config.functions ?? {}), ["scheduler"]);
  assert.deepEqual(Object.keys(triggers ?? {}).sort(), ["missed", "monthly", "reconcile"]);
  for (const [name, cron] of Object.entries({
    monthly: "0 17 22 * *",
    reconcile: "20 17 22 * *",
    missed: "5 16 23 * *",
  })) {
    assert.deepEqual(triggers?.[name], {
      type: "schedule",
      function: "scheduler",
      functionPath: "/schedule",
      enabled: false,
      cron,
    });
  }
  const { metafile } = await build({
    entryPoints: ["scheduler/index.ts"],
    bundle: true,
    format: "esm",
    platform: "node",
    target: "node24",
    metafile: true,
    write: false,
  });
  assert.deepEqual(Object.keys(metafile.inputs).sort(), [
    "endpoint.ts",
    "metadata.ts",
    "scheduler/index.ts",
    "trigger.ts",
  ]);
  for (const output of Object.values(metafile.outputs)) {
    for (const dependency of output.imports)
      assert.match(dependency.path, /^node:(crypto|timers\/promises)$/);
  }
});
