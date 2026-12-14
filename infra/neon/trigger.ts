export type Schedule = {
  id: string | undefined;
  name: string;
  matches: (at: Date) => boolean;
};

function shape(value: unknown, fields: string[]): value is Record<string, unknown> {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    Object.keys(value).every((field) => fields.includes(field))
  );
}

// Neon retains up to 32 KiB of diagnostics. Bound the full envelope even without Content-Length.
async function readEnvelope(request: Request): Promise<unknown> {
  const reader = request.body?.getReader();
  if (!reader) return null;
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let bytes = 0;
  let text = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return JSON.parse(text + decoder.decode());
    bytes += value.byteLength;
    if (bytes > 65536) {
      void reader.cancel().catch(() => {});
      return null;
    }
    text += decoder.decode(value, { stream: true });
  }
}

// Only valid behind Neon's edge, which strips all client X-Neon-* headers.
// The invocation ID is a correlation value, never a bearer credential.
export async function scheduledAt(
  request: Request,
  path: string,
  schedules: Schedule[],
  now: number,
): Promise<number | null> {
  const invocation = request.headers.get("X-Neon-Trigger-Invocation-Id");
  if (
    request.method !== "POST" ||
    request.url !== new URL(request.url).origin + path ||
    request.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() !==
      "application/json" ||
    !invocation ||
    !/^[A-Za-z0-9_-]{1,256}$/.test(invocation) ||
    !Number.isFinite(now) ||
    new Set(schedules.map((s) => s.id)).size !== schedules.length ||
    schedules.some(
      (s) => !s.id || !/^trigger-[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(s.id),
    )
  )
    return null;
  const envelope = await readEnvelope(request).catch(() => null);
  if (
    !shape(envelope, [
      "version",
      "invocation_id",
      "trigger",
      "data",
      "previous_attempts",
      "previous_attempts_omitted",
    ]) ||
    envelope.version !== 1 ||
    envelope.invocation_id !== invocation
  )
    return null;
  const { trigger, data } = envelope;
  if (
    !shape(trigger, ["type", "id", "name"]) ||
    trigger.type !== "schedule" ||
    !shape(data, ["scheduled_at"]) ||
    typeof data.scheduled_at !== "string"
  )
    return null;
  const schedule = schedules.find((s) => s.id === trigger.id && s.name === trigger.name);
  const stamp = data.scheduled_at;
  const at = new Date(stamp);
  const time = at.getTime();
  if (
    !schedule ||
    !Number.isFinite(time) ||
    at.toISOString().replace(".000Z", "Z") !== stamp ||
    at.getUTCSeconds() !== 0 ||
    at.getUTCMilliseconds() !== 0 ||
    time > now ||
    now - time > 72 * 3600000 ||
    !schedule.matches(at)
  )
    return null;
  return time;
}
