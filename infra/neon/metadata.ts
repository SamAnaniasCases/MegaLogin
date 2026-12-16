// Sandbox metadata is inert. It cannot select an endpoint, role or credential.
export function isSandboxMetadata(name: string, value: string | undefined): boolean {
  if (typeof value !== "string") return false;
  switch (name) {
    case "NEON_BRANCH":
      return value === "main" || value === "production";
    case "NEON_BRANCH_ID":
      return /^br-[a-z]{1,24}-[a-z]{1,24}-(?:[0-9]{6}|[a-z0-9]{8,12})$/.test(value);
    case "NEON_FUNCTION_HOST_SUFFIX":
      return /^\.compute\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ap-southeast-1\.aws\.neon\.tech$/.test(
        value,
      );
    default:
      return false;
  }
}
