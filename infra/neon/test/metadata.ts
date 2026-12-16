import { randomBytes } from "node:crypto";

export const metadata = {
  NEON_BRANCH: "main",
  NEON_BRANCH_ID: "br-cool-darkness-123456",
  NEON_FUNCTION_HOST_SUFFIX: ".compute.c-2.ap-southeast-1.aws.neon.tech",
};

export const acceptedMetadata = [
  {},
  ...Object.entries(metadata).map(([name, value]) => ({ [name]: value })),
  metadata,
  {
    NEON_BRANCH: "production",
    NEON_BRANCH_ID: "br-dry-glitter-a1rh0x6q",
    NEON_FUNCTION_HOST_SUFFIX: ".compute.cell.ap-southeast-1.aws.neon.tech",
  },
  ...[9, 10, 11, 12].map((length) => ({
    NEON_BRANCH_ID: `br-dry-glitter-${"a".repeat(length)}`,
  })),
  { NEON_FUNCTION_HOST_SUFFIX: ".compute.0.ap-southeast-1.aws.neon.tech" },
  { NEON_FUNCTION_HOST_SUFFIX: `.compute.${"a".repeat(63)}.ap-southeast-1.aws.neon.tech` },
];

export const rejectedMetadata = [
  { NEON_BRANCH: "" },
  { NEON_BRANCH: "preview" },
  { NEON_BRANCH: "Production" },
  { NEON_BRANCH_ID: "" },
  ...["12345", "abc123", "a1rh0x6", "a1rh0x6Q", "a1rh0x6_", "a".repeat(13)].map((suffix) => ({
    NEON_BRANCH_ID: `br-dry-glitter-${suffix}`,
  })),
  { NEON_BRANCH_ID: "br-dry-extra-glitter-a1rh0x6q" },
  { NEON_BRANCH_ID: "br-Dry-glitter-a1rh0x6q" },
  { NEON_BRANCH_ID: "br-cool-darkness-123456/path" },
  { NEON_BRANCH_ID: `br-${"a".repeat(100)}-darkness-123456` },
  { NEON_FUNCTION_HOST_SUFFIX: "" },
  ...["", "-a", "a-", "A", "a_b", "a.b", "a".repeat(64)].map((cell) => ({
    NEON_FUNCTION_HOST_SUFFIX: `.compute.${cell}.ap-southeast-1.aws.neon.tech`,
  })),
  { NEON_FUNCTION_HOST_SUFFIX: ".compute.c-2.us-east-1.aws.neon.tech" },
  { NEON_FUNCTION_HOST_SUFFIX: `${metadata.NEON_FUNCTION_HOST_SUFFIX}.invalid` },
  { UNKNOWN: "synthetic" },
  { NEON_UNKNOWN: "synthetic" },
  { NEON_API_KEY: "" },
  { DATABASE_URL: "" },
  { DATABASE_URL_UNPOOLED: "" },
  { DATABASE_URL: "", DATABASE_URL_UNPOOLED: "" },
  { DATABASE_URL: "synthetic" },
  { DATABASE_URL_UNPOOLED: "synthetic" },
  { DATABASE_URL: "synthetic", DATABASE_URL_UNPOOLED: "synthetic" },
  { MEGA_MODE: "live" },
  { NOTICE_MODE: "live" },
  { MEGA_LIVE_ENABLED: "true" },
  { MEGA_SCHEDULING_ENABLED: "true" },
].map((changes) => ({ ...metadata, ...changes }));

// A throwaway password travels only through the handler's environment.
const password = randomBytes(16).toString("hex");
const direct = (endpoint: string) =>
  `postgresql://synthetic:${password}@${endpoint}.c-2.ap-southeast-1.aws.neon.tech:5432/empty`;
const pin = { FUNCTION_DB_ENDPOINT_ID: "ep-isolated" };
const unpooled = direct(pin.FUNCTION_DB_ENDPOINT_ID);
const pooled = `${direct("ep-isolated-pooler").replace("postgresql:", "postgres:")}?sslmode=require&channel_binding=require`;

export const acceptedConnections = [
  pin,
  { ...pin, DATABASE_URL: pooled },
  { ...pin, DATABASE_URL_UNPOOLED: unpooled },
  { ...pin, DATABASE_URL: pooled, DATABASE_URL_UNPOOLED: unpooled },
  {
    ...pin,
    DATABASE_URL: unpooled.replace(".c-2.", ".aws-").replace(":5432", ""),
  },
];

export const rejectedConnections = [
  { DATABASE_URL: pooled },
  { DATABASE_URL_UNPOOLED: unpooled },
  { ...pin, DATABASE_URL: direct("ep-other") },
  { ...pin, DATABASE_URL_UNPOOLED: pooled },
  { ...pin, DATABASE_URL: pooled, DATABASE_URL_UNPOOLED: "" },
  ...[
    direct("ep-other"),
    unpooled.replace(".c-2.", ".c-3."),
    unpooled.replace("synthetic:", "different:"),
    unpooled.replace(password, randomBytes(16).toString("hex")),
    unpooled.replace("/empty", "/different"),
  ].map((DATABASE_URL_UNPOOLED) => ({ ...pin, DATABASE_URL: pooled, DATABASE_URL_UNPOOLED })),
  ...["", "EP-invalid", "ep-invalid-pooler", "ep-bad--id", "ep-local"].map(
    (FUNCTION_DB_ENDPOINT_ID) => ({ FUNCTION_DB_ENDPOINT_ID }),
  ),
  // Even a matching host pin must never authorize the application endpoint.
  { FUNCTION_DB_ENDPOINT_ID: "ep-local", DATABASE_URL: direct("ep-local-pooler") },
  { FUNCTION_DB_ENDPOINT_ID: "ep-local", DATABASE_URL_UNPOOLED: direct("ep-local") },
  ...[
    "",
    "synthetic",
    direct("ep-isolated-pooler-pooler"),
    direct("ep-isolated-pooler-extra"),
    direct("ep-isolated-"),
    direct("EP-ISOLATED"),
    direct("ep-isolated,ep-isolated"),
    unpooled.replace("postgresql:", "https:"),
    unpooled.replace("ap-southeast-1", "us-east-1"),
    unpooled.replace("neon.tech", "neon.tech.invalid"),
    unpooled.replace("neon.tech", "neon.tech."),
    unpooled.replace(".c-2.", ".."),
    unpooled.replace(".c-2.", ".-invalid."),
    unpooled.replace(".c-2.", ".a.b."),
    unpooled.replace(":5432", ":5433"),
    unpooled.replace("ep-isolated", "ep-isola\nted"),
    unpooled.replace("ep-isolated", "ep-%69solated"),
    unpooled.replace("synthetic:", "synthetic@invalid:"),
    unpooled.replace(password, ""),
    unpooled.replace("synthetic:", ":"),
    unpooled.replace("synthetic:", "synthetic:%GG"),
    unpooled.replace("/empty", ""),
    `${unpooled}/../empty`,
    `${unpooled}#fragment`,
    `${unpooled}?`,
    `${unpooled}?sslmode=require&`,
    `${unpooled}?host=elsewhere`,
    `${unpooled}?%68ost=elsewhere`,
    `${unpooled}?options=endpoint%3Dep-local`,
    `${unpooled}?sslmode=disable`,
    `${pooled}&sslmode=require`,
    `${pooled}&hostaddr=127.0.0.1`,
  ].map((DATABASE_URL) => ({ ...pin, DATABASE_URL })),
];
