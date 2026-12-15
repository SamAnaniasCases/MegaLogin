#!/usr/bin/env bash
set -euo pipefail

node -e 'if (process.versions.node.split(".")[0] !== "24") throw Error("Node 24 required")'
(
  cd infra/neon
  npm ci
  npm run format:check
  npm run lint
  npm run typecheck
  npm test
  npm run test:integration
  npm run build
  npm audit
)
node --check infra/validation/rehearse.mjs
infra/neon/node_modules/.bin/biome format --config-path=infra/neon/biome.json infra/validation/rehearse.mjs
infra/neon/node_modules/.bin/biome lint --error-on-warnings --config-path=infra/neon/biome.json infra/validation/rehearse.mjs
