#!/usr/bin/env bash
# CutGuard on Oracle Cloud Always Free, run from Oracle Cloud Shell.
#   bash cgdeploy.sh check    read-only: free limits and what already exists
#   bash cgdeploy.sh create   network + one VM.Standard.A1.Flex (2 OCPU, 12 GB, 50 GB boot), Always Free only
#   bash cgdeploy.sh install  copies cutguard-code.tar.gz, install.sh, .env to the VM and runs the installer
# Upload cutguard-code.tar.gz, install.sh, cgdeploy.sh and .env (or cutguard.env) to Cloud Shell first (Menu > Upload).
set -euo pipefail
C=${OCI_TENANCY:?run this in Oracle Cloud Shell}
SHAPE=VM.Standard.A1.Flex; OCPUS=2; MEM=12; BOOT=50
FREE_OCPU=2; FREE_MEM=12; FREE_BLOCK=200
KEY=~/.ssh/cutguard
r(){ oci "$@" --raw-output; }
a1_used(){ oci compute instance list -c "$C" --all --query "data[?shape=='$SHAPE' && \"lifecycle-state\"!='TERMINATED'].\"shape-config\".$1" 2>/dev/null | python3 -c 'import sys,json;d=sys.stdin.read().strip();print(sum(json.loads(d)) if d else 0)'; }
find_one(){ r "$@" --all --query "data[?\"lifecycle-state\"!='TERMINATED' && \"lifecycle-state\"!='TERMINATING'] | [0].id" 2>/dev/null || true; }

case "${1:-}" in
check)
  echo "== Always Free compute limits in this tenancy (A1)"
  oci limits value list --service-name compute -c "$C" --all --query "data[?contains(name,'standard-a1')].{name:name,value:value}" --output table || true
  echo "== A1 already in use: $(a1_used ocpus) OCPU, $(a1_used \"memory-in-gbs\") GB"
  echo "== Plan: 1 x $SHAPE, $OCPUS OCPU, $MEM GB, ${BOOT} GB boot volume, ephemeral public IP, 1 VCN. Always Free allowance: $FREE_OCPU OCPU, $FREE_MEM GB, $FREE_BLOCK GB block storage."
  ;;
create)
  u=$(a1_used ocpus); m=$(a1_used '"memory-in-gbs"')
  python3 - "$u" "$m" <<PY || { echo "STOP: this would go over the Always Free A1 allowance."; exit 1; }
import sys; u,m=float(sys.argv[1]),float(sys.argv[2]); sys.exit(0 if u+$OCPUS<=$FREE_OCPU and m+$MEM<=$FREE_MEM else 1)
PY
  [ -f $KEY ] || ssh-keygen -t ed25519 -N '' -f $KEY -q
  AD=$(r iam availability-domain list -c "$C" --query 'data[0].name')
  VCN=$(find_one network vcn list -c "$C" --display-name cutguard-vcn)
  [ -n "$VCN" ] && [ "$VCN" != null ] || VCN=$(r network vcn create -c "$C" --cidr-block 10.0.0.0/16 --display-name cutguard-vcn --dns-label cutguard --wait-for-state AVAILABLE --query data.id)
  IGW=$(find_one network internet-gateway list -c "$C" --vcn-id "$VCN")
  [ -n "$IGW" ] && [ "$IGW" != null ] || IGW=$(r network internet-gateway create -c "$C" --vcn-id "$VCN" --is-enabled true --display-name cutguard-igw --wait-for-state AVAILABLE --query data.id)
  RT=$(r network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"')
  oci network route-table update --rt-id "$RT" --force --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]" >/dev/null
  SL=$(find_one network security-list list -c "$C" --vcn-id "$VCN" --display-name cutguard-web)
  if [ -z "$SL" ] || [ "$SL" = null ]; then
    rule(){ echo "{\"source\":\"0.0.0.0/0\",\"protocol\":\"6\",\"isStateless\":false,\"tcpOptions\":{\"destinationPortRange\":{\"min\":$1,\"max\":$1}}}"; }
    SL=$(r network security-list create -c "$C" --vcn-id "$VCN" --display-name cutguard-web \
      --egress-security-rules '[{"destination":"0.0.0.0/0","protocol":"all","isStateless":false}]' \
      --ingress-security-rules "[$(rule 22),$(rule 80),$(rule 443)]" --wait-for-state AVAILABLE --query data.id)
  fi
  SUB=$(find_one network subnet list -c "$C" --vcn-id "$VCN" --display-name cutguard-subnet)
  [ -n "$SUB" ] && [ "$SUB" != null ] || SUB=$(r network subnet create -c "$C" --vcn-id "$VCN" --cidr-block 10.0.0.0/24 --display-name cutguard-subnet --dns-label web --route-table-id "$RT" --security-list-ids "[\"$SL\"]" --wait-for-state AVAILABLE --query data.id)
  IMG=$(r compute image list -c "$C" --operating-system "Canonical Ubuntu" --operating-system-version "22.04" --shape $SHAPE --sort-by TIMECREATED --sort-order DESC --all --query "data[?!contains(\"display-name\",'Minimal')] | [0].id")
  echo "== image: $(r compute image get --image-id "$IMG" --query 'data."display-name"')"
  ID=$(find_one compute instance list -c "$C" --display-name cutguard)
  if [ -z "$ID" ] || [ "$ID" = null ]; then
    echo "== creating the VM (a few minutes)"
    ID=$(r compute instance launch -c "$C" --availability-domain "$AD" --display-name cutguard \
      --shape $SHAPE --shape-config "{\"ocpus\":$OCPUS,\"memoryInGBs\":$MEM}" \
      --image-id "$IMG" --boot-volume-size-in-gbs $BOOT --subnet-id "$SUB" --assign-public-ip true \
      --ssh-authorized-keys-file $KEY.pub --wait-for-state RUNNING --query data.id)
  fi
  IP=$(r compute instance list-vnics --instance-id "$ID" --query 'data[0]."public-ip"')
  echo "$IP" > ~/cutguard_ip
  echo "== VM running: $SHAPE $(r compute instance get --instance-id "$ID" --query 'data."shape-config".ocpus') OCPU, public IP $IP"
  ;;
install)
  IP=$(cat ~/cutguard_ip)
  [ -s ~/cutguard.env ] && mv ~/cutguard.env ~/.env   # the Mac shows it under this visible name
  for f in cutguard-code.tar.gz install.sh .env; do [ -s ~/$f ] || { echo "Upload $f to Cloud Shell first."; exit 1; }; done
  trap 'rm -f ~/.env ~/cutguard.env; [ ! -e ~/.env ] && echo "== .env deleted from Cloud Shell"' EXIT   # deleted even if a step fails
  echo "== waiting for SSH on $IP"
  for i in $(seq 60); do ssh -i $KEY -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 -o BatchMode=yes ubuntu@$IP true 2>/dev/null && break; sleep 5; done
  scp -q -i $KEY ~/cutguard-code.tar.gz ~/install.sh ~/.env ubuntu@$IP:~
  rm -f ~/.env
  ssh -t -i $KEY ubuntu@$IP 'sudo bash install.sh cutguard-code.tar.gz .env; rm -f .env; [ ! -e .env ] && echo "== .env deleted from the server home folder"'
  ;;
*) sed -n 2,6p "$0";;
esac
