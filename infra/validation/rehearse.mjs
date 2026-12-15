// Synthetic delivery only. All transports are pinned to the isolated network namespace.
import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
const { now, env, name, crash, port, hint, failure } = JSON.parse(readFileSync(0, "utf8"));
Date.now = () => now;

function delivery(name, path) {
  const invocation_id = randomUUID();
  const trigger = { id: env[`${name.toUpperCase()}_TRIGGER_ID`], name, type: "schedule" };
  return new Request(`https://function.invalid/${path}`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "X-Neon-Trigger-Invocation-Id": invocation_id,
    },
    body: JSON.stringify({
      version: 1,
      invocation_id,
      trigger,
      data: { scheduled_at: new Date(now).toISOString().replace(".000Z", "Z") },
      previous_attempts: [],
      previous_attempts_omitted: 0,
    }),
  });
}

if (name === "scheduler") {
  const { scheduler } = await import("./scheduler/index.ts");
  const attempts = [];
  let elapsed = 0;
  const fn = scheduler(env, {
    wall: () => now,
    monotonic: () => elapsed,
    sleep: async (ms) => {
      elapsed += ms;
    },
    async send(req) {
      if (failure === "cold" && !attempts.length) {
        attempts.push(502);
        return new Response(null, { status: 502 });
      }
      if (failure === "denied") req.headers.set("X-Wake-Signature", "bad");
      const r = await fetch("http://127.0.0.1:8001/v1/due", req);
      attempts.push(r.status);
      if (failure === "cold" && attempts.length === 2) {
        await r.body.cancel();
        throw Error();
      }
      return r;
    },
  });
  const status = (await fn.fetch(delivery("monthly", "schedule"))).status;
  console.log(JSON.stringify({ status, attempts }));
} else {
  const { Client } = await import("pg");
  const { S3Client } = await import("@aws-sdk/client-s3");
  const { exporter, database } = await import("./exporter/index.ts");
  const { Queue } = await import("./exporter/queue.ts");
  const { Bucket, storage } = await import("./exporter/bucket.ts");
  const pg = (role) =>
    new Client({
      ...database(env, role),
      host: "127.0.0.1",
      ssl: { ca: readFileSync("/tmp/ca.crt"), rejectUnauthorized: true },
    });
  const s3 = new S3Client({
    ...storage(env),
    endpoint: `http://127.0.0.1:${port}`,
    forcePathStyle: true,
  });
  class LocalBucket extends Bucket {
    async create(key, payload) {
      const result = await super.create(key, payload);
      if (crash) process.exit(43);
      return result;
    }
  }
  let count;
  const fn = exporter(env, async () => {
    count = await new Queue(
      pg("backup"),
      pg("cleanup"),
      new LocalBucket(s3, env.EXPORT_BUCKET),
    ).drain();
  });
  const req = hint
    ? new Request("https://function.invalid/v1/drain", { method: "POST", headers: hint })
    : delivery("sweep", "sweep");
  const status = (await fn.fetch(req)).status;
  s3.destroy();
  console.log(JSON.stringify({ status, count }));
}
