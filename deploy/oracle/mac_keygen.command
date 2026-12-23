#!/bin/bash
# Makes the SSH key this Mac uses to reach the CutGuard server. The private key never leaves ~/.ssh.
cd "$(dirname "$0")/../.."
mkdir -p ~/.ssh && chmod 700 ~/.ssh
[ -f ~/.ssh/cutguard_oracle ] || ssh-keygen -t ed25519 -N '' -C cutguard-oracle -f ~/.ssh/cutguard_oracle -q
cp ~/.ssh/cutguard_oracle.pub deploy/upload-to-oracle/cutguard_oracle.pub
echo "Public key ready. You can close this window."
