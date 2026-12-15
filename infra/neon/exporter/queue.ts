import { createHash } from "node:crypto";
import type { Client } from "pg";
import { type Bucket, sealedLimit } from "./bucket.ts";

type ObjectRow = { id: string; object_name: string; digest: string };
type Claim = ObjectRow & {
  payload: Buffer | null;
  stale: boolean;
  attempts: number;
  claim: string;
};

// Both logins are dedicated, direct PG17 sessions. Fail closed on role drift,
// including a single unrelated column grant or an inherited owner role.
async function connect(client: Client, role: "backup" | "cleanup") {
  await client.connect();
  const result = await client.query(
    `
    SELECT current_user = $1 AND session_user = current_user
      AND current_setting('server_version_num')::int / 10000 = 17
      AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
      AND NOT has_database_privilege(current_database(),'CREATE')
      AND NOT has_schema_privilege('public','CREATE')
      AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
      AND NOT EXISTS (
        SELECT FROM pg_sequence WHERE has_sequence_privilege(seqrelid,'USAGE,SELECT,UPDATE'))
      AND NOT EXISTS (
        SELECT FROM information_schema.column_privileges
        WHERE table_schema NOT IN ('pg_catalog','information_schema')
        AND (table_schema <> 'public' OR table_name <> 'activity_backuprequest'
          OR is_grantable='YES' OR NOT (
            (privilege_type='SELECT' AND column_name = ANY($2::text[]))
            OR (privilege_type='UPDATE' AND column_name = ANY($3::text[])))))
      AND NOT EXISTS (
        SELECT FROM information_schema.table_privileges
        WHERE table_schema NOT IN ('pg_catalog','information_schema'))
      AS restricted
    FROM pg_roles r WHERE rolname=current_user`,
    [
      `phase4_${role}`,
      [
        "id",
        "category",
        "status",
        "requested_at",
        "next_attempt_at",
        "object_name",
        "cleanup_pending",
        "digest",
        ...(role === "backup" ? ["attempts", "claim", "verified_at", "payload"] : []),
      ],
      [
        "status",
        "payload",
        "next_attempt_at",
        "claim",
        "cleanup_pending",
        ...(role === "backup" ? ["attempts", "verified_at"] : []),
      ],
    ],
  );
  if (!result.rows[0]?.restricted) throw Error();
}

const held = `EXISTS(SELECT FROM pg_locks WHERE locktype='advisory'
  AND pid=pg_backend_pid() AND classid=0 AND objid=472302 AND objsubid=1
  AND mode='ExclusiveLock' AND granted)`;

const eligible = "(category='monthly' OR requested_at > now()-interval '1440 hours')";

export class Queue {
  private backup: Client;
  private cleanup: Client;
  private bucket: Bucket;
  private lost = false;
  private clock: () => number;

  constructor(
    backup: Client,
    cleanup: Client,
    bucket: Bucket,
    clock = () => performance.now(),
  ) {
    this.clock = clock;
    this.backup = backup;
    this.cleanup = cleanup;
    this.bucket = bucket;
    const lost = () => {
      this.lost = true;
    };
    for (const client of [backup, cleanup]) {
      client.on("error", lost);
      client.on("end", lost);
    }
  }

  async drain(): Promise<number> {
    // Stop starting work after ten minutes. Allow the current item to finish.
    const deadline = this.clock() + 600_000;
    let verified = 0;
    try {
      await connect(this.backup, "backup");
      if (
        !(await this.backup.query("SELECT pg_try_advisory_lock(472302) AS acquired")).rows[0]
          .acquired
      )
        return 0;
      await connect(this.cleanup, "cleanup");
      for (let i = 0; i < 25 && this.clock() < deadline; i++) {
        const claim = await this.claim();
        if (!claim) break;
        if (await this.export(claim)) verified++;
      }
      await this.retire(deadline);
      return verified;
    } finally {
      // Closing the direct client releases the session lock even on failure.
      await Promise.allSettled([this.cleanup.end(), this.backup.end()]);
    }
  }

  private async guard() {
    if (
      this.lost ||
      !(await this.backup.query(`SELECT ${held} AS held`)).rows[0].held ||
      this.lost
    )
      throw Error();
  }

  private async claim(): Promise<Claim | undefined> {
    // One autocommitted statement. Count every new write before returning bytes.
    const result = await this.backup.query<Claim>(
      `
      WITH candidate AS (
        SELECT id,status='running' AS stale FROM activity_backuprequest
        WHERE ${held} AND ${eligible} AND next_attempt_at <= now()
          AND (status='running' OR (status IN ('pending','retry') AND attempts<3))
        ORDER BY requested_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
      )
      UPDATE activity_backuprequest b SET claim=gen_random_uuid(),status='running',
        attempts=attempts+CASE WHEN stale THEN 0 ELSE 1 END,
        next_attempt_at=now()+interval '15 minutes'
      FROM candidate WHERE b.id=candidate.id
      RETURNING b.id,b.claim,b.object_name,b.digest,b.attempts,stale,
        CASE WHEN octet_length(payload) BETWEEN 48 AND $1 THEN payload END AS payload`,
      [sealedLimit],
    );
    return result.rows[0];
  }

  private async readback(row: ObjectRow) {
    await this.guard();
    const object = await this.bucket.read(row.object_name).catch(() => undefined);
    if (object === undefined) return "unavailable";
    if (object === null) return "missing";
    return object.digest === row.digest ? "match" : "mismatch";
  }

  private async export(row: Claim) {
    const current = `WHERE id=$1 AND claim=$2 AND status='running' AND ${held} AND ${eligible}`;
    const params = [row.id, row.claim];
    let ok = false;
    if (row.stale) {
      const check = await this.readback(row);
      // Keep the renewed lease for another read-only pass during suspension.
      if (check === "unavailable") return false;
      ok = check === "match";
    }
    if (!ok && row.stale && row.attempts < 3) {
      const added = await this.backup.query(
        `UPDATE activity_backuprequest SET attempts=attempts+1 ${current}`,
        params,
      );
      if (!added.rowCount) return false;
      row.attempts++;
      row.stale = false;
    }
    if (
      !row.stale &&
      row.payload &&
      createHash("sha256").update(row.payload).digest("hex") === row.digest
    ) {
      await this.guard();
      // A lost PUT reply may hide a successful write, even on attempt three.
      const write = await this.bucket
        .create(row.object_name, row.payload)
        .catch(() => undefined);
      const check = await this.readback(row);
      // Reconcile any possible write before spending another attempt while
      // reads are unavailable. A final miss also gets a lease for late commits.
      if (
        write !== "rejected" &&
        (check === "unavailable" || (row.attempts === 3 && check === "missing"))
      )
        return false;
      ok = check === "match";
    }
    await this.guard();
    const change = ok
      ? "status='verified', verified_at=now(), payload=NULL, next_attempt_at=NULL"
      : row.attempts === 3
        ? "status='failed', cleanup_pending=true, payload=NULL, next_attempt_at=NULL"
        : "status='retry', next_attempt_at=now()+CASE WHEN attempts=1 THEN interval '5 minutes' ELSE interval '30 minutes' END";
    const finished = await this.backup.query(
      `UPDATE activity_backuprequest SET claim=NULL, ${change} ${current}`,
      params,
    );
    return ok && finished.rowCount === 1;
  }

  private async retire(deadline: number) {
    await this.guard();
    await this.cleanup.query(`
      WITH ranked AS (
        SELECT id,row_number() OVER (PARTITION BY category ORDER BY requested_at DESC,id DESC) AS rank
        FROM activity_backuprequest WHERE status='verified'
      )
      UPDATE activity_backuprequest SET status='deleting', payload=NULL, claim=NULL,
        next_attempt_at=CASE WHEN status='running' THEN next_attempt_at END
      WHERE status NOT IN ('deleting','expired') AND
        (NOT ${eligible} OR id IN (SELECT id FROM ranked WHERE rank>3))`);
    const pending = `(status='deleting' OR (status='failed' AND cleanup_pending))`;
    // Expire the row on time, but wait out any in-flight PUT before cleanup.
    const result = await this.cleanup.query<ObjectRow>(`
      SELECT id,object_name,digest FROM activity_backuprequest WHERE ${pending}
        AND (next_attempt_at IS NULL OR next_attempt_at <= now())
      ORDER BY coalesce(next_attempt_at,requested_at),id LIMIT 100`);
    for (const row of result.rows) {
      if (this.clock() >= deadline) break;
      await this.guard();
      const deleted = await this.remove(row);
      await this.guard();
      // On cleanup rows only, next_attempt_at records when the last try
      // finished. Rotate failures behind older work without delaying a retry.
      await this.cleanup.query(
        deleted
          ? `
        UPDATE activity_backuprequest SET cleanup_pending=false,next_attempt_at=NULL,
          status=CASE WHEN status='deleting' THEN 'expired' ELSE status END
        WHERE id=$1 AND ${pending}`
          : `UPDATE activity_backuprequest SET next_attempt_at=now() WHERE id=$1 AND ${pending}`,
        [row.id],
      );
    }
  }

  private async remove(row: ObjectRow): Promise<boolean> {
    const object = await this.bucket.read(row.object_name).catch(() => undefined);
    if (object === null) return true;
    // Never delete an unknown collision. Fence a change between GET and DELETE.
    if (!object || object.digest !== row.digest || !object.tag) return false;
    await this.guard();
    return this.bucket.delete(row.object_name, object.tag).then(
      () => true,
      () => false,
    );
  }
}
