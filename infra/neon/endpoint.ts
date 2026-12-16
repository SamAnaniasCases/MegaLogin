// Check the original text before any URL parser can normalize away whitespace,
// escaped host characters or path traversal. Only accept the reviewed URL forms.
const connection =
  /^postgres(?:ql)?:\/\/([a-zA-Z0-9_-]{1,63}:[a-zA-Z0-9._~-]+)@([a-z0-9.-]+)(?::5432)?\/([a-zA-Z0-9_-]{1,63})(?:\?(.+))?$/;
const hostname =
  /^([a-z0-9-]{1,63})(\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)?(?:aws-)?ap-southeast-1\.aws\.neon\.tech)$/;

function validId(id: string): boolean {
  return id.length <= 63 && /^ep-[a-z0-9]+(?:-[a-z0-9]+)*$/.test(id) && !id.includes("pooler");
}

function endpoint(host: string, allowPooler: boolean) {
  const parts = hostname.exec(host);
  if (!parts) return null;
  const id = allowPooler ? parts[1].replace(/-pooler$/, "") : parts[1];
  return validId(id) ? { id, suffix: parts[2] } : null;
}

export function directEndpoint(host: string | undefined): string | null {
  if (!host || host.includes("pooler")) return null;
  return endpoint(host, false)?.id ?? null;
}

function parseConnection(url: string | undefined, allowPooler: boolean) {
  if (!url) return null;
  const parts = connection.exec(url);
  if (!parts) return null;
  const [, credentials, host, database, query] = parts;
  if (query) {
    const params = query.split("&");
    if (
      new Set(params).size !== params.length ||
      params.some((p) => p !== "sslmode=require" && p !== "channel_binding=require")
    )
      return null;
  }
  const target = endpoint(host, allowPooler);
  return target && { ...target, credentials, database };
}

// This guard only checks configuration consistency. Project ownership and
// effective authority must still be verified independently at deployment.
export function isolatedHost(env: NodeJS.ProcessEnv, isApplication: (id: string) => boolean) {
  const pin = env.FUNCTION_DB_ENDPOINT_ID;
  const hasUrl = Object.hasOwn(env, "DATABASE_URL");
  const hasDirect = Object.hasOwn(env, "DATABASE_URL_UNPOOLED");
  if (!Object.hasOwn(env, "FUNCTION_DB_ENDPOINT_ID")) return !hasUrl && !hasDirect;
  if (!pin || !validId(pin) || isApplication(pin)) return false;

  const url = hasUrl ? parseConnection(env.DATABASE_URL, true) : null;
  const direct = hasDirect ? parseConnection(env.DATABASE_URL_UNPOOLED, false) : null;
  if ((hasUrl && url?.id !== pin) || (hasDirect && direct?.id !== pin)) return false;
  return (
    !url ||
    !direct ||
    (url.suffix === direct.suffix &&
      url.database === direct.database &&
      url.credentials === direct.credentials)
  );
}
