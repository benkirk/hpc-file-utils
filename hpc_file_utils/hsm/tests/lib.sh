# shellcheck shell=bash disable=SC2034,SC2154  # sets the caller's variables; reads its `here`
# Sourced by glade_hsm2_parity_test.sh and glade_hsm2_recall_test.sh, after they set
# `here` (their own directory): the checkout and the two tools, the requirement checks (exit
# 77, a skip), a scratch campaign tree removed on exit, and the ok/fail reporting.
#
# Sets: repo, bash_tool, py, gnu_find (true when find has -readable, which bash status needs),
# scratch, status (0 until a fail), and exports HOME, GLADE_HSM_ROOTS, GLADE_HSM_NO_GPFS,
# GLADE_HSM_STATUS_FILE and PYTHONPATH (this checkout first).

repo="$(cd "${here}/../../.." && pwd)"
bash_tool="${repo}/tools/glade_hsm/glade_hsm"
py="${HFU_PYTHON:-python3}"

for cmd in sha256sum realpath truncate "${py}"; do
    command -v "${cmd}" >/dev/null 2>&1 || { echo "SKIP: ${cmd} not found"; exit 77; }
done
"${py}" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || { echo "SKIP: ${py} is older than 3.10"; exit 77; }
gnu_find=false
find / -maxdepth 0 -readable >/dev/null 2>&1 && gnu_find=true

scratch="$(mktemp -d)"
trap 'chmod -R u+rwX "${scratch}" 2>/dev/null; rm -rf "${scratch}"' EXIT
scratch="$(realpath "${scratch}")"
export HOME="${scratch}" GLADE_HSM_ROOTS="${scratch}/campaign/"
export GLADE_HSM_NO_GPFS=1 GLADE_HSM_STATUS_FILE="${scratch}/no-hsm.status"
export PYTHONPATH="${repo}${PYTHONPATH:+:${PYTHONPATH}}"

status=0
ok()   { echo "ok   - $*"; }
fail() { echo "FAIL - $*"; status=1; }
show() { echo "${1}" | sed 's/^/    /'; }
