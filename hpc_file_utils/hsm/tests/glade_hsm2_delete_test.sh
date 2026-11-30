#!/usr/bin/env bash
#
# glade_hsm2 delete end to end, anywhere (no /glade needed): the command as a user runs it,
# on a scratch campaign tree (GLADE_HSM_ROOTS) into a scratch log_dir, answers from files
# (GLADE_HSM_TTY), with fake_mmchattr.sh and fake_mmlssnapshot.sh, never the real ones.
#   - a dry run changes nothing and writes only its --list
#   - a wrong count, a snapshot, or no terminal deletes nothing and writes nothing
#   - the typed count deletes the tree: files (odd names too), a symlink (not its target),
#     a fifo and the directories; immutability is cleared first, for every regular file
#   - it leaves delete-<user>-<label>-<ts>.manifest (600, one row per regular file) and .log
#     (644) in log_dir, never a .filelist, and no dot-file
#   - a COLD_STORAGE directory given as the target is emptied and kept
# Sparse files stand in for offline ones (the size heuristic), as in the recall tests.

set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=hpc_file_utils/hsm/tests/lib.sh
source "${here}/lib.sh"
umask 022

cold="${scratch}/campaign/proj/COLD_STORAGE"
run="${cold}/run1"
outside="${scratch}/campaign/proj/outside"
mkdir -p "${run}/a/b" "${run}/with space" "${outside}"
truncate -s 200M "${run}/off-1.dat"
truncate -s 300M "${run}/a/b/off-2.dat"
truncate -s 150M "${run}/with space/off 3.dat"
for i in 1 2 3; do echo "${i}" > "${run}/a/small-${i}.txt"; done
echo x > "${run}/a/glob[1]*.txt"
echo x > "${run}/a/dash -- tape0=1234.txt"
echo keep > "${outside}/precious.txt"
ln -s "${outside}" "${run}/link-to-outside"
mkfifo "${run}/fifo"
n_regular=8
n_all=10                                       # plus the symlink and the fifo
other="${cold}/other"
mkdir -p "${other}/x"
echo y > "${other}/x/y.txt"

logs="${scratch}/logs"
mkdir -p "${logs}"
export log_dir="${logs}"
export GLADE_HSM_MMCHATTR="${here}/fake_mmchattr.sh"
export FAKE_MMCHATTR_LOG="${scratch}/mmchattr.calls"
export GLADE_HSM_MMLSSNAPSHOT="${here}/fake_mmlssnapshot.sh"
export GLADE_HSM_TAPE_INDEX_DIR="${scratch}/no-index"
unset FAKE_MMLSSNAPSHOT_MODE GLADE_HSM_DELETE_TEST_ANYWHERE
g() { "${py}" -m hpc_file_utils.hsm "$@"; }
logs_empty() { [[ -z $(ls -A "${logs}") ]]; }
tree_intact() { [[ -f ${run}/off-1.dat && -p ${run}/fifo && -L ${run}/link-to-outside ]]; }

# dry run
out=$(g delete --dry-run --list "${scratch}/would.tsv" "${run}" 2>&1)
if [[ $? -eq 0 ]] && tree_intact && logs_empty && [[ ! -s ${FAKE_MMCHATTR_LOG:-/nonexistent} ]]; then
    ok "dry run: nothing deleted or written"
else
    fail "dry run"; show "${out}"
fi
rows=$(grep -vc '^#' "${scratch}/would.tsv")
[[ ${rows} -eq ${n_regular} ]] && ok "dry run --list: ${rows} rows" \
    || fail "dry run --list: ${rows} rows, expected ${n_regular}"
grep -q "Files: ${n_regular} \[3 Offline, 0 Premigrated, 5 On Disk\], plus 2 links and specials" <<<"${out}" \
    && ok "dry run counts" || { fail "dry run counts"; show "${out}"; }

# refusals
echo 9 > "${scratch}/answer.wrong"
GLADE_HSM_TTY="${scratch}/answer.wrong" g delete "${run}" >/dev/null 2>&1
tree_intact && logs_empty && ok "a wrong count deletes nothing" || fail "a wrong count"
echo "${n_all}" > "${scratch}/answer.right"
FAKE_MMLSSNAPSHOT_MODE=snapshot GLADE_HSM_TTY="${scratch}/answer.right" g delete "${run}" >/dev/null 2>&1
rc=$?
[[ ${rc} -eq 1 ]] && tree_intact && logs_empty && ok "a snapshot refuses" || fail "a snapshot (rc ${rc})"
GLADE_HSM_TTY="${scratch}/no-terminal" g delete "${run}" >/dev/null 2>&1
rc=$?
[[ ${rc} -eq 1 ]] && tree_intact && logs_empty && ok "no terminal deletes nothing" || fail "no terminal (rc ${rc})"
g delete -f "${run}" >/dev/null 2>&1
rc=$?
[[ ${rc} -eq 2 ]] && tree_intact && ok "-f is refused" || fail "-f (rc ${rc})"

# the delete
out=$(GLADE_HSM_TTY="${scratch}/answer.right" g delete "${run}" 2>&1)
rc=$?
if [[ ${rc} -eq 0 && ! -e ${run} && -f ${outside}/precious.txt && -d ${cold} ]]; then
    ok "the typed count deletes the tree, not the symlink's target"
else
    fail "the delete (rc ${rc})"; show "${out}"
fi
cleared=$(grep -c "^${run}/" "${FAKE_MMCHATTR_LOG}" 2>/dev/null)
[[ ${cleared} -eq ${n_regular} ]] && ok "immutability cleared first on ${cleared} files" \
    || fail "cleared ${cleared}, expected ${n_regular}"
man=$(ls "${logs}"/delete-*.manifest 2>/dev/null)
log=${man%.manifest}.log
if [[ -f ${man} && -f ${log} ]] && [[ $(stat -c %a "${man}" 2>/dev/null || stat -f %Lp "${man}") == 600 ]] \
   && [[ $(stat -c %a "${log}" 2>/dev/null || stat -f %Lp "${log}") == 644 ]]; then
    ok "manifest (600) and log (644): ${man##*/}"
else
    fail "manifest and log"; ls -la "${logs}"
fi
rows=$(grep -vc '^#' "${man}")
[[ ${rows} -eq ${n_regular} ]] && ok "the manifest has ${rows} rows" \
    || fail "manifest rows ${rows}, expected ${n_regular}"
grep -qF "${run}/a/dash -- tape0=1234.txt" "${man}" && ok "odd names in the manifest" \
    || fail "odd names"
shopt -s nullglob
leftovers=("${logs}"/*.filelist "${logs}"/.[!.]*)
shopt -u nullglob
if [[ ${#leftovers[@]} -gt 0 ]]; then
    fail "a .filelist or a dot-file was left"; ls -A "${logs}"
else
    ok "no .filelist, no dot-file"
fi

# a COLD_STORAGE root as the target: emptied, kept
echo 1 > "${scratch}/answer.one"
GLADE_HSM_TTY="${scratch}/answer.one" g delete "${cold}" >/dev/null 2>&1
rc=$?
[[ ${rc} -eq 0 && -d ${cold} && -z $(ls -A "${cold}") ]] && ok "a COLD_STORAGE root is emptied and kept" \
    || fail "COLD_STORAGE root (rc ${rc})"

exit "${status}"
