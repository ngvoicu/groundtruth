#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
E2E_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PDEV_SOURCE="${PDEV_SOURCE:-local}"
IMAGE_NAME="${IMAGE_NAME:-pi-stack-e2e:local}"
PI_VERSION="${PI_VERSION:-1.8.0}"
BUILD_IMAGE="${BUILD_IMAGE:-auto}"
MOUNT_SOURCE="${MOUNT_SOURCE:-1}"
PROVIMUX_BIN_EXPLICIT=0
if [[ -n "${PROVIMUX_BIN:-}" ]]; then
	PROVIMUX_BIN_EXPLICIT=1
else
	PROVIMUX_BIN="$E2E_DIR/.artifacts/provimux-linux-arm64"
fi
SITE_DIR="${SITE_DIR:-}"
GATEWAY_EXT="${E2E_GATEWAY_EXT:-${PI_PROVIMUX_TGZ:-}}"
KEEPER_EXT="${E2E_KEEPER_EXT:-${PI_CACHE_KEEPER_TGZ:-}}"

if [[ "$PDEV_SOURCE" != "local" && "$PDEV_SOURCE" != "live" ]]; then
	echo "error: PDEV_SOURCE must be 'local' or 'live' (got '$PDEV_SOURCE')" >&2
	exit 2
fi

TEST_ARGS=("$@")
if [[ "$PDEV_SOURCE" == "live" ]]; then
	if [[ ${#TEST_ARGS[@]} -eq 0 ]]; then
		TEST_ARGS=("tests/06-live-site-canary.test.ts")
	elif [[ ${#TEST_ARGS[@]} -ne 1 || "${TEST_ARGS[0]#./}" != "tests/06-live-site-canary.test.ts" ]]; then
		echo "error: PDEV_SOURCE=live only allows sole target 'tests/06-live-site-canary.test.ts' (got: ${TEST_ARGS[*]})" >&2
		exit 2
	else
		TEST_ARGS=("tests/06-live-site-canary.test.ts")
	fi
elif [[ ${#TEST_ARGS[@]} -eq 0 ]]; then
	TEST_ARGS=("tests/*.test.ts")
fi

PDEV_LIVE_IP=""
if [[ "$PDEV_SOURCE" == "live" ]]; then
	if command -v node >/dev/null 2>&1; then
		PDEV_LIVE_IP="$(node -e 'const dns = require("node:dns"); dns.lookup("providers.dev", { family: 4 }, (err, address) => { if (err || !address) { console.error(err ? err.message : "no IPv4 address"); process.exit(1); } process.stdout.write(address); });')" || {
			echo "error: failed to resolve IPv4 address for providers.dev on host" >&2
			exit 1
		}
	elif command -v python3 >/dev/null 2>&1; then
		PDEV_LIVE_IP="$(python3 -c 'import socket, sys; sys.stdout.write(socket.gethostbyname("providers.dev"))')" || {
			echo "error: failed to resolve IPv4 address for providers.dev on host" >&2
			exit 1
		}
	else
		echo "error: node or python3 is required on host to resolve providers.dev for PDEV_SOURCE=live" >&2
		exit 1
	fi
	if [[ ! "$PDEV_LIVE_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || [[ "$PDEV_LIVE_IP" == 127.* ]]; then
		echo "error: invalid non-loopback IPv4 resolution for providers.dev: '$PDEV_LIVE_IP'" >&2
		exit 1
	fi
fi

sha256_short() {
	local file="$1"
	if command -v shasum >/dev/null 2>&1; then
		shasum -a 256 "$file" | awk '{print substr($1, 1, 12)}'
	elif command -v sha256sum >/dev/null 2>&1; then
		sha256sum "$file" | awk '{print substr($1, 1, 12)}'
	else
		printf 'unknown'
	fi
}

json_pkg_version() {
	if command -v node >/dev/null 2>&1; then
		node -e 'const fs=require("node:fs"); try { const v=JSON.parse(fs.readFileSync(0,"utf8")).version; if (v) process.stdout.write(String(v)); } catch {}'
	elif command -v python3 >/dev/null 2>&1; then
		python3 -c 'import json,sys
try:
    v=json.load(sys.stdin).get("version")
    if v: sys.stdout.write(str(v))
except Exception:
    pass'
	fi
}

ext_banner_info() {
	local p="$1"
	if [[ -z "$p" ]]; then
		printf 'none'
		return
	fi
	local name
	name="$(basename "$p")"
	if [[ -f "$p" ]]; then
		local sum ver
		sum="$(sha256_short "$p")"
		ver="$(tar -xOzf "$p" package/package.json 2>/dev/null | json_pkg_version || true)"
		if [[ -n "$ver" ]]; then
			printf '%s@%s(sha256:%s)' "$name" "$ver" "$sum"
		else
			printf '%s(sha256:%s)' "$name" "$sum"
		fi
	elif [[ -d "$p" ]]; then
		local ver
		ver="$(json_pkg_version <"$p/package.json" 2>/dev/null || true)"
		if [[ -n "$ver" ]]; then
			printf '%s@%s(dir)' "$name" "$ver"
		else
			printf '%s(dir)' "$name"
		fi
	else
		printf '%s' "$name"
	fi
}

case "$BUILD_IMAGE" in
	always|1|true)
		docker build --build-arg "PI_VERSION=$PI_VERSION" -t "$IMAGE_NAME" "$E2E_DIR"
		;;
	auto)
		if ! docker image inspect "$IMAGE_NAME" >/dev/null 2>&1; then
			docker build --build-arg "PI_VERSION=$PI_VERSION" -t "$IMAGE_NAME" "$E2E_DIR"
		fi
		;;
	never|0|false)
		;;
	*)
		echo "error: BUILD_IMAGE must be auto, always, or never (got '$BUILD_IMAGE')" >&2
		exit 2
		;;
esac

if [[ "$PROVIMUX_BIN_EXPLICIT" == "0" ]]; then
	"$SCRIPT_DIR/build-provimux.sh" --out "$PROVIMUX_BIN"
elif [[ ! -x "$PROVIMUX_BIN" ]]; then
	echo "error: PROVIMUX_BIN is not executable: $PROVIMUX_BIN" >&2
	exit 1
fi

CERT_DIR="$(mktemp -d)"
cleanup() {
	rm -rf "${CERT_DIR:?}"
}
trap cleanup EXIT INT TERM

"$SCRIPT_DIR/gen-certs.sh" "$CERT_DIR"

VENDOR_HOSTS=(
	api.anthropic.com
	platform.claude.com
	chatgpt.com
	auth.openai.com
	api.openai.com
	generativelanguage.googleapis.com
	openrouter.ai
	ai-gateway.vercel.sh
	pi.dev
)

# Never publish ports (-p) to the host.
DOCKER_ARGS=(
	run
	--rm
	--init
)

if [[ "$PDEV_SOURCE" == "local" ]]; then
	DOCKER_ARGS+=(--network none)
	DOCKER_ARGS+=(--add-host "providers.dev:127.0.0.1")
else
	# Disable external DNS inside the container for both Go (provimux) and Node;
	# only providers.dev (pinned IPv4) and the 9 loopback-mapped vendor hosts resolve via /etc/hosts.
	DOCKER_ARGS+=(--dns 127.0.0.1)
	DOCKER_ARGS+=(--add-host "providers.dev:${PDEV_LIVE_IP}")
fi

for host in "${VENDOR_HOSTS[@]}"; do
	DOCKER_ARGS+=(--add-host "${host}:127.0.0.1")
done

DOCKER_ARGS+=(
	-v "$CERT_DIR:/certs:ro"
	-v "$PROVIMUX_BIN:/opt/bin/provimux:ro"
	-e PI_STACK_E2E_CONTAINER=1
	-e "PDEV_SOURCE=$PDEV_SOURCE"
	-e SSL_CERT_FILE=/certs/ca.pem
	-e NODE_EXTRA_CA_CERTS=/certs/ca.pem
	-e E2E_CERT_DIR=/certs
	-e E2E_PROVIMUX_BIN=/opt/bin/provimux
)

if [[ "$MOUNT_SOURCE" == "1" ]]; then
	DOCKER_ARGS+=(
		-v "$E2E_DIR/src:/app/src:ro"
		-v "$E2E_DIR/tests:/app/tests:ro"
	)
fi

if [[ -n "$SITE_DIR" ]]; then
	if [[ ! -d "$SITE_DIR" ]]; then
		echo "error: SITE_DIR does not exist: $SITE_DIR" >&2
		exit 1
	fi
	SITE_ABS="$(cd "$SITE_DIR" && pwd)"
	DOCKER_ARGS+=(-v "$SITE_ABS:/opt/site:ro" -e E2E_SITE_DIR=/opt/site)
fi

if [[ -n "$GATEWAY_EXT" ]]; then
	if [[ -f "$GATEWAY_EXT" ]]; then
		DOCKER_ARGS+=(-v "$(cd "$(dirname "$GATEWAY_EXT")" && pwd)/$(basename "$GATEWAY_EXT"):/opt/ext/gateway.tgz:ro" -e E2E_GATEWAY_EXT=/opt/ext/gateway.tgz)
	elif [[ -d "$GATEWAY_EXT" ]]; then
		DOCKER_ARGS+=(-v "$(cd "$GATEWAY_EXT" && pwd):/opt/ext/gateway:ro" -e E2E_GATEWAY_EXT=/opt/ext/gateway)
	else
		echo "error: gateway extension artifact not found: $GATEWAY_EXT" >&2
		exit 1
	fi
fi

if [[ -n "$KEEPER_EXT" ]]; then
	if [[ -f "$KEEPER_EXT" ]]; then
		DOCKER_ARGS+=(-v "$(cd "$(dirname "$KEEPER_EXT")" && pwd)/$(basename "$KEEPER_EXT"):/opt/ext/keeper.tgz:ro" -e E2E_KEEPER_EXT=/opt/ext/keeper.tgz)
	elif [[ -d "$KEEPER_EXT" ]]; then
		DOCKER_ARGS+=(-v "$(cd "$KEEPER_EXT" && pwd):/opt/ext/keeper:ro" -e E2E_KEEPER_EXT=/opt/ext/keeper)
	else
		echo "error: keeper extension artifact not found: $KEEPER_EXT" >&2
		exit 1
	fi
fi

PMX_REF_LABEL="${PROVIMUX_REF:-v8.1.17-pmx.1}"
if [[ "$PROVIMUX_BIN_EXPLICIT" == "1" ]]; then
	PMX_REF_LABEL="$(basename "$PROVIMUX_BIN")"
fi
PMX_REF_SHA="unknown"
if [[ -f "${PROVIMUX_BIN}.sha256ref" ]]; then
	PMX_REF_SHA="$(cut -c1-12 "${PROVIMUX_BIN}.sha256ref")"
fi
PMX_BIN_SHA="$(sha256_short "$PROVIMUX_BIN")"
PMX_INFO="${PMX_REF_LABEL}@${PMX_REF_SHA}(sha256:${PMX_BIN_SHA})"
GW_INFO="$(ext_banner_info "$GATEWAY_EXT")"
PK_INFO="$(ext_banner_info "$KEEPER_EXT")"
MODE_INFO="local(network=none)"
if [[ "$PDEV_SOURCE" == "live" ]]; then
	MODE_INFO="live(providers.dev=${PDEV_LIVE_IP},dns=127.0.0.1)"
fi
BANNER_SUFFIX="mode=${MODE_INFO} provimux=${PMX_INFO} gateway=${GW_INFO} keeper=${PK_INFO}"

set +e
docker "${DOCKER_ARGS[@]}" "$IMAGE_NAME" sh -c '
	suffix="$1"
	shift
	node -e "const fs=require(\"node:fs\"),v=(p)=>{try{return JSON.parse(fs.readFileSync(p,\"utf8\")).version}catch{return \"unknown\"}};console.log(\"[pi-stack-e2e] pi=\"+v(\"/app/node_modules/@earendil-works/pi-coding-agent/package.json\")+\" jiti=\"+v(\"/app/node_modules/jiti/package.json\")+\" \"+process.argv[1])" "$suffix"
	exec node --test --test-concurrency=1 "$@"
' _ "$BANNER_SUFFIX" "${TEST_ARGS[@]}"
RC=$?
set -e
exit "$RC"
