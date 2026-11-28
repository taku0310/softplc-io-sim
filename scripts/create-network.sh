#!/usr/bin/env bash
# Create the macvlan network shared by the Soft PLC container and the virtual Remote IO.
# Run once on the Linux PC (idempotent). Settings come from .env (or the environment):
#   VRIO_NETWORK   network name                 (default vrio_net)
#   VRIO_PARENT_IF NIC on the PLC/IO network     (required)
#   VRIO_SUBNET    subnet                        (default 192.168.250.0/24)
#   VRIO_GATEWAY   IPAM gateway, any unused addr (default 192.168.250.254)
# The explicit gateway keeps docker from reserving the subnet's first address
# (192.168.250.1 = the virtual Remote IO) for itself.
set -euo pipefail

env_file="${1:-.env}"
if [[ -f "$env_file" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$env_file"
  set +a
fi

name="${VRIO_NETWORK:-vrio_net}"
parent="${VRIO_PARENT_IF:?set VRIO_PARENT_IF in .env (NIC on the PLC/IO network)}"
subnet="${VRIO_SUBNET:-192.168.250.0/24}"
gateway="${VRIO_GATEWAY:-192.168.250.254}"

if docker network inspect "$name" >/dev/null 2>&1; then
  echo "network $name already exists:"
  docker network inspect "$name" \
    --format '  driver={{.Driver}} parent={{index .Options "parent"}} {{range .IPAM.Config}}subnet={{.Subnet}} gateway={{.Gateway}}{{end}}'
  exit 0
fi

docker network create -d macvlan \
  --subnet "$subnet" --gateway "$gateway" \
  -o parent="$parent" "$name"
echo "created macvlan network $name (parent=$parent subnet=$subnet gateway=$gateway)"
