import { defineConfig } from "@neon/config/v1";

// Deploy separately, with no attached application database. Inert local proposal.
export default defineConfig({
  functions: { exporter: { name: "MegaLogin exporter", source: "./index.ts" } },
  triggers: {
    sweep: {
      type: "schedule",
      function: "exporter",
      functionPath: "/sweep",
      enabled: false,
      cron: "15,45 * * * *",
    },
  },
});
