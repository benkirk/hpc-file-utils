#!/usr/bin/env bash
# pytest-mark: mpi
#
# bin/hfu-launch for real: it activates this checkout's env and launches walkfind over a
# small tree with the launcher that env was built for. tests/hfu_launch_test.sh covers
# the command lines; this is the one that needs MPI (in a PBS job on derecho).

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
top="$(dirname "${here}")"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

mkdir -p "${tmp}/tree/a" "${tmp}/tree/b" "${tmp}/run"
echo data > "${tmp}/tree/a/x.nc"
ln -s ../a/x.nc "${tmp}/tree/b/x.nc"

# Open MPI wants --oversubscribe for 3 ranks on a small runner; PALS has no such option
more=()
if mpiexec --version 2>&1 | grep -q -e 'Open MPI' -e OpenRTE; then
    more=(--mpi --oversubscribe)
fi

cd "${tmp}/run" || exit 1
"${top}/bin/hfu-launch" --np 3 "${more[@]}" walkfind --dirs "${tmp}/tree" --progress 0 \
    --output found.list > stdout 2> stderr
rc=$?
if [[ ${rc} -ne 0 ]]; then
    echo "FAIL: hfu-launch exited ${rc}"; cat stdout stderr; exit 1
fi
grep -q -e '^--> Find: walked 4 entries below the roots (3 directories scanned); matched 4 ' stdout \
    || { echo "FAIL: no Find line"; cat stdout stderr; exit 1; }
grep -q -e '^Running walkfind on 3 MPI ranks' stdout || { echo "FAIL: not 3 ranks"; cat stdout; exit 1; }
[[ $(wc -l < found.list) -eq 4 ]] || { echo "FAIL: the list"; cat found.list; exit 1; }
grep -q -e '^hfu-launch: walkfind is ' stderr || { echo "FAIL: the launcher's line is not on stderr"; cat stderr; exit 1; }
! grep -q -e '^hfu-launch' stdout || { echo "FAIL: the launcher wrote to stdout"; exit 1; }
echo "passed: $(grep -e '^hfu-launch' stderr)"
