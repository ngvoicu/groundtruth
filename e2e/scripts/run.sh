#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
E2E_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PDEV_SOURCE="${PDEV_SOURCE:-local}"
IMAGE_NAME="${IMAGE_NAME:-pi-stack-e2e:local}"
PI_VERSION="${PI_VERSION:-1.8.0}"
BUILD_IMAGE="${BUILD_IMAGE:-auto}"
MOUNT_SOURCE="${MOUNT_SOURCE:-1}"
PROVIMUX_BIN="${PROVIMUX_BIN:-$E2E_DIR/.artifacts/provimux-linux-arm64}"
SITE_DIR="${SITE_DIR:-}"
GATEWAY_EXT="${E2E_GATEWAY_EXT:-${PI_PROVIMUX_TGZ:-}}"
KEEPER_EXT="${E2E_KEEPER_EXT:-${PI_CACHE_KEEPER_TGZ:-}}"

if [[ "$PDEV_SOURCE" != "local" && "$PDEV_SOURCE" != "live" ]]; then
	echo "error: PDEV_SOURCE must be 'local' or 'live' (got '$PDEV_SOURCE')" >&2
	exit 2
fi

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

if [[ ! -x "$PROVIMUX_BIN" ]]; then
	"$SCRIPT_DIR/build-provimux.sh" --out "$PROVIMUX_BIN"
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

TEST_ARGS=("$@")
if [[ ${#TEST_ARGS[@]} -eq 0 ]]; then
	TEST_ARGS=("tests/*.test.ts")
fi

set +e
docker "${DOCKER_ARGS[@]}" "$IMAGE_NAME" node --test --test-concurrency=1 "${TEST_ARGS[@]}"
RC=$?
set -e
exit "$RC"
