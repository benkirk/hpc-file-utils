#!/usr/bin/env bash
#
# glade_hsm2 recall vs bash glade_hsm recall, anywhere (no /glade needed); the glade_hsm2
# twin of tools/glade_hsm/tests/glade_hsm_recall_test.sh. Both tools run on one scratch tree
# (GLADE_HSM_ROOTS), each into its own scratch log_dir, answers from files (GLADE_HSM_TTY).
# The requests must be functionally equivalent when processed, not byte-identical:
#   - the same set of paths in the .filelist, as the service reads it (do_requests.pl cats
#     the lists and rewrites /glade/campaign/ to /gpfs/csfs1/; order is free)
#   - the same label for a directory recall; modes 600 (list) and 644 (log); no temp files
#   - declining, or nothing offline, writes nothing
#   - bash `status` finds and prints glade_hsm2's request, also after the service has
#     marked it complete and moved it to completed/; glade_hsm2 `status` reports both
#     tools' requests
#   - -f needs no terminal; without one and without -f nothing is written
# Sparse files stand in for offline ones (the size heuristic), as in the bash test.
#
# Resident files (Phase 3): off GPFS their immutability is not known, so glade_hsm2 counts
# every resident regular file as immutable. It runs with fake_mmchattr.sh, never the real
# mmchattr: by default it "makes writable" every resident file and its list is bash's; with
# GLADE_HSM_LOCAL_IMMUTABLE=0 its list is bash's plus exactly the resident regular files.

set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=hpc_file_utils/hsm/tests/lib.sh
source "${here}/lib.sh"
umask 022

MiB=1048576
cold="${scratch}/campaign/proj/COLD_STORAGE/run1"
mkdir -p "${cold}/a/b" "${cold}/with space" "${cold}/resident"
truncate -s 200M "${cold}/off-1.dat"
truncate -s 300M "${cold}/a/b/off-2.dat"
truncate -s 150M "${cold}/with space/off 3.dat"
truncate -s 120M "${cold}/a/glob[1]*.dat"
head -c $((10 * MiB)) /dev/urandom > "${cold}/a/compressed.dat"
truncate -s 200M "${cold}/a/compressed.dat"                    # 20x: resident
: > "${cold}/empty.txt"
for i in $(seq 1 20); do echo "${i}" > "${cold}/a/small-${i}.txt"; done
ln -s off-1.dat "${cold}/link.dat"
echo x > "${cold}/resident/x.txt"
n_offline=4
if [[ $(id -u) -ne 0 ]]; then
    truncate -s 250M "${cold}/a/locked.dat"; chmod 000 "${cold}/a/locked.dat"   # listed by both
    n_offline=5
fi
echo y > "${scratch}/answer.y"
echo n > "${scratch}/answer.n"
export GLADE_HSM_MMCHATTR="${here}/fake_mmchattr.sh"


# <tool> <log_dir> <answer file> <args...>
recall()
{
    local tool=${1} logs=${2} tty=${3}
    shift 3
    mkdir -p "${logs}"
    if [[ ${tool} == bash ]]; then
        log_dir="${logs}" GLADE_HSM_TTY="${tty}" bash "${bash_tool}" recall "$@" 2>&1
    else
        FAKE_MMCHATTR_LOG="${logs}.mmchattr" log_dir="${logs}" GLADE_HSM_TTY="${tty}" \
            "${py}" -m hpc_file_utils.hsm recall "$@" 2>&1
    fi
}

# the regular files under the tree that are not in bash's list (logs-bash-dir): the resident ones
resident_files() { LC_ALL=C comm -23 <(find "${cold}" -type f | LC_ALL=C sort) <(service_view "${scratch}/logs-bash-dir"); }

# the paths the fake mmchattr was given for <log_dir> (each call: CALL, -E, ts, -i, no, paths)
cleared() { [[ -f ${1}.mmchattr ]] && awk '/^CALL$/ {n = 0; next} {if (++n > 4) print}' "${1}.mmchattr" | LC_ALL=C sort; }

# the paths of every .filelist in <log_dir>, as the service would read them
service_view() { cat "${1}"/*.filelist 2>/dev/null | sed 's|^/glade/campaign/|/gpfs/csfs1/|' | LC_ALL=C sort -u; }
count()   { find "${1}" -maxdepth 1 -name "${2}" | wc -l | tr -d ' '; }
labels()  { find "${1}" -maxdepth 1 -name '*.filelist' -exec basename {} \; \
              | sed -n 's/^recall-.*-\([0-9a-f]\{16\}\)-[0-9-]*@[0-9:]*\.filelist$/\1/p' | sort; }
mode()    { "${py}" -c 'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777)[2:])' "${1}"; }

for kind in dir file; do
    if [[ ${kind} == dir ]]; then
        targets=("${cold}")
        want=${n_offline}
    else
        # bash splits file arguments on spaces: no names with spaces here
        targets=("${cold}/off-1.dat" "${cold}/a/b/off-2.dat" "${cold}/a/compressed.dat" "${cold}/empty.txt")
        want=2
        resident="$(printf '%s\n' "${cold}/a/compressed.dat" "${cold}/empty.txt" | LC_ALL=C sort)"
    fi
    lb="${scratch}/logs-bash-${kind}" lh="${scratch}/logs-hsm2-${kind}"
    out_b="$(recall bash "${lb}" "${scratch}/answer.y" "${targets[@]}")"; rc_b=$?
    out_h="$(recall hsm2 "${lh}" "${scratch}/answer.y" "${targets[@]}")"; rc_h=$?
    vb="$(service_view "${lb}")" vh="$(service_view "${lh}")"
    [[ ${kind} == dir ]] && resident="$(resident_files)"
    if [[ ${rc_b} -eq 0 && ${rc_h} -eq 0 && -n ${vh} && ${vb} == "${vh}" \
          && $(echo "${vh}" | wc -l | tr -d ' ') -eq ${want} ]]; then
        ok "recall (${kind}): the same ${want} paths as the service reads them"
    else
        fail "recall (${kind}): exit bash ${rc_b} / glade_hsm2 ${rc_h}; lists differ or not ${want} paths"
        diff <(echo "${vb}") <(echo "${vh}") | sed 's/^/    /'
        show "${out_b}"; show "${out_h}"
    fi
    if [[ -n ${resident} && $(cleared "${lh}") == "${resident}" ]]; then
        ok "recall (${kind}): made the $(echo "${resident}" | wc -l | tr -d ' ') resident files writable (fake mmchattr)"
    else
        fail "recall (${kind}): mmchattr was not given exactly the resident files"
        diff <(echo "${resident}") <(cleared "${lh}") | sed 's/^/    /'
    fi
    if [[ ${kind} == dir ]]; then
        if [[ -n $(labels "${lh}") && $(labels "${lb}") == "$(labels "${lh}")" ]]; then
            ok "recall (dir): the same label, $(labels "${lh}")"
        else
            fail "recall (dir): labels bash '$(labels "${lb}")' glade_hsm2 '$(labels "${lh}")'"
        fi
    fi
    lists=("${lh}"/*.filelist) logs=("${lh}"/*.log)
    if [[ $(count "${lh}" '*.filelist') -eq 1 && $(count "${lh}" '*.log') -eq 1 \
          && $(count "${lh}" '.recall-*') -eq 0 && $(count "${lh}" '.immutable-*') -eq 0 \
          && $(mode "${lists[0]}") == 600 && $(mode "${logs[0]}") == 644 ]]; then
        ok "recall (${kind}): one request, list 600, log 644, no temp files"
    else
        fail "recall (${kind}): $(ls -la "${lh}")"
    fi

    ln_="${scratch}/logs-hsm2-${kind}-n"
    out="$(recall hsm2 "${ln_}" "${scratch}/answer.n" "${targets[@]}")"; rc=$?
    if [[ ${rc} -eq 0 && -z $(ls -A "${ln_}") && ! -e ${ln_}.mmchattr ]]; then
        ok "recall (${kind}): answering n writes and clears nothing"
    else
        fail "recall (${kind}): answering n: exit ${rc}, left: $(ls -A "${ln_}")"; show "${out}"
    fi
done

# GLADE_HSM_LOCAL_IMMUTABLE=0: the service gets bash's list plus exactly the resident files
lb="${scratch}/logs-bash-dir" lh="${scratch}/logs-hsm2-dir-svc"
out="$(GLADE_HSM_LOCAL_IMMUTABLE=0 recall hsm2 "${lh}" "${scratch}/answer.y" "${cold}")"; rc=$?
vb="$(service_view "${lb}")" vh="$(service_view "${lh}")"
resident="$(resident_files)"
missing="$(LC_ALL=C comm -23 <(echo "${vb}") <(echo "${vh}"))"
added="$(LC_ALL=C comm -13 <(echo "${vb}") <(echo "${vh}"))"
if [[ ${rc} -eq 0 && -z ${missing} && ${added} == "${resident}" && ! -e ${lh}.mmchattr ]]; then
    ok "recall (GLADE_HSM_LOCAL_IMMUTABLE=0): bash's list plus the $(echo "${added}" | wc -l | tr -d ' ') resident files, no mmchattr"
else
    fail "recall (GLADE_HSM_LOCAL_IMMUTABLE=0): exit ${rc}; missing from bash's: '${missing}'"
    diff <(echo "${resident}") <(echo "${added}") | sed 's/^/    /'
    show "${out}"
fi

# nothing offline: bash writes nothing; glade_hsm2 makes the resident file writable and,
# with nothing left for the service, writes nothing either
lb="${scratch}/logs-bash-resident" lh="${scratch}/logs-hsm2-resident"
recall bash "${lb}" "${scratch}/answer.y" "${cold}/resident" >/dev/null
out="$(recall hsm2 "${lh}" "${scratch}/answer.y" "${cold}/resident")"; rc=$?
if [[ ${rc} -eq 0 && -z $(ls -A "${lb}") && -z $(ls -A "${lh}") \
      && $(cleared "${lh}") == "${cold}/resident/x.txt" ]]; then
    ok "recall (no offline files): nothing written by either tool; glade_hsm2 cleared the resident file"
else
    fail "recall (no offline files): exit ${rc}; bash left '$(ls -A "${lb}")', glade_hsm2 '$(ls -A "${lh}")'"
    show "${out}"
fi

# -f needs no terminal; without one (and without -f) nothing is written
lh="${scratch}/logs-hsm2-notty"
out="$(recall hsm2 "${lh}" "${scratch}/no-such-tty" "${cold}")"; rc=$?
if [[ ${rc} -ne 0 && -z $(ls -A "${lh}") ]]; then
    ok "recall: no terminal and no -f: exit ${rc}, nothing written"
else
    fail "recall: no terminal: exit ${rc}, left '$(ls -A "${lh}")'"; show "${out}"
fi
out="$(recall hsm2 "${lh}" "${scratch}/no-such-tty" -f "${cold}")"; rc=$?
if [[ ${rc} -eq 0 && $(count "${lh}" '*.filelist') -eq 1 ]]; then
    ok "recall -f: no terminal needed"
else
    fail "recall -f: exit ${rc}"; show "${out}"
fi

# glade_hsm2 status <dir> --json: the request's state (relation 'this') in <log_dir>
hsm2_state()
{
    log_dir="${1}" "${py}" -m hpc_file_utils.hsm status --json "${cold}" 2>/dev/null | "${py}" -c '
import json, sys
recs = [r for r in json.load(sys.stdin)["results"] if r.get("type") == "dir"]
print(" ".join(q["state"] for q in recs[0]["requests"] if q["relation"] == "this"))'
}

lb="${scratch}/logs-bash-dir" lh="${scratch}/logs-hsm2-dir"
if [[ $(hsm2_state "${lb}") == queued && $(hsm2_state "${lh}") == queued ]]; then
    ok "glade_hsm2 status: bash's and its own request, both queued"
else
    fail "glade_hsm2 status: bash's '$(hsm2_state "${lb}")', its own '$(hsm2_state "${lh}")'"
fi

bash_status() { log_dir="${1}" bash "${bash_tool}" status "${cold}" 2>&1; }
if ${gnu_find}; then
    out="$(bash_status "${lh}")"
    if [[ ${out} == *"Recall status:"* && ${out} == *"initiated '${cold}' recall request"* ]]; then
        ok "bash status: finds and prints glade_hsm2's request"
    else
        fail "bash status: glade_hsm2's request not found"; show "${out}"
    fi
fi

# what the service does with it: status lines appended, then both files to completed/
log=("${lh}"/*.log) list=("${lh}"/*.filelist)
t="$(date +%F@%R:%S)"
{
    echo "${t}: status: recall in progress"
    echo "${t}: status: recall complete"
    echo "${t}: Recall file status..."
    echo "${t}: Total Files (disk/tape): ${n_offline} (${n_offline} / ${n_offline})"
} >> "${log[0]}"
mkdir "${lh}/completed"
mv "${list[0]}" "${log[0]}" "${lh}/completed/"
if [[ $(hsm2_state "${lh}") == complete ]]; then
    ok "glade_hsm2 status: its request, completed and moved, reads as complete"
else
    fail "glade_hsm2 status after completion: '$(hsm2_state "${lh}")'"
fi
if ${gnu_find}; then
    out="$(bash_status "${lh}")"
    if [[ ${out} == *"initiated '${cold}' recall request"* && ${out} == *"status: recall complete"* ]]; then
        ok "bash status: finds glade_hsm2's request in completed/"
    else
        fail "bash status: completed request not found"; show "${out}"
    fi
else
    echo "skip - bash status checks: need GNU find (-readable)"
fi

exit "${status}"
