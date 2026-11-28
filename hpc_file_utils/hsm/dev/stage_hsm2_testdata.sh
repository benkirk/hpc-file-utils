#!/usr/bin/env bash
#
# Stage a glade_hsm2 test area on campaign storage, once, as its owner.
#
#   stage_hsm2_testdata.sh <root>      e.g. /glade/campaign/<lab>/<group>/<user>/hsm2_test
#
# The HSM service's weekly migration then turns the contents into a mix of states
# (offline, staying on disk, immutable), which later phases test against. The layout
# and each file's expected fate are written to <root>/MANIFEST.
#
# Everything under COLD_STORAGE* is made immutable by the weekly policy (once 10 minutes
# old), so the tree is written in one pass and never edited afterwards. Refuses an
# existing <root>. Writes about 3 GiB.

set -euo pipefail

[[ ${#} -eq 1 ]] || { echo "usage: ${0##*/} <root>" >&2; exit 2; }
root=${1}
[[ ${root} == /* ]] || { echo "${root}: an absolute path is required" >&2; exit 2; }
[[ -e ${root} ]] && { echo "${root} exists; refusing to touch it" >&2; exit 1; }
[[ -d $(dirname "${root}") ]] || { echo "$(dirname "${root}"): no such directory" >&2; exit 1; }

umask 027
MiB=$((1024 * 1024))

# rand <path> <MiB>: incompressible data
rand() { head -c $(( ${2} * MiB )) /dev/urandom > "${1}"; }

manifest=()
note() { manifest+=("$(printf '%-58s %s' "${1#"${root}"/}" "${2}")"); }

cold=${root}/COLD_STORAGE
single=${root}/COLD_STORAGE_SINGLE_COPY
out=${root}/outside
mkdir -p "${root}"
mkdir "${cold}" "${single}" "${out}"

cat > "${root}/README" <<EOF
glade_hsm2 test area (hpc-file-utils, hpc_file_utils/hsm/dev/stage_hsm2_testdata.sh).
Staged $(date +%F) by ${USER}. Do not move or edit: the weekly HSM migration ages the
COLD_STORAGE* contents into the states listed in MANIFEST.
EOF

mkdir "${cold}/large"
for i in 1 2 3 4 5 6 7 8; do
    rand "${cold}/large/large-${i}.dat" 128
    note "${cold}/large/large-${i}.dat" "128 MiB: migrates (offline after the weekly run)"
done

mkdir "${cold}/small_tree"
for d in $(seq -w 1 50); do
    mkdir "${cold}/small_tree/d${d}"
    for f in $(seq -w 1 100); do
        echo "${d}/${f} $(date +%s%N)" > "${cold}/small_tree/d${d}/f${f}.txt"
    done
done
note "${cold}/small_tree/d*/f*.txt" "5,000 tiny files: stay on disk, become immutable"

mkdir "${cold}/edge"
for m in 99 100 101; do
    rand "${cold}/edge/edge-${m}MiB.dat" "${m}"
done
note "${cold}/edge/edge-99MiB.dat" "stays (allocated <= 100 MiB)"
note "${cold}/edge/edge-100MiB.dat" "boundary: stays unless allocation rounds up"
note "${cold}/edge/edge-101MiB.dat" "migrates (allocated > 100 MiB)"

mkdir "${cold}/hardlink"
rand "${cold}/hardlink/big.dat" 256
ln "${cold}/hardlink/big.dat" "${cold}/hardlink/big.link"
note "${cold}/hardlink/big.dat (+ big.link)" "256 MiB, nlink 2: stays on disk"

mkdir "${cold}/sparse"
truncate -s 200M "${cold}/sparse/sparse-200MiB.dat"
note "${cold}/sparse/sparse-200MiB.dat" "200 MiB, no blocks: stays (the heuristic calls it offline)"

rand "${cold}/name with spaces [1]*.dat" 128
note "${cold}/name with spaces [1]*.dat" "128 MiB, odd name: migrates"

for i in 1 2; do
    rand "${single}/single-${i}.dat" 128
    note "${single}/single-${i}.dat" "128 MiB: migrates, single tape copy"
done

rand "${out}/large.dat" 128
rand "${out}/linked.dat" 128
ln "${out}/linked.dat" "${out}/linked.link"
truncate -s 200M "${out}/sparse.dat"
mkdir -p "${out}/tree/a/b"
for f in $(seq 1 20); do echo "${f}" > "${out}/tree/a/b/f${f}.txt"; done
note "${out}/*" "outside COLD_STORAGE: inspect samples, never migrated"

printf '%s\n' "# staged $(date +%F@%T) by ${USER}" "${manifest[@]}" > "${root}/MANIFEST"
cat "${root}/MANIFEST"
du -sh --apparent-size "${root}" 2>/dev/null || du -sh "${root}"
