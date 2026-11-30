#!/bin/sh
# A stand-in for mmlssnapshot in the glade_hsm2 tests (GLADE_HSM_MMLSSNAPSHOT): never the
# real one. Takes `<fs>`. $FAKE_MMLSSNAPSHOT_MODE says what it reports:
#   none (or unset)  "No snapshots in file system <fs>", exit 0, as on GLADE today
#   snapshot         a snapshot listing, exit 0
#   fail             an error, exit 1
#   after:N          none for the first N calls, then a snapshot (counted in
#                    $FAKE_MMLSSNAPSHOT_COUNT, a file)
fs=${1:?file system}
mode=${FAKE_MMLSSNAPSHOT_MODE:-none}
case ${mode} in
after:*)
    count_file=${FAKE_MMLSSNAPSHOT_COUNT:?}
    n=$(cat "${count_file}" 2>/dev/null || echo 0)
    n=$((n + 1))
    echo "${n}" > "${count_file}"
    if [ "${n}" -le "${mode#after:}" ]; then mode=none; else mode=snapshot; fi
    ;;
esac
case ${mode} in
none) echo "No snapshots in file system ${fs}" ;;
snapshot)
    echo "Snapshots in file system ${fs}:"
    echo "Directory                SnapId    Status  Created                   Fileset"
    echo "reconcile-tmp            12        Valid   Sun Nov 29 21:00:00 2026"
    ;;
*)  echo "mmlssnapshot: File system ${fs} is not known to the GPFS cluster." >&2
    echo "mmlssnapshot: Command failed. Examine previous error messages to determine cause." >&2
    exit 1 ;;
esac
