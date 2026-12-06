#!/usr/bin/env bash
set -euo pipefail
: "${PR_BASE_SHA:?Supply the PR base commit}"
: "${PR_HEAD_SHA:?Supply the PR head commit}"
scanner=(docker run --rm -v "$PWD:/repo:ro" -w /repo
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/repo
  zricethezav/gitleaks:v8.24.3@sha256:e1b35e12a8c6fa8901f060459cfb6b2fc4c484d3afbe3b029733a3bbfab07055)
"${scanner[@]}" git --redact=100 --log-opts="$PR_BASE_SHA..$PR_HEAD_SHA" .
"${scanner[@]}" dir --redact=100 .
