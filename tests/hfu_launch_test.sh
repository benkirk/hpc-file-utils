#!/usr/bin/env bash
#
# bin/hfu-launch: the command line it builds for each MPI flavour and job shape, with a
# stand-in for etc/config_env.sh (HFU_LAUNCH_CONFIG) and stand-ins for mpiexec and the
# tool, so nothing is activated and nothing launches. tests/hfu_launch_mpi_test.sh runs
# the real thing.

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

# A copy of the launcher in an install of its own: the checkout this test runs in may hold
# an env per host (on GLADE it does), and the launcher then asks for NCAR_HOST.
mkdir -p "${tmp}/bin" "${tmp}/work" "${tmp}/root/bin"
cp "$(dirname "${here}")/bin/hfu-launch" "${tmp}/root/bin/hfu-launch"
launch="${tmp}/root/bin/hfu-launch"
# the stand-in mpiexec prints where it runs and its words, one per line, and exits ${STUB_STATUS}
cat > "${tmp}/bin/mpiexec" <<'STUB'
#!/bin/bash
echo "cwd=$(pwd)"
printf '<%s>\n' "$@"
exit "${STUB_STATUS:-0}"
STUB
printf '#!/bin/bash\n' > "${tmp}/bin/walkfind"
chmod +x "${tmp}/bin/mpiexec" "${tmp}/bin/walkfind"
# the stand-in config: the MPI flavour the test asks for, and the stand-ins first on PATH
cat > "${tmp}/config.sh" <<STUB
HFU_MPI_MODE="\${STUB_MODE}"
PATH="${tmp}/bin:\${PATH}"
echo "activating (this line must not reach stdout)"
STUB
export HFU_LAUNCH_CONFIG="${tmp}/config.sh"

nodefile() # <ranks per node> <nodes> : a PBS node file of that shape
{
    local n r
    for (( n = 1; n <= $2; n++ )); do
        for (( r = 1; r <= $1; r++ )); do echo "node${n}"; done
    done > "${tmp}/nodefile"
    echo "${tmp}/nodefile"
}

fails=0
tool="${tmp}/bin/walkfind"

# check <name> <expected words, blank-separated> -- <env assignments...> -- <hfu-launch arguments...>
# runs hfu-launch --print and compares its line with the expected one
check()
{
    local name=$1 want=$2 got
    shift 3
    local env=()
    while [[ $1 != -- ]]; do env+=("$1"); shift; done
    shift
    got="$(cd "${tmp}/work" && env -u NCAR_HOST -u PBS_JOBID -u PBS_NODEFILE -u HFU_LAUNCH_CORES "${env[@]}" \
           bash "${launch}" --print "$@" 2>"${tmp}/stderr")" || { echo "FAIL ${name}: exit $?: $(cat "${tmp}/stderr")"; fails=$((fails + 1)); return; }
    got="${got% }"
    if [[ ${got} == "${want}" ]]; then
        echo "ok   ${name}"
    else
        echo "FAIL ${name}"; echo "  want: ${want}"; echo "  got:  ${got}"; fails=$((fails + 1))
    fi
}

# refuse <name> <what stderr says> -- <env assignments...> -- <hfu-launch arguments...> : exit 2, nothing on stdout
refuse()
{
    local name=$1 message=$2 out rc
    shift 3
    local env=()
    while [[ $1 != -- ]]; do env+=("$1"); shift; done
    shift
    out="$(cd "${tmp}/work" && env -u NCAR_HOST -u PBS_JOBID -u PBS_NODEFILE -u HFU_LAUNCH_CORES "${env[@]}" \
           bash "${launch}" "$@" 2>"${tmp}/stderr")"
    rc=$?
    if [[ ${rc} -eq 2 && -z ${out} ]] && grep -q -F -e "${message}" "${tmp}/stderr"; then
        echo "ok   ${name}"
    else
        echo "FAIL ${name}: exit ${rc}, stdout '${out}', stderr: $(cat "${tmp}/stderr")"; fails=$((fails + 1))
    fi
}

pals="mpiexec --no-transfer"
# NCPUS=1 is what a job on derecho has (the chunk's ompthreads): the depth must not come from it
host=(STUB_MODE=host NCAR_HOST=derecho PBS_JOBID=1.x NCPUS=1 OMP_NUM_THREADS=1 HFU_LAUNCH_CORES=128)

# cray-mpich under PALS: the depth follows the job's shape, at most 4
check "host: 32 ranks a node"   "${pals} --cpu-bind depth --depth 4 ${tool} --dirs /x" -- "${host[@]}" "PBS_NODEFILE=$(nodefile 32 2)" -- walkfind --dirs /x
check "host: 64 ranks a node"   "${pals} --cpu-bind depth --depth 2 ${tool}"           -- "${host[@]}" "PBS_NODEFILE=$(nodefile 64 1)" -- walkfind
check "host: 128 ranks a node"  "${pals} --cpu-bind depth --depth 1 ${tool}"           -- "${host[@]}" "PBS_NODEFILE=$(nodefile 128 1)" -- walkfind
check "host: 8 ranks a node"    "${pals} --cpu-bind depth --depth 4 ${tool}"           -- "${host[@]}" "PBS_NODEFILE=$(nodefile 8 1)" -- walkfind
check "host: --depth"           "${pals} --cpu-bind depth --depth 2 ${tool}"           -- "${host[@]}" "PBS_NODEFILE=$(nodefile 32 1)" -- --depth 2 walkfind
check "host: --bind none"       "${pals} --cpu-bind none ${tool}"                      -- "${host[@]}" -- --bind none walkfind
check "host: --np and --mpi"    "${pals} --cpu-bind depth --depth 1 -n 3 --line-buffer -l ${tool}" -- "${host[@]}" "PBS_NODEFILE=$(nodefile 128 1)" -- --np 3 --mpi "--line-buffer -l" walkfind
check "host: --print outside a job" "${pals} --cpu-bind depth --depth 3 ${tool}"       -- STUB_MODE=host NCAR_HOST=derecho -- --depth 3 walkfind

# the host MPI anywhere else has another launcher: PALS's words are not handed to it
refuse "host: not on casper"     "the only host launcher hfu-launch knows is derecho's" -- STUB_MODE=host NCAR_HOST=casper PBS_JOBID=1.x -- --print walkfind
refuse "host: not on a host without a name" "a host NCAR_HOST does not name"            -- STUB_MODE=host PBS_JOBID=1.x -- walkfind

# without HFU_LAUNCH_CORES the cores are counted here: whatever this machine has, a depth
# from 1 to 4 comes out, and one rank a node with OMP_NUM_THREADS=1 is never held to 1 by it
got="$(cd "${tmp}/work" && env -u HFU_LAUNCH_CORES NCAR_HOST=derecho STUB_MODE=host OMP_NUM_THREADS=1 NCPUS=1 \
       "PBS_NODEFILE=$(nodefile 1 1)" bash "${launch}" --print walkfind 2>/dev/null)"
cores="$(env -u OMP_NUM_THREADS -u OMP_THREAD_LIMIT nproc 2>/dev/null || getconf _NPROCESSORS_ONLN)"
if [[ ${got} =~ ^"${pals} --cpu-bind depth --depth "([1-4])" " ]] && { (( cores < 4 )) || [[ ${BASH_REMATCH[1]} -ge 2 ]]; }; then
    echo "ok   host: the cores are counted, not read from NCPUS (depth ${BASH_REMATCH[1]} of ${cores} CPUs here)"
else
    echo "FAIL host: counting the cores: ${got}"; fails=$((fails + 1))
fi

# conda-forge Open MPI: -x PATH, the job's hosts, and no binding unless a depth is asked for
nf="$(nodefile 16 2)"
check "conda: in a job"         "mpiexec -x PATH --hostfile ${nf} --bind-to none ${tool} --dirs /x"   -- STUB_MODE=conda "PBS_NODEFILE=${nf}" NCAR_HOST=casper -- walkfind --dirs /x
check "conda: no job"           "mpiexec -x PATH --bind-to none ${tool}"                              -- STUB_MODE=conda -- walkfind
check "conda: --depth"          "mpiexec -x PATH --map-by slot:PE=2 --bind-to core ${tool}" -- STUB_MODE=conda -- --depth 2 walkfind
# ... on one node only: on a second one Open MPI could not bind the ranks (a casper job)
refuse "conda: --depth on two nodes" "--depth with Open MPI in a job of more than one node" -- STUB_MODE=conda "PBS_NODEFILE=${nf}" NCAR_HOST=casper -- --print --depth 2 walkfind
nf="$(nodefile 4 1)"
check "conda: --depth on one node" "mpiexec -x PATH --hostfile ${nf} --map-by slot:PE=2 --bind-to core ${tool}" -- STUB_MODE=conda "PBS_NODEFILE=${nf}" NCAR_HOST=casper -- --depth 2 walkfind
check "conda: --bind none"      "mpiexec -x PATH --bind-to none ${tool}"               -- STUB_MODE=conda -- --bind none walkfind
check "conda: --np and --mpi"   "mpiexec -x PATH --bind-to none -n 3 --oversubscribe ${tool}"         -- STUB_MODE=conda -- --np 3 --mpi --oversubscribe walkfind
check "the tool's own options are its own" "mpiexec -x PATH --bind-to none ${tool} --print --depth 9 -h" -- STUB_MODE=conda -- walkfind --print --depth 9 -h

# refusals: exit 2 and nothing launched
refuse "host: outside a PBS job"  "only inside a PBS job"      -- STUB_MODE=host NCAR_HOST=derecho -- walkfind
refuse "no tool"                  "which tool?"                -- STUB_MODE=conda --
refuse "not a tool of the env"    "no walknothing in"          -- STUB_MODE=conda -- walknothing
refuse "a path is not a tool"     "is not the name of a tool"  -- STUB_MODE=conda -- /bin/ls
refuse "an unknown option"        "unknown option --frobnicate" -- STUB_MODE=conda -- --frobnicate walkfind
refuse "--depth 0"                "is not a number of CPUs"    -- STUB_MODE=conda -- --depth 0 walkfind
refuse "--depth with --bind none" "exclude each other"         -- STUB_MODE=conda -- --depth 2 --bind none walkfind
refuse "--bind something"         "--bind takes 'none'"        -- STUB_MODE=conda -- --bind core walkfind
refuse "--mpi with a quote"       "split on blanks"            -- STUB_MODE=conda -- --mpi "-x 'A B'" walkfind
refuse "an unknown MPI flavour"   "expected host or conda"     -- STUB_MODE=other -- walkfind

# an install with an env per host needs NCAR_HOST: a guess would activate the wrong one
mkdir -p "${tmp}/install/bin" "${tmp}/install/conda-env-derecho"
cp "${launch}" "${tmp}/install/bin/hfu-launch"
out="$(env -u NCAR_HOST STUB_MODE=conda bash "${tmp}/install/bin/hfu-launch" walkfind 2>&1)"
if [[ $? -eq 2 && ${out} == *"NCAR_HOST is not set"* ]]; then
    echo "ok   an install with an env per host needs NCAR_HOST"
else
    echo "FAIL NCAR_HOST: ${out}"; fails=$((fails + 1))
fi

# a real run through the stand-in mpiexec: every word reaches it whole, in the caller's
# directory, the config's chatter stays off stdout, and the launcher's status is mpiexec's
out="$(cd "${tmp}/work" && env -u PBS_NODEFILE STUB_MODE=conda STUB_STATUS=7 bash "${launch}" walkfind --name '*.nc' --dirs "/a b" 2>/dev/null)"
rc=$?
want="cwd=$(cd "${tmp}/work" && pwd)
<-x>
<PATH>
<--bind-to>
<none>
<${tool}>
<--name>
<*.nc>
<--dirs>
</a b>"
if [[ ${rc} -eq 7 && ${out} == "${want}" ]]; then
    echo "ok   words whole, the caller's directory, mpiexec's status"
else
    echo "FAIL the real run: exit ${rc}"; echo "${out}"; fails=$((fails + 1))
fi

out="$(bash "${launch}" --help)"
if [[ ${out} == *"--depth N"* && ${out} == *"HFU_LAUNCH_CONFIG"* && ${out} != *"usage()"* ]]; then
    echo "ok   --help is the header"
else
    echo "FAIL --help"; fails=$((fails + 1))
fi

[[ ${fails} -eq 0 ]] || { echo "${fails} failed"; exit 1; }
echo "all passed"
