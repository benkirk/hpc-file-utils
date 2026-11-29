#!/usr/bin/env bash
#
# glade_hsm2 vs bash glade_hsm, read-only subcommands, anywhere (no /glade needed).
# Both tools run on the same scratch tree (GLADE_HSM_ROOTS, a scratch log_dir) and their
# results are compared by numbers, states and paths, not text (parity_compare.py):
#   - status <dir>, inspect <dir>: Total Files / Offline / Premigrated / On Disk / True Size,
#     and HSM Suitability where the two rules agree (the documented difference elsewhere).
#     Counts are exact; sizes only to the 2 decimals bash prints, so a subtree under 1 KiB
#     (printed in bytes) checks the byte sums exactly.
#   - status <each file>: the same (path, state) set
#   - a recall log planted in log_dir is found by both
# glade_hsm2 runs with --readable (bash counts find -readable files); its default counts every
# regular file, which is checked once against the one unreadable file in the tree.
# A sparse file stands in for an offline one (the size heuristic), as in
# tools/glade_hsm/tests/glade_hsm_recall_test.sh.

set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=hpc_file_utils/hsm/tests/lib.sh
source "${here}/lib.sh"
${gnu_find} || { echo "SKIP: needs GNU find (-readable)"; exit 77; }
export log_dir="${scratch}/logs"
mkdir -p "${log_dir}"

MiB=1048576
cold="${scratch}/campaign/proj/COLD_STORAGE/run1"
warm="${scratch}/campaign/proj/data"
mkdir -p "${cold}/a/b" "${cold}/with space" "${cold}/tiny/sub" "${warm}"

# COLD_STORAGE tree: rules agree on every file here
truncate -s 200M "${cold}/offline-1.dat"                       # no blocks: reads as offline
truncate -s 300M "${cold}/a/offline-2.dat"
head -c $((110 * MiB)) /dev/urandom > "${cold}/a/b/big.dat"   # resident, > 100 MiB: candidate
: > "${cold}/empty.txt"
for i in $(seq 1 150); do echo "${i}" > "${cold}/a/b/small-${i}.txt"; done
echo x > "${cold}/with space/x y.txt"
for i in 1 2 3 4 5 6 7; do printf '%*s' $((i * 13)) '' > "${cold}/tiny/t${i}"; done   # 364 bytes
printf 'odd size\n' > "${cold}/tiny/sub/s"
ln -s offline-1.dat "${cold}/link.dat"                         # symlink: counted by neither
if [[ $(id -u) -ne 0 ]]; then
    echo secret > "${cold}/a/unreadable.txt"; chmod 000 "${cold}/a/unreadable.txt"
fi

# outside COLD_STORAGE: where the rules differ (documented in hpc_file_utils/hsm/README.md)
head -c $((10 * MiB)) /dev/urandom > "${warm}/compressed.dat"
truncate -s 200M "${warm}/compressed.dat"          # 20x: resident, 10 MiB allocated
head -c $((110 * MiB)) /dev/urandom > "${warm}/linked.dat"
ln "${warm}/linked.dat" "${warm}/linked.link"      # nlink 2: never migrated
head -c $((110 * MiB)) /dev/urandom > "${warm}/plain.dat"

# a recall log for the COLD_STORAGE dir, as bash writes it
sha="$(echo "${cold}" | sha256sum | awk '{print $1}')"
ts="$(date +%F@%T)"
cat > "${log_dir}/recall-${USER:-u}-${sha:0:16}-${ts}.log" <<EOF
${ts}: ${USER:-u} initiated '${cold}' recall request
${ts}: requested file list: '${log_dir}/recall-${USER:-u}-${sha:0:16}-${ts}.filelist'
EOF

out="${scratch}/out"
mkdir -p "${out}"
bash_run() { bash "${bash_tool}" "$@" 2>&1; }
hsm2_run() { "${py}" -m hpc_file_utils.hsm "$@" --readable --json; }
compare() { "${py}" "${here}/parity_compare.py" "$@" || status=1; }

echo "# status <COLD_STORAGE dir>"
bash_run status "${cold}" > "${out}/bash-status.txt"
hsm2_run status "${cold}" > "${out}/hsm2-status.json" || fail "glade_hsm2 status"
compare totals "${out}/bash-status.txt" "${out}/hsm2-status.json"
compare logs "${out}/bash-status.txt" "${out}/hsm2-status.json" "${cold}"

echo "# status <COLD_STORAGE dir>, glade_hsm2's default (no --readable)"
"${py}" -m hpc_file_utils.hsm status --json "${cold}" > "${out}/hsm2-status-all.json"
counts="$("${py}" -c 'import json, sys
n = [json.load(open(f))["results"][0]["totals"]["files"] for f in sys.argv[1:]]
print(n[0], n[1])' "${out}/hsm2-status.json" "${out}/hsm2-status-all.json")"
read -r n_readable n_all <<< "${counts}"
extra=0
[[ $(id -u) -ne 0 ]] && extra=1           # the chmod 000 file, when not root
if [[ ${n_all} -eq $(( n_readable + extra )) ]]; then
    echo "ok   - default counts the unreadable file too: ${n_all} = ${n_readable} + ${extra}"
else
    fail "default: ${n_all} files, --readable: ${n_readable}, expected +${extra}"
fi

echo "# status <sub-KiB dir>: byte sums exact"
bash_run status "${cold}/tiny" > "${out}/bash-tiny.txt"
hsm2_run status "${cold}/tiny" > "${out}/hsm2-tiny.json" || fail "glade_hsm2 status tiny"
compare totals "${out}/bash-tiny.txt" "${out}/hsm2-tiny.json"

echo "# inspect <COLD_STORAGE dir>"
bash_run inspect "${cold}" > "${out}/bash-inspect.txt"
hsm2_run inspect "${cold}" > "${out}/hsm2-inspect.json" || fail "glade_hsm2 inspect"
compare totals "${out}/bash-inspect.txt" "${out}/hsm2-inspect.json"

echo "# inspect <dir where the suitability rules differ>"
bash_run inspect "${warm}" > "${out}/bash-inspect-warm.txt"
hsm2_run inspect "${warm}" > "${out}/hsm2-inspect-warm.json" || fail "glade_hsm2 inspect"
# bash: compressed + both links + plain = 4; the policy: only plain.dat
compare totals "${out}/bash-inspect-warm.txt" "${out}/hsm2-inspect-warm.json" --suitability 4:1

echo "# status <each file>"
# bash splits its file arguments on spaces, so names with spaces are left out here
mapfile -t files < <(find "${cold}" -type f -readable ! -name '* *' | sort)
bash_run status "${files[@]}" > "${out}/bash-files.txt"
hsm2_run status "${files[@]}" > "${out}/hsm2-files.json" || fail "glade_hsm2 status files"
compare files "${out}/bash-files.txt" "${out}/hsm2-files.json"

if [[ ${status} -ne 0 ]]; then
    for f in "${out}"/*; do echo "--- ${f##*/}"; head -n 40 "${f}"; done
fi
exit "${status}"
