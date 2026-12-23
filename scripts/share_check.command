#!/bin/bash
# Read-only readiness check for the temporary sharing fallback. Shares nothing.
cd "$(dirname "$0")" && bash ./share_private_beta.command check; echo; echo "Check finished. You can close this window."
