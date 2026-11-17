#!/bin/sh
set -eu

PORT="${AWS_EMULATOR_PORT:-9297}"
IMAGE="${AWS_EMULATOR_IMAGE:-aws-emulator}"
CONTAINER="${AWS_EMULATOR_CONTAINER:-aws-emulator}"
STATE_DIR="${AWS_EMULATOR_STATE_DIR:-$HOME/.aws/emulator}"
PORT_DIR="$STATE_DIR/$PORT"
ENDPOINT="https://127.0.0.1:$PORT"
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

require_docker() {
    command -v docker >/dev/null 2>&1 || {
        echo "Docker is required." >&2
        exit 1
    }
}

build() {
    require_docker
    arch=$(uname -m)
    case "$arch" in
        arm64|aarch64) emulator_arch=aarch64 ;;
        x86_64|amd64) emulator_arch=x86_64 ;;
        *)
            echo "Unsupported host architecture: $arch" >&2
            exit 1
            ;;
    esac
    docker build \
        --build-arg "EMULATOR_ARCH=$emulator_arch" \
        -f "$SCRIPT_DIR/aws-emulator.Dockerfile" \
        -t "$IMAGE" \
        "$SCRIPT_DIR"
}

start() {
    require_docker
    mkdir -p "$STATE_DIR"
    if docker ps --format '{{.Names}}' | grep -Fxq "$CONTAINER"; then
        echo "AWS Emulator is already running at $ENDPOINT"
        return
    fi
    if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
        build
    fi
    docker rm "$CONTAINER" >/dev/null 2>&1 || true
    docker run -d --rm \
        --name "$CONTAINER" \
        --memory=2g \
        --memory-swap=2g \
        -p "127.0.0.1:$PORT:$PORT" \
        -e HOME=/home/emulator \
        -v "$STATE_DIR:/home/emulator/.aws/emulator" \
        "$IMAGE" \
        -p "$PORT" >/dev/null
    echo "AWS Emulator started at $ENDPOINT"
}

stop() {
    require_docker
    docker stop "$CONTAINER" >/dev/null 2>&1 || true
    echo "AWS Emulator stopped."
}

status() {
    require_docker
    if docker ps --format '{{.Names}}' | grep -Fxq "$CONTAINER"; then
        echo "AWS Emulator is running at $ENDPOINT"
    else
        echo "AWS Emulator is stopped."
        return 1
    fi
}

env_vars() {
    cat <<EOF
export AWS_ENDPOINT_URL=$ENDPOINT
export AWS_SHARED_CREDENTIALS_FILE=\$HOME/.aws/emulator/$PORT/emulator_credentials
export AWS_CONFIG_FILE=\$HOME/.aws/emulator/$PORT/config
export AWS_CA_BUNDLE=\$HOME/.aws/emulator/$PORT/ca.pem
export AWS_EC2_METADATA_DISABLED=true
export AWS_DISABLE_HOST_PREFIX_INJECTION=true
export AWS_REGION=us-east-1
export AWS_DEFAULT_REGION=us-east-1
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE
EOF
}

check() {
    require_docker
    status >/dev/null
    curl --fail --silent --show-error \
        --cacert "$PORT_DIR/ca.pem" \
        "$ENDPOINT/__admin/health"
    printf '\n'
    eval "$(env_vars)"
    aws sts get-caller-identity
}

usage() {
    echo "Usage: $0 {build|start|stop|status|env|check}" >&2
    exit 2
}

case "${1:-}" in
    build) build ;;
    start) start ;;
    stop) stop ;;
    status) status ;;
    env) env_vars ;;
    check) check ;;
    *) usage ;;
esac
