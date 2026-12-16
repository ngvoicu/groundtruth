#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
E2E_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
GT_ROOT="$(cd "$E2E_DIR/.." && pwd)"

GO_IMAGE="${GO_IMAGE:-golang:1.26.10}"
PROVIMUX_REF="${PROVIMUX_REF:-}"
OUT_BIN="${OUT_BIN:-$E2E_DIR/.artifacts/provimux-linux-arm64}"
FORCE_REBUILD="${FORCE_REBUILD:-0}"
PROVIMUX_REPO="${PROVIMUX_REPO:-}"

while [[ $# -gt 0 ]]; do
	case "$1" in
		--repo)
			PROVIMUX_REPO="${2:?--repo requires a path}"
			shift 2
			;;
		--ref)
			PROVIMUX_REF="${2:?--ref requires a git ref}"
			shift 2
			;;
		--out)
			OUT_BIN="${2:?--out requires a path}"
			shift 2
			;;
		--force)
			FORCE_REBUILD=1
			shift
			;;
		*)
			echo "usage: build-provimux.sh --ref <git-ref> [--repo <dir>] [--out <path>] [--force]" >&2
			exit 2
			;;
	esac
done

# No default: the suites read /v1/provimux/readings/v3, so the ref must name a Provimux that serves it.
if [[ -z "$PROVIMUX_REF" ]]; then
	echo "error: pass --ref <git-ref> (or PROVIMUX_REF): a Provimux that serves /v1/provimux/readings/v3" >&2
	exit 2
fi

if [[ -z "$PROVIMUX_REPO" ]]; then
	if [[ -d "$GT_ROOT/../provimux/.git" || -f "$GT_ROOT/../provimux/.git" ]]; then
		PROVIMUX_REPO="$(cd "$GT_ROOT/../provimux" && pwd)"
	elif [[ -d "$GT_ROOT/../../provimux/.git" || -f "$GT_ROOT/../../provimux/.git" ]]; then
		PROVIMUX_REPO="$(cd "$GT_ROOT/../../provimux" && pwd)"
	else
		echo "error: set PROVIMUX_REPO or pass --repo <path-to-provimux>" >&2
		exit 1
	fi
fi

if [[ -z "${GO_MOD_CACHE:-}" ]]; then
	if command -v go >/dev/null 2>&1; then
		GO_MOD_CACHE="$(go env GOMODCACHE)"
	else
		GO_MOD_CACHE="${GOPATH:-$HOME/go}/pkg/mod"
	fi
fi

if [[ ! -d "$GO_MOD_CACHE" ]]; then
	echo "error: Go module cache not found at $GO_MOD_CACHE (set GO_MOD_CACHE)" >&2
	exit 1
fi

COMMIT_SHA="$(git -C "$PROVIMUX_REPO" rev-parse --verify "${PROVIMUX_REF}^{commit}")"
OUT_DIR="$(dirname "$OUT_BIN")"
OUT_NAME="$(basename "$OUT_BIN")"
SHA_FILE="${OUT_BIN}.sha256ref"

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
OUT_BIN="$OUT_DIR/$OUT_NAME"

if [[ "$FORCE_REBUILD" != "1" && -x "$OUT_BIN" && -f "$SHA_FILE" ]]; then
	if [[ "$(cat "$SHA_FILE")" == "$COMMIT_SHA" ]]; then
		echo "provimux binary up to date: $OUT_BIN ($PROVIMUX_REF @ ${COMMIT_SHA:0:12})"
		exit 0
	fi
fi

WORK_DIR="$(mktemp -d)"
cleanup() {
	rm -rf "${WORK_DIR:?}"
}
trap cleanup EXIT INT TERM

mkdir -p "$WORK_DIR/src" "$WORK_DIR/out"
git -C "$PROVIMUX_REPO" archive --format=tar "$COMMIT_SHA" | tar -xf - -C "$WORK_DIR/src"

echo "building provimux ($PROVIMUX_REF @ ${COMMIT_SHA:0:12}) offline in $GO_IMAGE (--network none)..."
docker run --rm --network none \
	-v "$WORK_DIR/src:/src:ro" \
	-v "$GO_MOD_CACHE:/go/pkg/mod:ro" \
	-v "$WORK_DIR/out:/out:rw" \
	-w /src \
	-e CGO_ENABLED=0 \
	-e GOOS=linux \
	-e GOARCH=arm64 \
	-e GOPROXY=off \
	-e GOTOOLCHAIN=local \
	-e GOFLAGS=-mod=readonly \
	-e GOMODCACHE=/go/pkg/mod \
	-e GOCACHE=/tmp/go-build \
	-e TMPDIR=/tmp \
	"$GO_IMAGE" \
	go build -trimpath -o /out/provimux ./cmd/server

install -m 0755 "$WORK_DIR/out/provimux" "$OUT_BIN"
printf '%s\n' "$COMMIT_SHA" >"$SHA_FILE"
echo "built: $OUT_BIN ($(du -h "$OUT_BIN" | awk '{print $1}'), ${COMMIT_SHA:0:12})"
