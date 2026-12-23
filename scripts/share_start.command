#!/bin/bash
# Starts the temporary invite-only sharing link (all checks must pass first). Close this window or press Ctrl+C to stop.
cd "$(dirname "$0")" && exec bash ./share_private_beta.command start
