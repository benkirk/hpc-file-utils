#!/bin/bash -l
#PBS -A <project_code>
#PBS -j oe
#PBS -m n
#PBS -r y
#PBS -l walltime=12:00:00
#PBS -l select=1:ncpus=128:mpiprocs=32:mem=235G

# the hpc-file-utils checkout is the parent of scans/ unless HFU_ROOT names another. Its
# bin/hfu-launch activates it for the walk alone (deploy/README.md, "Using the install");
# --print first, so a checkout that will not activate, or has no walkstat, ends the job here
cd "${PBS_O_WORKDIR:-.}" || exit 1
hfu_launch="${HFU_ROOT:-..}/bin/hfu-launch"
"${hfu_launch}" --print walkstat > /dev/null || exit 1
# SCAN_SET (from submit_scan_array.sh's -v) picks the main or the large filesets
. scan_dirs.cfg || exit 1

#--------------------------------------------------------------
projname="${projnames[${PBS_ARRAY_INDEX}]}"
srcdir="${srcdirs[${PBS_ARRAY_INDEX}]}"
srcdir="$(realpath ${srcdir})" # <-- clean up any /foo//bar type paths to /foo/bar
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
        walkstat \
        --verbose \
        --summary-prefix "${projname}" \
        --progress $((10*60)) \
        --dirs ${srcdir}/*/ \
        1> ${projname}.out \
        2> ${projname}.err

#         --spreadsheet summary.xlsx \

sstop=$(date +%s)
elapsed=$((${sstop} - ${sstart}))
mv -f ${projname}.out ${projname}.DONE
echo "# Done at $(date) in $(awk -v s="${elapsed}" 'BEGIN { printf "%.2f", s / 3600 }') hours" | tee -a ${projname}.DONE

if [ -w "${srcdir}/.usage" ]; then
    destfile=${srcdir}/.usage/summary.txt

    echo "Copying out results to ${destfile} ..."

    rm -f ${destfile}
    cp summary-${projname} ${destfile}
    mkdir -p "${srcdir}/.usage/users/"
    rsync -axv --force --delete ./userlists/${projname}/ ${srcdir}/.usage/users/
fi

remove_lock
