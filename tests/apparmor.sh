#!/bin/bash
# Runs the image under the app's AppArmor profile, as far as that goes
# without a Home Assistant host, and checks:
# - the image starts through its own init (s6-overlay), and the guard
#   service and the web page run under the profile in enforce mode, the page
#   as user cgweb
# - the guard gets through its start (Supervisor, Docker API, own image,
#   reference) and through rounds of its main loop, and takes a check
#   requested on the page
# - the page answers: 403 to anyone but the ingress proxy, and to the
#   ingress address 172.30.32.2 a page with the guard's events, read from its
#   data; it takes a check request
# - the kernel logged no DENIED line for the profile
# - the test has teeth: a copy of the profile without the Docker socket rule,
#   loaded under a name of its own and removed again, is refused by the
#   kernel and keeps the guard from its main loop
#
# The Docker and Supervisor APIs are tests/fake_host.py in a container of its
# own (172.30.32.2, "supervisor"); its Docker socket is a file in a temporary
# folder, never the runner's. Untested here, because only a Home Assistant
# host has them: the privileged helper containers (cache drop, page
# addresses, RAM lock; each runs under Docker's own profile, not this one),
# the host journal (/var/log/journal), the Home Assistant configuration
# (/homeassistant), the MQTT broker, and the handling of a real crash.
#
# Needs Docker, a kernel with AppArmor, sudo, and the profile loaded first:
#   sudo apparmor_parser -r -W crash_guard/apparmor.txt
# Usage: tests/apparmor.sh <image>
# With APPARMOR=0 it runs unconfined and checks only the setup around it, for
# a machine without AppArmor.
set -euo pipefail
image=$1
APPARMOR=${APPARMOR:-1}
here=$(cd "$(dirname "$0")" && pwd)
net=cg-apparmor-$$
work=$(mktemp -d)
mutant_file=${work}/apparmor-mutant.txt
FAILED=0
CONTAINERS=()
VOLUMES=()

fail() { echo "FAILED: $*"; FAILED=1; }
ok() { echo "ok: $*"; }
# Expected DENIED lines, each with its reason (the "name" of the line).
# None so far.
ALLOWED_DENIALS=()

denials() {
    # DENIED lines of a profile in the kernel log, minus the expected ones
    local lines
    lines=$(sudo dmesg | grep 'apparmor="DENIED"' | grep -F "profile=\"$1\"" || true)
    for allowed in ${ALLOWED_DENIALS[@]+"${ALLOWED_DENIALS[@]}"}; do
        lines=$(grep -vF "name=\"${allowed}\"" <<< "${lines}" || true)
    done
    sed '/^$/d' <<< "${lines}"
}

# Removes the containers of a run, with their logs
stop() {
    for c in ${CONTAINERS[@]+"${CONTAINERS[@]}"}; do
        echo "--- log of ${c}"
        docker logs "${c}" 2>&1 | tail -n 30
        docker rm -f "${c}" > /dev/null 2>&1 || true
    done
    CONTAINERS=()
}

cleanup() {
    stop
    docker network rm "${net}" > /dev/null 2>&1 || true
    for v in ${VOLUMES[@]+"${VOLUMES[@]}"}; do
        docker volume rm "${v}" > /dev/null 2>&1 || true
    done
    if [[ -e "${mutant_file}" ]]; then
        sudo apparmor_parser -R "${mutant_file}" 2> /dev/null || true
    fi
    # The fake host ran as root: its files go with a container
    docker run --rm -v "${work}:/work" --entrypoint sh "${image}" -c 'rm -rf /work/*' > /dev/null 2>&1 || true
    rm -rf "${work}"
}
trap cleanup EXIT

wait_for() { local i; for ((i = 0; i < $2; i++)); do eval "$1" && return 0; sleep 1; done; return 1; }

# Starts the fake host and the app under the given profile; sets FAKE, APP
# and the folder of this run
start() {
    local profile=$1 run=${work}/$1
    mkdir -p "${run}/fake" "${run}/data"
    DIR=${run}
    echo selfcid > "${run}/cid"
    # Every option as the Supervisor would hand it over; check times far
    # from now are not due within the test
    jq -n '{drop_times: ["04:30", "16:30"], drop_on_schedule: false, verify_on_drop: true,
            check_interval: 5, max_restarts_per_hour: 3, bad_pages: [], ram_lock: false,
            entity_prefix: "crash_guard", name_prefix: "Crash Guard", crash_window_hours: 24,
            cases_to_keep: 20, discovery_prefix: "homeassistant", log_level: "info"}' \
        > "${run}/fake/options.json"
    FAKE=cg-fake-${profile}-$$
    APP=cg-app-${profile}-$$
    # The fake Docker socket lives in a volume: a socket in a folder of the
    # machine does not reach a container everywhere (Docker Desktop)
    SOCK=cg-sock-${profile}-$$
    VOLUMES+=("${SOCK}")
    CONTAINERS+=("${FAKE}")
    docker run -d --name "${FAKE}" --network "${net}" --ip 172.30.32.2 --network-alias supervisor \
        -v "${here}:/tests:ro" -v "${run}/fake:/fake" -v "${SOCK}:/run" \
        --entrypoint python3 "${image}" /tests/fake_host.py /fake > /dev/null
    wait_for "[[ -e '${run}/fake/ready' ]]" 20 || { fail "the fake host does not start"; return 1; }
    local -a confine=()
    (( APPARMOR )) && confine=(--security-opt "apparmor=${profile}")
    CONTAINERS+=("${APP}")
    docker run -d --name "${APP}" --network "${net}" ${confine[@]+"${confine[@]}"} \
        -e SUPERVISOR_TOKEN=test-token \
        -v "${run}/data:/data" -v "${run}/cid:/run/cid:ro" \
        --mount "type=volume,src=${SOCK},dst=/run/docker.sock,volume-subpath=docker.sock" \
        "${image}" > /dev/null
}

rounds() { cat "${DIR}/fake/requests.jsonl" 2> /dev/null | grep -c '"path": "/events"' || true; }

# GET or POST to the page from the ingress address, inside the fake host's
# container; prints the status and the body
ingress() {
    docker exec -i "${FAKE}" python3 - "$(docker inspect -f "{{(index .NetworkSettings.Networks \"${net}\").IPAddress}}" "${APP}")" "$@" << 'PY'
import sys, urllib.error, urllib.request
ip, path, method = sys.argv[1], sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else "GET")
req = urllib.request.Request(f"http://{ip}:8099{path}", method=method, headers={"X-Crash-Guard": "check"})
try:
    with urllib.request.urlopen(req, timeout=5) as r:
        print(r.status); print(r.read().decode())
except urllib.error.HTTPError as e:
    print(e.code); print(e.read().decode(errors="replace"))
PY
}

# The page answers only the ingress address, so the network is that of the
# Supervisor; another test run that holds it is waited for
wait_for 'docker network create --subnet 172.30.32.0/23 "${net}" > /dev/null 2>&1' 300 \
    || { echo "FAILED: the network 172.30.32.0/23 stays taken"; exit 1; }

echo "--- the app under its profile"
start crash_guard

wait_for '(( $(rounds) >= 2 ))' 60 || fail "the guard does not reach its main loop (rounds: $(rounds))"
(( $(rounds) >= 2 )) && ok "the guard runs its main loop ($(rounds) rounds)"

docker exec -i -e APPARMOR="${APPARMOR}" "${APP}" bash -s << 'INSIDE' || FAILED=1
set -uo pipefail
bad=0
profile() { tr -d '\0' < "/proc/$1/attr/current"; }
for pid in /proc/[0-9]*; do
    p=${pid#/proc/}
    if grep -qa crash_guard_web.py "${pid}/cmdline" 2> /dev/null; then
        web=${p}
    elif [[ "$(readlink "${pid}/cwd" 2> /dev/null)" == */guard ]] && grep -qa bashio "${pid}/cmdline" 2> /dev/null; then
        guard=${p}
    fi
done
for name in guard web; do
    pid=${!name:-}
    if [[ -z "${pid}" ]]; then
        echo "FAILED: the ${name} service does not run"; bad=1; continue
    fi
    (( APPARMOR )) || { echo "ok: the ${name} service runs (no AppArmor)"; continue; }
    want="crash_guard (enforce)"
    got=$(profile "${pid}")
    if [[ "${got}" == "${want}" ]]; then echo "ok: the ${name} service runs as ${got}"
    else echo "FAILED: the ${name} service runs as ${got}"; bad=1; fi
done
if [[ -n "${web:-}" ]]; then
    user=$(stat -c %U "/proc/${web}")
    if [[ "${user}" == cgweb ]]; then echo "ok: the page runs as user cgweb"
    else echo "FAILED: the page runs as user ${user}"; bad=1; fi
fi
code=$(python3 -c "
import urllib.error, urllib.request
try: urllib.request.urlopen('http://127.0.0.1:8099/', timeout=5); print(200)
except urllib.error.HTTPError as e: print(e.code)")
if [[ "${code}" == 403 ]]; then echo "ok: the page refuses anyone but the ingress proxy (403)"
else echo "FAILED: the page answers ${code} to another address"; bad=1; fi
exit "${bad}"
INSIDE

out=$(ingress "/?tab=log")
if [[ "$(head -n 1 <<< "${out}")" == 200 ]] && grep -q 'Event log' <<< "${out}" && grep -q 'Reference built' <<< "${out}"; then
    ok "the page answers the ingress address with the guard's events"
else
    fail "the page does not show the guard's events: $(head -c 300 <<< "${out}")"
fi
out=$(ingress / POST)
[[ "$(head -n 1 <<< "${out}")" == 202 ]] && ok "the page takes a check request" || fail "check request: $(head -c 200 <<< "${out}")"
# The guard's data is for root and the group cgweb only: read inside
if wait_for "docker exec '${APP}' grep -q 'Check requested on the page' /data/crash_guard/events.log 2> /dev/null" 30; then
    ok "the guard takes the check request"
else
    fail "the guard does not take the check request"
fi

if (( APPARMOR )); then
    found=$(denials crash_guard)
    if [[ -z "${found}" ]]; then ok "no DENIED line for the profile"
    else fail "the kernel refused the profile:"; echo "${found}"; fi

    stop
    echo "--- a profile without the Docker socket rule is caught"
    sed -e 's/^profile crash_guard /profile crash_guard_mutant /' -e '/^  \/run\/docker.sock rw,$/d' \
        "${here}/../crash_guard/apparmor.txt" > "${mutant_file}"
    grep -q '/run/docker.sock' "${mutant_file}" && fail "the copy still has the Docker socket rule"
    sudo apparmor_parser -r -W "${mutant_file}"
    start crash_guard_mutant
    if wait_for '[[ -n "$(denials crash_guard_mutant)" ]]' 60; then
        ok "the kernel refuses the copy: $(denials crash_guard_mutant | grep -o 'operation="[^"]*".*name="[^"]*"' | head -n 1)"
    else
        fail "no DENIED line for the copy without the Docker socket rule"
    fi
    sleep 10
    (( $(rounds) == 0 )) && ok "and the guard does not reach its main loop" || fail "the guard runs without the Docker socket rule"
    sudo apparmor_parser -R "${mutant_file}"
    rm -f "${mutant_file}"
fi

(( FAILED == 0 )) && echo "--- all checks passed"
exit "${FAILED}"
