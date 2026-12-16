export const metadata = {
  NEON_BRANCH: "main",
  NEON_BRANCH_ID: "br-cool-darkness-123456",
  NEON_FUNCTION_HOST_SUFFIX: ".compute.c-2.ap-southeast-1.aws.neon.tech",
};

export const acceptedMetadata = [
  {},
  ...Object.entries(metadata).map(([name, value]) => ({ [name]: value })),
  metadata,
];

export const rejectedMetadata = [
  { NEON_BRANCH: "" },
  { NEON_BRANCH: "preview" },
  { NEON_BRANCH_ID: "" },
  { NEON_BRANCH_ID: "br-cool-darkness-123456/path" },
  { NEON_BRANCH_ID: `br-${"a".repeat(100)}-darkness-123456` },
  { NEON_FUNCTION_HOST_SUFFIX: "" },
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
