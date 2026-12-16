import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";
import { isolatedHost } from "../endpoint.ts";
import { isSandboxMetadata } from "../metadata.ts";
import { scheduledAt, type Schedule } from "../trigger.ts";

const runtime = {
  wall: Date.now,
  monotonic: () => performance.now(),
  sleep: (ms: number): Promise<void> => sleep(ms),
  send: (req: Request) => fetch(req),
};
type Runtime = typeof runtime;
const path = "/v1/due";
const transient = new Set([408, 429, 500, 502, 503, 504]);
const emptyHash = createHash("sha256").digest("hex");
const allowed = new Set([
  "APP_DB_ENDPOINT_SHA256",
  "FUNCTION_DB_ENDPOINT_ID",
  "DATABASE_URL",
  "DATABASE_URL_UNPOOLED",
  "WAKE_SCHEDULER_KEY",
  "WAKE_DISPATCHER_URL",
  "MONTHLY_TRIGGER_ID",
  "RECONCILE_TRIGGER_ID",
  "MISSED_TRIGGER_ID",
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
const dispatcher = /^https:\/\/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.up\.railway\.app$/;

function schedule(
  name: string,
  id: string | undefined,
  day: number,
  hour: number,
  minute: number,
): Schedule {
  return {
    id,
    name,
    matches: (at) =>
      at.getUTCDate() === day && at.getUTCHours() === hour && at.getUTCMinutes() === minute,
  };
}

function sign(key: string, event: string, now: number) {
  const stamp = String(Math.floor(now / 1000));
  const nonce = randomBytes(16).toString("hex");
  const message = [
    "1",
    "scheduler",
    "dispatcher",
    "POST",
    path,
    stamp,
    event,
    nonce,
    emptyHash,
  ].join("\n");
  return {
    "X-Wake-Version": "1",
    "X-Wake-Sender": "scheduler",
    "X-Wake-Audience": "dispatcher",
    "X-Wake-Event": event,
    "X-Wake-Nonce": nonce,
    "X-Wake-Timestamp": stamp,
    "X-Wake-Signature": createHmac("sha256", Buffer.from(key, "hex"))
      .update(message)
      .digest("hex"),
  };
}

async function wake(origin: string, key: string, at: number, clock: Runtime): Promise<boolean> {
  const start = clock.monotonic();
  // The same UTC slot remains one event across provider deliveries and key rotations.
  const event = createHash("sha256").update(`scheduler/due/${at}`).digest("hex").slice(0, 32);
  for (const offset of [0, 2000, 6000]) {
    const delay = start + offset - clock.monotonic();
    if (delay > 0) await clock.sleep(Math.ceil(delay));
    const sent = clock.monotonic();
    const deadline = Math.min(start + 8000, sent + 2000);
    const remaining = Math.floor(deadline - sent);
    if (remaining <= 0) break;
    const signal = AbortSignal.timeout(remaining);
    const request = new Request(origin + path, {
      method: "POST",
      headers: sign(key, event, clock.wall()),
      redirect: "manual",
      signal,
    });
    try {
      const response = await clock.send(request);
      if (
        response.status === 202 &&
        response.headers.get("Content-Length") === "0" &&
        !response.headers.has("Transfer-Encoding")
      ) {
        const first = await response.body?.getReader().read();
        if ((!first || first.done) && !signal.aborted && clock.monotonic() < deadline)
          return true;
      } else {
        void response.body?.cancel().catch(() => {});
        if (response.status !== 202 && !transient.has(response.status)) return false;
      }
    } catch {
      // A lost reply may hide acceptance. Retry the same event with a new nonce.
    }
  }
  return false;
}

export function scheduler(env: NodeJS.ProcessEnv, clock: Runtime = runtime) {
  return {
    async fetch(request: Request): Promise<Response> {
      const { WAKE_SCHEDULER_KEY: key, WAKE_DISPATCHER_URL: origin } = env;
      const digest = env.APP_DB_ENDPOINT_SHA256;
      if (
        !digest ||
        !/^[a-f0-9]{64}$/.test(digest) ||
        !isolatedHost(env, (id) =>
          timingSafeEqual(createHash("sha256").update(id).digest(), Buffer.from(digest, "hex")),
        ) ||
        !key ||
        !/^[a-f0-9]{64}$/.test(key) ||
        !origin ||
        !dispatcher.test(origin) ||
        Object.keys(env).some(
          (name) =>
            !allowed.has(name) &&
            !(modes.has(name) && modes.get(name) === env[name]) &&
            !isSandboxMetadata(name, env[name]),
        )
      ) {
        return new Response(null, { status: 503 });
      }
      const at = await scheduledAt(
        request,
        "/schedule",
        [
          schedule("monthly", env.MONTHLY_TRIGGER_ID, 22, 17, 0),
          schedule("reconcile", env.RECONCILE_TRIGGER_ID, 22, 17, 20),
          schedule("missed", env.MISSED_TRIGGER_ID, 23, 16, 5),
        ],
        clock.wall(),
      );
      if (at === null) return new Response(null, { status: 403 });
      const accepted = await wake(origin, key, at, clock);
      return new Response(null, { status: accepted ? 202 : 503 });
    },
  };
}

export default scheduler(process.env);
