#!/usr/bin/env bash
set -euo pipefail

workdir=$(mktemp -d)
trap 'rm -rf -- "$workdir"' EXIT
cd "$workdir"
seed=/opt/preloop-tool-seed/cache

fetch() {
    curl --fail --silent --show-error --location --retry 4 "$1" -o "$2"
    printf '%s  %s\n' "$3" "$2" | sha256sum --check
}

node_dir="$seed/node/$NODE_VERSION/x64"
mkdir -p "$node_dir"
fetch "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz" node.tar.xz \
    cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8
tar -xf node.tar.xz --strip-components=1 -C "$node_dir"
touch "$node_dir.complete"
ln -s "$node_dir/bin/"{node,npm,npx,corepack} /usr/local/bin/

go_dir="$seed/go/$GO_VERSION/x64"
mkdir -p "$go_dir"
fetch "https://go.dev/dl/go$GO_VERSION.linux-amd64.tar.gz" go.tar.gz \
    625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f
tar -xf go.tar.gz --strip-components=1 -C "$go_dir"
touch "$go_dir.complete"
ln -s "$go_dir/bin/"{go,gofmt} /usr/local/bin/

uv_dir="$seed/uv/$UV_VERSION/x86_64"
mkdir -p "$uv_dir"
fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz" uv.tar.gz \
    f68d291c75783122dad58ab77def0e13f3233f358731db5d6d7e8715603b928f
tar --no-same-owner -xf uv.tar.gz --strip-components=1 -C "$uv_dir"
touch "$uv_dir.complete"
ln -s "$uv_dir/"{uv,uvx} /usr/local/bin/

fetch "https://github.com/cli/cli/releases/download/v$GH_VERSION/gh_${GH_VERSION}_linux_amd64.tar.gz" gh.tar.gz \
    1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d
tar -xf gh.tar.gz --strip-components=2 -C /usr/local/bin "gh_${GH_VERSION}_linux_amd64/bin/gh"

helm_dir="$seed/helm/$HELM_VERSION/x64"
mkdir -p "$helm_dir"
fetch "https://get.helm.sh/helm-v$HELM_VERSION-linux-amd64.tar.gz" helm.tar.gz \
    a7f81ce08007091b86d8bd696eb4d86b8d0f2e1b9f6c714be62f82f96a594496
tar -xf helm.tar.gz --strip-components=1 -C "$helm_dir" linux-amd64/helm
touch "$helm_dir.complete"
ln -s "$helm_dir/helm" /usr/local/bin/helm

python_dir="$seed/Python/3.11.18/x64"
touch "$python_dir.complete"
