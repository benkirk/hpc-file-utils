#!/usr/bin/env bash
#
# glade_hsm recall/status safety checks, anywhere: no /glade needed.
# A scratch tree stands in for campaign storage (GLADE_HSM_ROOTS), a sparse file
# stands in for an offline (migrated) file, a partly sparse one for a compressed
# file, and the y/n answer comes from a file (GLADE_HSM_TTY).
#   - answering "n" must leave no *.filelist (the root watcher would recall it)
#   - answering "y" leaves exactly one, listing only the offline file, and no temp files
#   - status must not crash on an empty file, nor call a compressed file "migrated"

set -uo pipefail
tool="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/glade_hsm"

for cmd in numfmt sha256sum realpath truncate python3; do
    command -v "${cmd}" >/dev/null 2>&1 || { echo "SKIP: ${cmd} not found"; exit 77; }
done
stat --format=%s / >/dev/null 2>&1 || { echo "SKIP: needs GNU stat"; exit 77; }

scratch="$(mktemp -d)"
trap 'rm -rf "${scratch}"' EXIT
scratch="$(realpath "${scratch}")"
export HOME="${scratch}" GLADE_HSM_ROOTS="${scratch}/campaign/"

cold="${scratch}/campaign/proj/COLD_STORAGE"
mkdir -p "${cold}/run1"
truncate -s 200M "${cold}/run1/offline.dat"                    # no blocks: reads as offline
dd if=/dev/urandom of="${cold}/run1/compressed.dat" bs=1048576 count=10 2>/dev/null
truncate -s 200M "${cold}/run1/compressed.dat"                 # 20x smaller on disk: not offline
: > "${cold}/run1/empty.txt"
echo n > "${scratch}/answer.n"
echo y > "${scratch}/answer.y"

status=0
ok()   { echo "ok   - $*"; }
fail() { echo "FAIL - $*"; status=1; }

# run <y|n> <log_dir> <glade_hsm args...>
run()
{
    local answer=${1} logs=${2}
    shift 2
    mkdir -p "${logs}"
    log_dir="${logs}" GLADE_HSM_TTY="${scratch}/answer.${answer}" bash "${tool}" "$@" 2>&1
}

# count <dir> <name pattern>
count() { find "${1}" -maxdepth 1 -name "${2}" | wc -l | tr -d ' '; }

for kind in file dir; do
    if [[ ${kind} == file ]]; then
        targets=("${cold}/run1/offline.dat" "${cold}/run1/compressed.dat" "${cold}/run1/empty.txt")
    else
        targets=("${cold}/run1")
    fi

    logs="${scratch}/logs-${kind}-n"
    out="$(run n "${logs}" recall "${targets[@]}")"; rc=$?
    if [[ ${rc} -eq 0 && $(count "${logs}" '*.filelist') -eq 0 && $(count "${logs}" '.recall-*') -eq 0 ]]; then
        ok "recall (${kind}): answering n requests nothing"
    else
        fail "recall (${kind}): answering n: exit ${rc}, $(count "${logs}" '*.filelist') filelist(s), $(count "${logs}" '.recall-*') temp file(s)"
        echo "${out}" | sed 's/^/    /'
    fi

    logs="${scratch}/logs-${kind}-y"
    out="$(run y "${logs}" recall "${targets[@]}")"; rc=$?
    lists=("${logs}"/*.filelist)
    if [[ ${rc} -eq 0 && $(count "${logs}" '*.filelist') -eq 1 && $(count "${logs}" '.recall-*') -eq 0 ]] \
        && [[ "$(cat "${lists[0]}")" == "${cold}/run1/offline.dat" ]]; then
        ok "recall (${kind}): answering y requests exactly the offline file"
    else
        fail "recall (${kind}): answering y: exit ${rc}, $(count "${logs}" '*.filelist') filelist(s), $(count "${logs}" '.recall-*') temp file(s)"
        echo "${out}" | sed 's/^/    /'
        [[ -f ${lists[0]} ]] && sed 's/^/    list: /' "${lists[0]}"
    fi
done

# status <file>: one line per file, "<path>: [<size>, <state>]"
logs="${scratch}/logs-status"
out="$(run n "${logs}" status "${cold}/run1/offline.dat" "${cold}/run1/compressed.dat" "${cold}/run1/empty.txt")"; rc=$?
if [[ ${rc} -eq 0 \
    && ${out} == *"offline.dat: ["*", migrated]"* \
    && ${out} == *"compressed.dat: ["*", on disk]"* \
    && ${out} == *"empty.txt: ["*", on disk]"* ]]; then
    ok "status (files): offline, compressed and empty files reported correctly"
else
    fail "status (files): exit ${rc}"
    echo "${out}" | sed 's/^/    /'
fi

exit "${status}"
