#!/bin/bash
# Tests the guard service itself against a fake host (tests/fake_host.py):
# the start, the protection mode check, the status entities, a crash of Home
# Assistant with evidence kept as a case, cache drop, restart and
# notification, the restart limit, an intended stop, a check requested on
# the page, a check whose helper fails and, over MQTT (stubs), a broker that
# starts after the app. Run inside the built image, as root:
#   docker run --rm --add-host supervisor:127.0.0.1 -v "$PWD/tests:/tests:ro" \
#     --entrypoint bash <image> /tests/test_guard.sh
# journalctl is a stub; up to the last part there is no MQTT broker, so the
# entities are states set through the Home Assistant API.
set -u

readonly RUN=/etc/s6-overlay/s6-rc.d/guard/run
FAKE=$(mktemp -d)
WORK=$(mktemp -d)
FAILED=0
export PATH="/tests/stubs:${PATH}" SUPERVISOR_TOKEN=test-token

expect() {
    local name=$1 got=$2 want=$3
    if [[ "${got}" == "${want}" ]]; then
        echo "ok    ${name}"
    else
        echo "FAIL  ${name}: got '${got}', want '${want}'"
        FAILED=1
    fi
}
wait_for() { local i; for ((i = 0; i < $2 * 5; i++)); do eval "$1" && return 0; sleep 0.2; done; return 1; }
requests() { jq -c "select($1)" "${FAKE}/requests.jsonl"; }
count() { requests "$1" | wc -l | tr -d ' '; }
# The ID of the Home Assistant container in tests/fake_host.py
readonly HA_ID=0123456789ab0123456789ab0123456789ab0123456789ab0123456789abcdef
event() {
    jq -nc --arg a "$1" --arg c "$2" --arg id "${3:-${HA_ID}}" --argjson t "$(date +%s%N)" \
        '{Action:$a, timeNano:$t, Actor:{ID:$id, Attributes:{name:"homeassistant", exitCode:$c}}}' >> "${FAKE}/events.jsonl"
}
events_log() { cat /data/crash_guard/events.log 2>/dev/null; }

# The service with the options the app would get; with GUARD_MQTT=1 it has a
# broker (the mosquitto stubs)
start_guard() {
    bash -c '
        source /usr/lib/bashio/bashio.sh
        bashio::config() {
            case "$1" in
                check_interval) echo 1 ;;
                max_restarts_per_hour) echo 1 ;;
                verify_on_drop) echo true ;;
                drop_on_schedule) echo false ;;
                ram_lock) echo false ;;
                entity_prefix) echo test ;;
                name_prefix) echo Test ;;
                crash_window_hours) echo 24 ;;
                cases_to_keep) echo 20 ;;
                drop_times) echo 25:00 ;;
                bad_pages) echo 0x1cc447 ;;
                discovery_prefix) echo homeassistant ;;
                *) echo null ;;
            esac
        }
        bashio::services.available() { (( ${GUARD_MQTT:-0} )); }
        bashio::services() { case "$2" in host) echo broker ;; port) echo 1883 ;; *) echo ;; esac; }
        source "$0"
    ' "${RUN}" >> "${WORK}/log" 2>&1 &
    GUARD=$!
}

python3 /tests/fake_host.py "${FAKE}" &
FAKE_PID=$!
wait_for '[[ -e "${FAKE}/ready" ]]' 10
echo selfcid > /run/cid

echo '# Protection mode'
touch "${FAKE}/protected"
start_guard
wait "${GUARD}"
expect 'stops' "$?" 1
expect 'says why in the log' "$(grep -c 'Please deactivate the protection mode' "${WORK}/log")" 1
expect 'and as a notification' \
    "$(count '.path == "/core/api/services/persistent_notification/create" and .body.notification_id == "crash_guard_protection_mode"')" 1
rm "${FAKE}/protected"

echo '# Start'
start_guard
wait_for 'grep -q "Crash Guard active" "${WORK}/log"' 30
expect 'running' "$(grep -c 'Crash Guard active' "${WORK}/log")" 1
expect 'notification of the protection mode taken down' \
    "$(count '.path == "/core/api/services/persistent_notification/dismiss"')" 1
expect 'reference built from the Home Assistant image' "$(events_log | grep -c 'Reference built')" 1
drop='.path == "/containers/create" and (.body.Cmd | join(" ") | test("drop_caches"))'
expect 'helpers run the image of the app itself' \
    "$(requests '.path == "/containers/create"' | jq -r '.body.Image' | sort -u)" \
    sha256:feedfacefeedfacefeedfacefeedfacefeedfacefeedfacefeedfacefeedface
expect 'reference read from the cache and straight from the drive' \
    "$(requests '.path == "/containers/create" and .body.Entrypoint[0] == "/usr/local/bin/cg-hash.sh"' | jq -r '.body.Cmd[0]' | tr '\n' ' ')" \
    '/data/crash_guard/layers.txt --direct '
expect 'the cache is not dropped for the reference' "$(requests "${drop}" | wc -l | tr -d ' ')" 0
expect 'no secret on a command line' \
    "$(requests '.path == "/containers/create"' | jq -r '.body.Cmd | join(" ")' | grep -c test-token)" 0
expect 'the Supervisor token is in a file only root can read' "$(stat -c '%a %U' /run/crash-guard/supervisor.header)" '600 root'
wait_for '[[ $(count ".path == \"/core/api/states/binary_sensor.test_crashes\"") -gt 0 &&
           $(count ".path == \"/core/api/states/binary_sensor.test_corrupted_cache\"") -gt 0 &&
           $(count ".path == \"/core/api/states/binary_sensor.test_memory_lock_problem\"") -gt 0 ]]' 30
state() { requests ".path == \"/core/api/states/$1\"" | tail -1 | jq -r "$2"; }
status() { jq -r "$1" /data/crash_guard/status.json 2>/dev/null; }
expect 'only the three problem sensors' \
    "$(requests '.path | startswith("/core/api/states/")' | jq -r .path | sort -u | tr '\n' ' ')" \
    '/core/api/states/binary_sensor.test_corrupted_cache /core/api/states/binary_sensor.test_crashes /core/api/states/binary_sensor.test_memory_lock_problem '
expect 'problem sensors' "$(state binary_sensor.test_crashes .body.attributes.device_class)" problem
expect 'memory lock in effect: no problem' "$(state binary_sensor.test_memory_lock_problem .body.state)" off
expect 'no cache check yet' "$(state binary_sensor.test_corrupted_cache .body.state)" unknown
expect 'program crashes in the window are a problem' "$(state binary_sensor.test_crashes .body.state)" on
expect 'status for the web page: lock' "$(status '.lock.active, .lock.range')" "$(printf 'true\n0x1cc400000-0x1cc5fffff (2 MB)')"
expect 'status for the web page: crashes' "$(status '[.crashes.boot, (.crashes.programs | length), (.crashes.home_assistant | length)] | join(" ")')" '2 2 0'
expect 'status for the web page: settings' "$(status '[.cases_to_keep, .bad_pages[0]] | join(" ")')" '20 0x1cc447'

echo '# Crash of Home Assistant'
mkdir -p /homeassistant
echo 'api_password: hunter2' > /homeassistant/secrets.yaml
ln -sf /homeassistant/secrets.yaml /homeassistant/home-assistant.log.fault
touch "${FAKE}/ha_stopped"
event die 139
wait_for 'events_log | grep -q "Crash handled"' 30
expect 'crash handled' "$(events_log | grep -c 'Crash handled: exit 139')" 1
expect 'Home Assistant started again' "$(count '.path == "/core/start" and .method == "POST"')" 1
expect 'cache dropped by a privileged helper without network' \
    "$(requests "${drop}" | jq -c '.body.HostConfig | [.Privileged, .NetworkMode, .ReadonlyRootfs]')" '[true,"none",true]'
expect 'evidence of the container that crashed, by its ID' \
    "$(count ".path == \"/containers/${HA_ID}/json\"")|$(count ".path == \"/containers/${HA_ID}/logs\"")" '1|1' 
expect 'case kept in the private data' "$(find /data/crash_guard/cases -mindepth 1 -maxdepth 1 -name '*-crash' | wc -l | tr -d ' ')" 1
expect 'with the logs' "$(find /data/crash_guard/cases -name container.log | wc -l | tr -d ' ')" 1
expect 'without the full hash lists' "$(find /data/crash_guard/cases -name '*.sha' | wc -l | tr -d ' ')" 0
expect 'a symlinked fault log is not copied' "$(grep -rl hunter2 /data/crash_guard/cases 2>/dev/null | wc -l | tr -d ' ')" 0
expect 'nothing reaches /share' "$(requests '.path == "/containers/create"' | jq -r '.body.HostConfig.Binds // [] | .[]' | grep -c share)" 0
expect 'no notification of its own (automations use the sensors)' "$(count '.path | startswith("/core/api/services/notify")')" 0
wait_for '[[ "$(status ".crashes.home_assistant | length")" == 1 ]]' 15
expect 'the crash is on the web page' "$(status '.crashes.home_assistant[0].message')" \
    "$(events_log | grep 'Crash handled' | cut -d' ' -f2-)"
expect 'crashes state' "$(state binary_sensor.test_crashes .body.state)" on

echo '# Restart limit'
event die 139
wait_for 'events_log | grep -q "NOT handled"' 15
expect 'second crash within the hour only logged' "$(events_log | grep -c 'limit of 1/h reached')" 1
expect 'no second start' "$(count '.path == "/core/start"')" 1

echo '# Intended stop'
event kill -
event die 139
wait_for 'events_log | grep -q "after an intended stop"' 15
expect 'exit after a stop only logged' "$(events_log | grep -c 'after an intended stop - only logged')" 1

echo '# Check requested on the page'
drops_before=$(requests "${drop}" | wc -l | tr -d ' ')
# The fake helper hashes nothing: an empty reference, the request is skipped
mkdir -p /data/crash_guard/web
touch /data/crash_guard/web/check.request
wait_for 'events_log | grep -q "requested on the page skipped"' 15
expect 'without a reference: skipped' "$(events_log | grep -c 'skipped: no reference')" 1
for ref in /data/crash_guard/ref/*.sha; do echo "$(printf '0%.0s' {1..64})  /x" > "${ref}"; done
touch /data/crash_guard/web/check.request
wait_for 'events_log | grep -q "Check (no drop)"' 30
expect 'request taken' "$([[ -e /data/crash_guard/web/check.request ]] && echo left || echo taken)" taken
expect 'checked on request' "$(events_log | grep -c 'Check requested on the page$')" 1
expect 'without dropping the cache' "$(requests "${drop}" | wc -l | tr -d ' ')" "${drops_before}"
expect 'checked once' "$(events_log | grep -c 'Check (no drop)')" 1
expect 'no running marker left' "$([[ -e /data/crash_guard/check.running ]] && echo left || echo none)" none
touch /data/crash_guard/web/check.request
wait_for 'events_log | grep -q "requested on the page ignored"' 15
expect 'a second request within 10 minutes is ignored' "$(events_log | grep -c 'Check (no drop)')" 1

echo '# Stop'
kill -TERM "${GUARD}"
wait_for '! kill -0 "${GUARD}" 2>/dev/null' 15
expect 'stops on TERM' "$(kill -0 "${GUARD}" 2>/dev/null && echo running || echo stopped)" stopped

echo '# A check whose hash helper fails'
touch "${FAKE}/hash_fails"
corrupted_before=$(events_log | grep -c 'CORRUPTED')
start_guard
wait_for 'grep -c "Crash Guard active" "${WORK}/log" | grep -q 2' 30
touch /data/crash_guard/web/check.request
wait_for 'events_log | grep -q "Check (no drop) failed"' 30
expect 'the failure is logged with the answer' "$(events_log | grep -c 'Check (no drop) failed: sha256sum: read error')" 1
expect 'as an unknown result' "$(tail -1 /data/crash_guard/drops.log | cut -d' ' -f2-)" 'cache=? fresh=- (check failed)'
expect 'no RAM error reported' "$(events_log | grep -c 'CORRUPTED')" "${corrupted_before}"
expect 'no case kept' "$(find /data/crash_guard/cases -mindepth 1 -maxdepth 1 -name '*-check' | wc -l | tr -d ' ')" 0
wait_for '[[ "$(state binary_sensor.test_corrupted_cache .body.state)" == unknown ]]' 15
expect 'corrupted cache turns unknown' "$(state binary_sensor.test_corrupted_cache .body.state)" unknown
wait_for '[[ "$(status ".check.when")" != null ]]' 15
expect 'the page knows when it failed' "$(status '[.check.corrupted, (.check.when != null)] | map(tostring) | join(" ")')" 'null true'
kill -TERM "${GUARD}"
wait_for '! kill -0 "${GUARD}" 2>/dev/null' 15

echo '# MQTT broker that starts after the app'
rm -f "${FAKE}/hash_fails"
# The broker is not there yet: the first three reads fail, then the first
# device message (the shared mosquitto stubs)
export PUBLISHED="${WORK}/published" SUB_FAIL=3 DISC_FAIL=1 CG_HOLD_RETRY=1
: > "${PUBLISHED}"
readonly DEVICE=homeassistant/device/crash_guard/config
devices() { grep -c "^${DEVICE}	" "${PUBLISHED}"; }
GUARD_MQTT=1 start_guard
wait_for 'grep -c "Crash Guard active" "${WORK}/log" | grep -q 3' 30
expect 'guards without waiting for the broker' "$(grep -c 'Crash Guard active' "${WORK}/log")" 3
# The log line follows the device message, the removals and online
wait_for '(( $(devices) > 0 )) && grep -q "Entities announced" "${WORK}/log"' 15
expect 'tried every check interval until the broker took it' \
    "$(( $(cat "${PUBLISHED}.scalls") > SUB_FAIL ))|$(cat "${PUBLISHED}.dcalls")" '1|2'
expect 'warns once that the entities could not be announced' \
    "$(grep -c 'Entities could not be announced, MQTT broker not reachable' "${WORK}/log")" 1
expect 'no error of the broker in the log' "$(grep -c 'Error: ' "${WORK}/log")" 0
expect 'device message once the broker is there' \
    "$(grep "^${DEVICE}	" "${PUBLISHED}" | tail -1 | cut -f2 | jq -c '.components | keys')" \
    '["corrupted_cache","crashes","memory_lock_problem"]'
expect 'logs that the entities are announced' "$(grep -c 'Entities announced through MQTT discovery' "${WORK}/log")" 1
wait_for 'grep -q "^crash_guard/availability	online$" "${PUBLISHED}"' 15
expect 'online after the device message' \
    "$(awk -F '\t' -v d="${DEVICE}" '$1 == d { seen = 1 } seen && $1 == "crash_guard/availability" && $2 == "online" { print "yes"; exit }' "${PUBLISHED}")" yes
wait_for 'grep -q "^crash_guard/crashes	" "${PUBLISHED}"' 15
expect 'states sent to the broker' "$(grep -c '^crash_guard/crashes	on$' "${PUBLISHED}")" 1
# The availability connection drops (broker restart): announced again
sleep 3
before=$(devices)
# The stub connection is "sleep 600"; there is no pkill in the image
for p in /proc/[0-9]*; do
    [[ "$(tr '\0' ' ' < "${p}/cmdline" 2> /dev/null)" == *'sleep 600 ' ]] && kill "${p#/proc/}"
done
wait_for '(( $(devices) > before ))' 15
expect 'announced again after a new connection' "$(( $(devices) > before ))" 1
expect 'not logged again' "$(grep -c 'Entities announced through MQTT discovery' "${WORK}/log")" 1
kill -TERM "${GUARD}"
wait_for '! kill -0 "${GUARD}" 2>/dev/null' 15
expect 'offline on stop' "$(tail -1 "${PUBLISHED}")" 'crash_guard/availability	offline'

kill "${FAKE_PID}" 2>/dev/null
if (( FAILED )); then
    echo '--- service log:'
    cat "${WORK}/log"
    echo '--- events.log:'
    events_log
    exit 1
fi
echo 'All tests passed'
