#!/bin/bash
# Runs locally what the CI workflow runs, so a push only confirms what already
# passed here: the changelog check, shellcheck, ruff, the coverage of the
# Python tests (outside the image), the image build with the tests inside it
# (app, guard service, web page and tools), the image started through its
# init under the AppArmor profile, the page of that image in a browser (Page)
# and the test against a real Mosquitto broker. Keep the steps in step with .github/workflows/ci.yaml.
#
# Usage: scripts/check.sh [--no-docker]
#
# The image is built for the architecture of this machine; CI builds and tests
# both (amd64, aarch64). shellcheck and ruff come from PATH when they are
# there, else shellcheck runs in its container and ruff through uvx. The app
# configuration linter (frenck/action-addon-linter) runs in CI only. Page needs
# uv (Playwright comes through it) and Google Chrome or Playwright's Chromium.
# Coverage runs with uv on Linux, elsewhere in a Python container. The
# AppArmor profile needs Linux with AppArmor and sudo; elsewhere the same test
# runs unconfined and checks only the start around it.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

# ruff in the version of requirements_test.txt, which Dependabot keeps current
RUFF_VERSION=$(sed -n 's/^ruff==//p' requirements_test.txt)
readonly RUFF_VERSION
readonly PLAYWRIGHT_VERSION=1.66.1
readonly SHELLCHECK_IMAGE=koalaman/shellcheck:v0.12.0
# Coverage of the Python tests outside the image; keep in step with the CI workflow
readonly COVERAGE_MIN=98
# Where this machine is no Linux (the tools need O_DIRECT and /proc), the
# Coverage step runs in this container
readonly PYTHON_IMAGE=python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76
readonly BROKER_IMAGE=eclipse-mosquitto:2.1.4-alpine@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4
readonly SHELL_SCRIPTS=(
    crash_guard/rootfs/etc/s6-overlay/s6-rc.d/guard/run
    crash_guard/rootfs/etc/s6-overlay/s6-rc.d/web/run
    crash_guard/rootfs/usr/local/bin/cg-hash.sh
    crash_guard/rootfs/usr/local/lib/crash-guard/lock.sh
    crash_guard/rootfs/usr/local/lib/crash-guard/entities.sh
    crash_guard/rootfs/usr/local/lib/crash-guard/rotate.sh
    crash_guard/rootfs/usr/local/lib/crash-guard/ref.sh
    crash_guard/rootfs/usr/local/lib/mqtt-device.sh
    tests/test_broker.sh tests/test_guard.sh tests/stubs/journalctl tests/stubs/mosquitto_pub
    tests/stubs/mosquitto_sub tests/test_app.sh tests/apparmor.sh scripts/check.sh
    crash_guard/rootfs/usr/local/lib/crash-guard/schedule.sh
)

no_docker=false
for arg in "$@"; do
    case "$arg" in
        --no-docker) no_docker=true ;;
        *) echo "unknown option $arg" >&2; exit 2 ;;
    esac
done

failed=()
skipped=()

run() { # run <name> <command...>
    local name=$1
    shift
    echo "==> $name"
    if "$@"; then
        echo "    ok: $name"
    else
        echo "    FAILED: $name"
        failed+=("$name")
    fi
    echo
}

docker_ok=false
if ! $no_docker && docker info > /dev/null 2>&1; then
    docker_ok=true
fi

version=$(sed -n 's/^version: *"\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' crash_guard/config.yaml)

run "Changelog has the version $version" bash -c \
    '.github/scripts/changelog-section.sh crash_guard/CHANGELOG.md "$1" > /dev/null' _ "$version"
run "Links of the README and the documents" python3 .github/scripts/check-links.py

if command -v shellcheck > /dev/null; then
    run "Shell scripts" shellcheck --shell=bash --severity=warning --external-sources "${SHELL_SCRIPTS[@]}"
elif $docker_ok; then
    run "Shell scripts" docker run --rm -v "$PWD:/mnt:ro" -w /mnt "$SHELLCHECK_IMAGE" \
        --shell=bash --severity=warning --external-sources "${SHELL_SCRIPTS[@]}"
else
    skipped+=("Shell scripts (neither shellcheck nor Docker)")
fi

if command -v uvx > /dev/null; then
    run "Python" uvx "ruff@$RUFF_VERSION" check .
    run "Python format" uvx "ruff@$RUFF_VERSION" format --check .
elif command -v ruff > /dev/null; then
    run "Python (ruff $(ruff --version | cut -d' ' -f2), CI uses $RUFF_VERSION)" \
        ruff check .
    run "Python format" ruff format --check .
else
    skipped+=("Python (neither uvx nor ruff)")
fi

readonly COVERAGE_RUN="coverage run -m unittest discover -s tests -p 'test_*.py' && coverage report -m --fail-under=${COVERAGE_MIN}"
if [[ "$(uname -s)" == Linux ]] && command -v uv > /dev/null; then
    run "Coverage" uv run -q --no-project -p 3.14 --with-requirements requirements_test.txt bash -c "${COVERAGE_RUN}"
elif $docker_ok; then
    # A copy of the checkout, so the container writes nothing here
    run "Coverage" docker run --rm -v "$PWD:/src:ro" "$PYTHON_IMAGE" bash -c \
        "cp -r /src /tmp/w && cd /tmp/w && pip install -q --root-user-action=ignore --disable-pip-version-check -r requirements_test.txt && ${COVERAGE_RUN}"
else
    skipped+=("Coverage (neither Linux with uv nor Docker)")
fi

if ! $docker_ok; then
    skipped+=("Build and test, broker (--no-docker or Docker is not running)")
else
    tests=(-v "$PWD/tests:/tests:ro")
    run "Build" docker build -q --build-arg "BUILD_VERSION=$version" -t crash-guard:test crash_guard
    run "Test the app" docker run --rm --network none "${tests[@]}" --entrypoint bash crash-guard:test /tests/test_app.sh
    run "Test the guard service" docker run --rm --network none --add-host supervisor:127.0.0.1 \
        "${tests[@]}" --entrypoint bash crash-guard:test /tests/test_guard.sh
    run "Test the web page" docker run --rm --network none "${tests[@]}" --entrypoint python3 crash-guard:test \
        -m unittest discover -s /tests -p 'test_*.py'
    if [[ "$(cat /sys/module/apparmor/parameters/enabled 2> /dev/null)" == Y ]] && sudo -n true 2> /dev/null; then
        run "AppArmor profile" bash -c 'sudo apparmor_parser -r -W crash_guard/apparmor.txt && tests/apparmor.sh crash-guard:test'
    else
        run "Start under init (no AppArmor here)" env APPARMOR=0 tests/apparmor.sh crash-guard:test
        skipped+=("AppArmor profile (no AppArmor or no sudo; the start ran unconfined)")
    fi
    if command -v uv > /dev/null; then
        run "Page" uv run --no-project --with "playwright==$PLAYWRIGHT_VERSION" \
            python scripts/screenshots.py --check --image crash-guard:test
    else
        skipped+=("Page (no uv)")
    fi

    net="crash-guard-check-$$"
    docker network create "$net" > /dev/null
    docker run -d --rm --name "$net-broker" --network "$net" --network-alias broker \
        -v "$PWD/tests/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro" \
        -v "$PWD/tests/mosquitto.passwords:/mosquitto/config/passwords:ro" "$BROKER_IMAGE" > /dev/null
    run "Against a real MQTT broker" docker run --rm --network "$net" "${tests[@]}" --entrypoint bash \
        crash-guard:test /tests/test_broker.sh
    docker rm -f "$net-broker" > /dev/null 2>&1
    docker network rm "$net" > /dev/null
fi
skipped+=("App configuration linter (CI only)")

echo "===================="
if ((${#skipped[@]})); then
    printf 'skipped: %s\n' "${skipped[@]}"
fi
if ((${#failed[@]})); then
    echo "FAILED: ${failed[*]}"
    exit 1
fi
echo "All checks passed."
