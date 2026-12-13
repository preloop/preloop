#!/usr/bin/env bash
set -euo pipefail
case "$(uname -m)" in
  x86_64) arch=amd64; digest=32e18c1e78d7ef4f86e483070eef3abb2647c3d4d67e29668077c7ad81da0797 ;;
  aarch64|arm64) arch=arm64; digest=4a2088b3ec7103bf79d6484f55e80ab5d10204811d9ae6f7a33e8544d98dd45d ;;
  *) echo "Unsupported runner architecture"; exit 1 ;;
esac
dir=$(mktemp -d "$RUNNER_TEMP/nats.XXXXXXXX")
cd "$dir"
name="nats-server-v2.15.3-linux-$arch"
curl -fsSL --retry 2 "https://github.com/nats-io/nats-server/releases/download/v2.15.3/$name.tar.gz" -o server.tar.gz
echo "$digest  server.tar.gz" | sha256sum --check
tar -xzf server.tar.gz "$name/nats-server"
echo "NATS_SERVER_BINARY=$dir/$name/nats-server" >> "$GITHUB_ENV"
