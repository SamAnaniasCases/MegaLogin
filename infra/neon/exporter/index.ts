import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import { S3Client } from "@aws-sdk/client-s3";
import { Client } from "pg";
import { directEndpoint, isolatedHost } from "../endpoint.ts";
import { isSandboxMetadata } from "../metadata.ts";
import { scheduledAt } from "../trigger.ts";
import { Bucket, storage } from "./bucket.ts";
import { Queue } from "./queue.ts";

const allowed = new Set([
  "FUNCTION_DB_ENDPOINT_ID",
  "DATABASE_URL",
  "DATABASE_URL_UNPOOLED",
  "EXPORT_HOST",
  "EXPORT_DATABASE",
  "EXPORT_PASSWORD",
  "CLEANUP_PASSWORD",
  "EXPORT_BUCKET",
  "EXPORT_ACCESS_ID",
  "EXPORT_ACCESS_SECRET",
  "WAKE_EXPORT_WEB_KEY",
  "WAKE_EXPORT_WORKER_KEY",
  "SWEEP_TRIGGER_ID",
  "NODE_ENV",
  "PATH",
  "HOME",
  "TMPDIR",
  "LANG",
  "TZ",
]);
const modes = new Map([
  ["MEGA_MODE", "simulated"],
  ["NOTICE_MODE", "simulated"],
  ["MEGA_LIVE_ENABLED", "false"],
  ["MEGA_SCHEDULING_ENABLED", "false"],
]);
const signature = /^[0-9a-f]{64}$/;
const opaque = /^[0-9a-f]{32}$/;
const empty = createHash("sha256").digest("hex");

function isolated(env: NodeJS.ProcessEnv) {
  const application = directEndpoint(env.EXPORT_HOST);
  const secrets = [
    env.EXPORT_PASSWORD,
    env.CLEANUP_PASSWORD,
    env.EXPORT_ACCESS_ID,
    env.EXPORT_ACCESS_SECRET,
    env.WAKE_EXPORT_WEB_KEY,
    env.WAKE_EXPORT_WORKER_KEY,
  ];
  return (
    Object.keys(env).every(
      (name) =>
        allowed.has(name) ||
        (modes.has(name) && modes.get(name) === env[name]) ||
        isSandboxMetadata(name, env[name]),
    ) &&
    secrets.every((value) => value?.trim()) &&
    new Set(secrets).size === secrets.length &&
    signature.test(env.WAKE_EXPORT_WEB_KEY ?? "") &&
    signature.test(env.WAKE_EXPORT_WORKER_KEY ?? "") &&
    application !== null &&
    isolatedHost(env, (id) => id === application) &&
    /^[a-zA-Z0-9_-]{1,63}$/.test(env.EXPORT_DATABASE ?? "") &&
    /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(env.EXPORT_BUCKET ?? "")
  );
}

export function database(env: NodeJS.ProcessEnv, role: "backup" | "cleanup") {
  return {
    host: env.EXPORT_HOST,
    port: 5432,
    database: env.EXPORT_DATABASE,
    user: `phase4_${role}`,
    password: role === "backup" ? env.EXPORT_PASSWORD : env.CLEANUP_PASSWORD,
    ssl: { rejectUnauthorized: true },
    connectionTimeoutMillis: 5000,
    statement_timeout: 15000,
    query_timeout: 20000,
    lock_timeout: 2000,
    options: "-c search_path=pg_catalog,public -c timezone=UTC",
  };
}

async function run(env: NodeJS.ProcessEnv) {
  const s3 = new S3Client(storage(env));
  try {
    const queue = new Queue(
      new Client(database(env, "backup")),
      new Client(database(env, "cleanup")),
      new Bucket(s3, env.EXPORT_BUCKET ?? ""),
    );
    return await queue.drain();
  } finally {
    s3.destroy();
  }
}

const fields = new Set(
  ["version", "sender", "audience", "timestamp", "event", "nonce", "signature"].map(
    (k) => `x-wake-${k}`,
  ),
);
const forbidden = [
  "x-http-method-override",
  "x-method-override",
  "x-http-method",
  "x-original-url",
  "x-rewrite-url",
  "transfer-encoding",
  "x-neon-trigger-invocation-id",
];

async function hint(request: Request, env: NodeJS.ProcessEnv, recent: Map<string, number>) {
  const path = "/v1/drain";
  const h = request.headers;
  const sender = h.get("x-wake-sender");
  const stamp = h.get("x-wake-timestamp") ?? "";
  const nonce = h.get("x-wake-nonce") ?? "";
  const event = h.get("x-wake-event") ?? "";
  const signed = h.get("x-wake-signature") ?? "";
  if (
    request.method !== "POST" ||
    request.url !== new URL(request.url).origin + path ||
    h.get("content-length") !== "0" ||
    forbidden.some((name) => h.has(name)) ||
    [...h.keys()].some((k) => k.startsWith("x-wake-") && !fields.has(k)) ||
    h.get("x-wake-version") !== "1" ||
    h.get("x-wake-audience") !== "exporter" ||
    (sender !== "web" && sender !== "worker") ||
    !/^[1-9][0-9]{9}$/.test(stamp) ||
    !opaque.test(event) ||
    !opaque.test(nonce) ||
    !signature.test(signed)
  )
    return false;
  const key = sender === "web" ? env.WAKE_EXPORT_WEB_KEY : env.WAKE_EXPORT_WORKER_KEY;
  if (!key) return false;
  const message = ["1", sender, "exporter", "POST", path, stamp, event, nonce, empty].join(
    "\n",
  );
  const expected = createHmac("sha256", Buffer.from(key, "hex")).update(message).digest();
  if (!timingSafeEqual(expected, Buffer.from(signed, "hex"))) return false;
  if (request.body && !(await request.body.getReader().read()).done) return false;
  const now = Math.floor(Date.now() / 1000);
  if (Math.abs(now - Number(stamp)) > 60) return false;
  // Replay filtering is per isolate. The PG lock and claims handle duplicate wakes across isolates.
  for (const [id, expiry] of recent) if (expiry <= now) recent.delete(id);
  if (recent.size >= 1024 || recent.has(nonce)) return false;
  recent.set(nonce, now + 121);
  return true;
}

export function exporter(env: NodeJS.ProcessEnv, drain = () => run(env)) {
  const recent = new Map<string, number>();
  return {
    async fetch(request: Request): Promise<Response> {
      try {
        if (!isolated(env)) return new Response(null, { status: 503 });
        const sweep = await scheduledAt(
          request,
          "/sweep",
          [
            {
              id: env.SWEEP_TRIGGER_ID,
              name: "sweep",
              matches: (at) => [15, 45].includes(at.getUTCMinutes()),
            },
          ],
          Date.now(),
        );
        if (sweep === null && !(await hint(request, env, recent)))
          return new Response(null, { status: 403 });
        await drain();
        return new Response(null, { status: 202 });
      } catch {
        return new Response(null, { status: 503 });
      }
    },
  };
}

export default exporter(process.env);
