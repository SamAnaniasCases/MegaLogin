import { defineConfig } from "@neon/config/v1";

// Inert example only. Older Neon CLI releases can ignore enabled:false.
export default defineConfig({
  functions: { scheduler: { name: "MegaLogin scheduler", source: "./index.ts" } },
  triggers: {
    monthly: {
      type: "schedule",
      function: "scheduler",
      functionPath: "/schedule",
      enabled: false,
      cron: "0 17 22 * *",
    },
    reconcile: {
      type: "schedule",
      function: "scheduler",
      functionPath: "/schedule",
      enabled: false,
      cron: "20 17 22 * *",
    },
    missed: {
      type: "schedule",
      function: "scheduler",
      functionPath: "/schedule",
      enabled: false,
      cron: "5 16 23 * *",
    },
  },
});
