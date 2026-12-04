#!/bin/bash -l
#PBS -A SCSG0001
#PBS -j oe
#PBS -r n
#PBS -l walltime=00:30:00
#PBS -l select=4:ncpus=128:mpiprocs=32:mem=235G
#PBS -q main

# the hpc-file-utils checkout is the parent of scans/ unless HFU_ROOT names another. Its
# bin/hfu-launch activates it for the walk alone (deploy/README.md, "Using the install");
# --print first, so a checkout that will not activate, or has no walkstat, ends the job here
cd "${PBS_O_WORKDIR:-.}" || exit 1
hfu_launch="${HFU_ROOT:-..}/bin/hfu-launch"
"${hfu_launch}" --print walkstat > /dev/null || exit 1
# peak_memusage (from the module) is the launcher's tool here, and starts walkstat on each
# rank from PATH, which the launcher's activation put the env's bin/ first on
module load peak-memusage

#--------------------------------------------------------------
projname="TEST"
srcdir="$(ls -d /glade/campaign/cisl/{csg,aiml,dares})"
#srcdir="/glade/campaign/cisl/csg/*/"

echo "Scanning ${srcdir}"
#--------------------------------------------------------------

sha=$(echo "${srcdir}" | md5sum | awk '{print $1}')
LOCK=${HOME}/.scan_dir.${sha}.lock

remove_lock()
{
    rm -f "${LOCK}"
}

another_instance()
{
    echo "Cannot acquire lock on ${LOCK}"
    echo "There is another instance running, exiting"
    exit 1
}

lockfile -r 5 -l 3600 "${LOCK}" || another_instance
trap remove_lock EXIT

#--------------------------------------------------------------
echo && echo "Beginning ${0} at $(date)"

#--------------------------------------------------------------
sstart=$(date +%s)
rm -f ${projname}.DONE
time \
    "${hfu_launch}" --depth 2 \
        peak_memusage \
          walkstat \
            --verbose \
            --spreadsheet summary.xlsx \
            --summary-prefix "${projname}" \
            --progress $((1*60)) \
            --dirs ${srcdir} \
            1> ${projname}.out \
            2> ${projname}.err

sstop=$(date +%s)
elapsed=$((${sstop} - ${sstart}))
cp ${projname}.out ${projname}.DONE
echo "# Done at $(date) in $(awk -v s="${elapsed}" 'BEGIN { printf "%.2f", s / 3600 }') hours" | tee -a ${projname}.DONE

remove_lock
