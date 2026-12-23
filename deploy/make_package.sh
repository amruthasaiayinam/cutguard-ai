#!/bin/bash
# Package the committed code (no .env, footage, caches or local databases: those are gitignored).
cd "$(dirname "$0")/.." || exit 1
git archive --format=tar.gz -o deploy/cutguard-code.tar.gz HEAD
echo "Made deploy/cutguard-code.tar.gz from $(git log --oneline -1)"
