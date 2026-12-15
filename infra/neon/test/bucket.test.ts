import assert from "node:assert/strict";
import { randomBytes, randomUUID } from "node:crypto";
import { Readable } from "node:stream";
import test from "node:test";
import { S3Client } from "@aws-sdk/client-s3";
import { Bucket, storage } from "../exporter/bucket.ts";

test("the SDK emits one signed, conditional PUT to one fixed virtual host", async () => {
  const env = {
    EXPORT_ACCESS_ID: randomBytes(12).toString("hex"),
    EXPORT_ACCESS_SECRET: randomBytes(24).toString("hex"),
  };
  const payload = randomBytes(80);
  const id = randomUUID();
  let calls = 0;
  const client = new S3Client({
    ...storage(env),
    requestHandler: {
      async handle(req: {
        method: string;
        hostname: string;
        path: string;
        protocol: string;
        headers: Record<string, string>;
        body: Uint8Array;
      }) {
        calls++;
        assert.equal(req.protocol, "https:");
        assert.equal(req.hostname, "synthetic-bucket.t3.storageapi.dev");
        assert.equal(req.path, `/${id.replaceAll("-", "")}.sealed`);
        assert.equal(req.method, "PUT");
        assert.equal(req.headers["if-none-match"], "*");
        assert.ok(req.headers.authorization.includes(`${env.EXPORT_ACCESS_ID}/`));
        assert.ok(req.headers.authorization.includes("/auto/s3/"));
        assert.deepEqual(Buffer.from(req.body), payload);
        throw Object.assign(Error("synthetic failure"), { name: "TimeoutError" });
      },
    },
  });
  try {
    const bucket = new Bucket(client, "synthetic-bucket");
    for (const invalid of [
      "",
      `${id}/other`,
      id.toUpperCase(),
      `../${id}`,
      id.replaceAll("-", ""),
    ]) {
      await assert.rejects(bucket.create(invalid, payload));
      await assert.rejects(bucket.read(invalid));
      await assert.rejects(bucket.delete(invalid, '"tag"'));
    }
    await assert.rejects(bucket.create(id, Buffer.alloc(20_000_049)));
    assert.equal(calls, 0);
    await assert.rejects(bucket.create(id, payload), /synthetic failure/);
    assert.equal(calls, 1);
  } finally {
    client.destroy();
  }
});

test("oversized and truncated GETs cannot verify, even without a length header", async () => {
  const settings = storage({
    EXPORT_ACCESS_ID: randomUUID(),
    EXPORT_ACCESS_SECRET: randomUUID(),
  });
  for (const [length, chunkSize] of [
    [20_000_049, 0],
    [81, 80],
    [undefined, 20_000_049],
  ] as const) {
    let consumed = 0;
    const body = Readable.from(
      (async function* () {
        consumed++;
        yield Buffer.alloc(chunkSize);
      })(),
    );
    const client = new S3Client({
      ...settings,
      requestHandler: {
        async handle() {
          return {
            response: {
              statusCode: 200,
              headers: length ? { "content-length": String(length) } : {},
              body,
            },
          };
        },
      },
    });
    try {
      await assert.rejects(new Bucket(client, "synthetic-bucket").read(randomUUID()));
      assert.equal(body.destroyed, true);
      if (length === 20_000_049) assert.equal(consumed, 0);
    } finally {
      client.destroy();
    }
  }
});
