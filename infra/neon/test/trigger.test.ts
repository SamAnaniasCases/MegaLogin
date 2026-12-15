import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { scheduledAt } from "../trigger.ts";

const date = "2026-12-22T17:00:00Z";
const now = Date.parse(date);
const id = `trigger-${randomUUID()}`;
const trigger = { id, name: "monthly", type: "schedule" };
const header = "X-Neon-Trigger-Invocation-Id";
const payload = {
  version: 1,
  invocation_id: randomUUID(),
  trigger,
  data: { scheduled_at: date },
  previous_attempts: [],
  previous_attempts_omitted: 0,
};
const monthly = {
  id,
  name: "monthly",
  matches: (at: Date) =>
    at.getUTCDate() === 22 && at.getUTCHours() === 17 && at.getUTCMinutes() === 0,
};
const parse = (request: Request, time = now) =>
  scheduledAt(request, "/schedule", [monthly], time);

function delivery(body: unknown = payload, path = "/schedule", method = "POST") {
  return new Request(`https://function.invalid${path}`, {
    method,
    headers: { [header]: payload.invocation_id, "Content-Type": "application/json" },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}

test("accept the UTC occurrence up to the provider lifetime, including year rollover", async () => {
  assert.equal(await parse(delivery()), now);
  assert.equal(await parse(delivery(), now + 72 * 3600000), now);
  assert.equal(await parse(delivery(), now + 72 * 3600000 + 1), null);
  assert.equal(await parse(delivery(), now - 1), null);
  const january = "2027-01-22T17:00:00Z";
  assert.equal(
    await parse(delivery({ ...payload, data: { scheduled_at: january } }), Date.parse(january)),
    Date.parse(january),
  );
});

test("deny malformed, misrouted or unrelated schedule envelopes", async () => {
  const missing = delivery();
  missing.headers.delete(header);
  const duplicate = delivery();
  duplicate.headers.append(header, payload.invocation_id);
  const media = delivery();
  media.headers.set("Content-Type", "text/plain");
  for (const request of [
    missing,
    duplicate,
    media,
    delivery("{"),
    delivery(null),
    delivery([]),
    delivery({ ...payload, previous_attempts: ["a".repeat(65536)] }),
    delivery(payload, "/schedule", "PUT"),
    delivery(payload, "/other"),
    delivery(payload, "/schedule?clock=now"),
    delivery(payload, "/schedule?"),
    ...[
      { version: "1" },
      { version: 2 },
      { invocation_id: "different" },
      { trigger: null },
      { trigger: { ...trigger, id: `trigger-${randomUUID()}` } },
      { trigger: { ...trigger, type: "storage_object_created" } },
      { trigger: { ...trigger, name: "late" } },
      { data: null },
      { data: { ...payload.data, link: 1 } },
      { scenario: "success" },
      ...[
        "2026-12-22T16:59:00Z",
        "2026-12-22T17:00:01Z",
        "2026-12-22T17:00:00.001Z",
        "2026-12-23T01:00:00+08:00",
        "2026-12-22",
        "2026-13-22T17:00:00Z",
        null,
      ].map((scheduled_at) => ({ data: { scheduled_at } })),
    ].map((change) => delivery({ ...payload, ...change })),
  ])
    assert.equal(await parse(request, now + 60000), null);
});
