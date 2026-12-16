// Sandbox metadata is inert. It cannot select an endpoint, role or credential.
export function isSandboxMetadata(name: string, value: string | undefined): boolean {
  if (typeof value !== "string") return false;
  switch (name) {
    case "NEON_BRANCH":
      return value === "main";
    case "NEON_BRANCH_ID":
      return /^br-[a-z]{1,24}-[a-z]{1,24}-[0-9]{6}$/.test(value);
    case "NEON_FUNCTION_HOST_SUFFIX":
      return /^\.compute\.c-[0-9]{1,2}\.ap-southeast-1\.aws\.neon\.tech$/.test(value);
    default:
      return false;
  }
}
