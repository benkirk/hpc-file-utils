#!/usr/bin/env bash
#
# glade_hsm2's output for a fixed set of cases, normalised, for a before/after diff of a change
# under hpc_file_utils/hsm/ (the unplanned-city-sweep and pr-review skills).
#
#   tests/tools/hsm2_capture.sh <tree> <outdir>
#
# <tree> holds hpc_file_utils/: a checkout, or `git archive <rev> hpc_file_utils | tar -x -C
# <tree>`. The tool runs as `python -S -m hpc_file_utils.hsm` from inside <tree> (no site, so
# an editable install cannot stand in for it; the hsm package needs only the standard library),
# and the first line printed is the module it imported: check it before trusting a diff.
#
#   git archive origin/main hpc_file_utils | tar -x -C /tmp/main
#   tests/tools/hsm2_capture.sh /tmp/main /tmp/cap-main
#   tests/tools/hsm2_capture.sh . /tmp/cap-head
#   diff -r /tmp/cap-main /tmp/cap-head
#
# Each case writes <outdir>/NN-name.out and NN-name.err, the exit status last (one unbuffered
# case writes both streams together to NN-name.both). The cases:
# status, inspect and recall -f on directories and files, inside and outside COLD_STORAGE, an
# unreadable directory (not as root), mixed targets in one command (the order of the notes is
# output too), text and --json, and the command line's error paths. Paths, timestamps, labels
# and durations are normalised, so two captures of unchanged output diff clean. Everything
# happens in a fresh mktemp tree: GLADE_HSM_NO_GPFS (the size heuristic), its own log_dir,
# and a GLADE_HSM_MMCHATTR that does not exist (never the real one; recall then leaves every
# resident file to the service, the same on every host). The last cases run recall with the
# repository's fake mmchattr instead (hpc_file_utils/hsm/tests/fake_mmchattr.sh, beside this
# script, so a capture of an older tree runs the same one), for the route where resident
# files are made writable.
# HFU_PYTHON names the Python (default python3).

set -uo pipefail
[[ $# -eq 2 ]] || { sed -n '3,6p' "$0"; exit 2; }
tree="$(cd "${1}" && pwd -P)" || exit 2
out="${2}"
py="${HFU_PYTHON:-python3}"
fake_mmchattr="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)/hpc_file_utils/hsm/tests/fake_mmchattr.sh"
[[ -d ${tree}/hpc_file_utils/hsm ]] || { echo "${tree}: no hpc_file_utils/hsm" >&2; exit 2; }
mkdir -p "${out}" && out="$(cd "${out}" && pwd -P)"

base="$(mktemp -d)"
trap 'chmod -R u+rwX "${base}" 2>/dev/null; rm -rf "${base}"' EXIT
base="$(cd "${base}" && pwd -P)"
camp="${base}/campaign" logs="${base}/logs"
run1="${camp}/proj/COLD_STORAGE/run1" run2="${camp}/proj/COLD_STORAGE/run2"
run3="${camp}/proj/COLD_STORAGE/run3" warm="${camp}/proj/warm"
mkdir -p "${logs}" "${run1}/sub" "${run1}/locked" "${run2}" "${run3}" "${warm}"
truncate -s 200M "${run1}/offline-1.dat"                   # no blocks: offline to the heuristic
truncate -s 300M "${run1}/sub/offline-2.dat"
truncate -s 150M "${run1}/locked/off-3.dat"
truncate -s 120M "${run2}/offline-4.dat"
printf '%01000d' 0 > "${run1}/small.txt"
printf 'w\n' > "${warm}/w.txt"
printf 'r\n' > "${run3}/resident.txt"                       # nothing offline under run3
locked=false
if [[ $(id -u) -ne 0 ]]; then chmod 0 "${run1}/locked"; locked=true; fi

export GLADE_HSM_ROOTS="${camp}/" log_dir="${logs}" GLADE_HSM_NO_GPFS=1
export GLADE_HSM_STATUS_FILE="${base}/no-status" GLADE_HSM_TTY=/dev/null
export GLADE_HSM_MMCHATTR="${base}/no-mmchattr"

(cd "${tree}" && "${py}" -S -c 'import hpc_file_utils.hsm.cli as c; print(c.__file__)')

i=0
# Requests made in one second are listed in the order of their file names, which hold a hash
# of the (random) tree's path: a command that writes a request starts a new second (cw), and
# writes at most one.
c() {
    local name=${1}
    shift
    i=$((i + 1))
    local stem
    stem="${out}/$(printf %02d "${i}")-${name}"
    (cd "${tree}" && "${py}" -S -m hpc_file_utils.hsm "$@") > "${stem}.out" 2> "${stem}.err"
    echo "exit=$?" >> "${stem}.err"
}
cw() { sleep 1; c "$@"; }
# unbuffered, stdout and stderr in one file: how the notes and the results interleave
cu() {
    local name=${1}
    shift
    i=$((i + 1))
    local stem
    stem="${out}/$(printf %02d "${i}")-${name}"
    (cd "${tree}" && "${py}" -S -u -m hpc_file_utils.hsm "$@") > "${stem}.both" 2>&1
    echo "exit=$?" >> "${stem}.both"
}

c usage
c no-paths status
c outside-campaign inspect "${base}"
c migrate migrate "${run1}"
c status-dir status "${run1}"
c status-dir-json status --json "${run1}"
c status-files status "${run1}/offline-1.dat" "${run1}/small.txt" "${warm}/w.txt"
c status-warm status "${warm}"
c status-mixed status "${run1}" "${warm}" "${run2}/offline-4.dat" "${run2}"
c inspect inspect "${run1}" "${run1}/small.txt"
c inspect-json inspect --json "${run1}"
c inspect-mixed inspect "${warm}" "${run1}" "${run2}"
cu status-mixed-interleaved status "${run1}" "${warm}" "${run2}/offline-4.dat" "${run2}"
if ${locked}; then
    c status-locked status "${run1}/locked"
    c status-locked-json status --json "${run1}/locked"
    c inspect-locked-json inspect --json "${run1}/locked"
    c recall-locked recall -f "${run1}/locked"
    c recall-locked-json recall -f --json "${run1}/locked"
fi
c recall-warm recall -f "${warm}" "${warm}/w.txt"
cu recall-mixed-interleaved recall -f "${run3}" "${warm}" "${run1}/locked"
c recall-no-tty recall "${run2}"
c recall-nothing-offline recall -f "${run3}"
cw recall-mixed recall -f "${run2}" "${warm}" "${run3}" "${warm}/w.txt"
cw recall-dir-json recall -f --json "${run1}/sub"
cw recall-files recall -f "${run1}/offline-1.dat" "${run1}/small.txt"
c status-after-recalls status "${run1}"
c status-after-recalls-json status --json "${run1}"
chmod -R u+rwX "${base}"
# with the fake mmchattr: everything made writable (no request), then a request for the rest
GLADE_HSM_MMCHATTR="${fake_mmchattr}" c recall-fake-all-writable recall -f "${run3}"
GLADE_HSM_MMCHATTR="${fake_mmchattr}" cw recall-fake-writable-and-offline recall -f "${run1}"

# the tree's path, the user, timestamps, labels and durations vary between runs
me="$(id -un)"
for f in "${out}"/*; do
    sed -e "s|${base}|BASE|g" \
        -e "s/${me}/USER/g" \
        -e 's/[0-9]\{4\}-[0-9][0-9]-[0-9][0-9][@ T][0-9:.]*[0-9]/TS/g' \
        -e 's/[0-9a-f]\{16\}/LABEL/g' \
        -e 's/"seconds": [0-9.]*/"seconds": S/' \
        -e 's/ for [0-9][0-9dhms]*\([ ,)]\)/ for D\1/g' \
        "${f}" > "${f}.tmp" && mv "${f}.tmp" "${f}"
done
