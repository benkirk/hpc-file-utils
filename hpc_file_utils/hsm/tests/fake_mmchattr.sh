#!/bin/sh
# A stand-in for mmchattr in the glade_hsm2 tests (GLADE_HSM_MMCHATTR): never the real one.
# Takes what glade_hsm2 passes, `-E <ts> -i no <path>...`. Each call appends a line "CALL"
# and then one argument per line to $FAKE_MMCHATTR_LOG. The paths listed in
# $FAKE_MMCHATTR_FAIL (one per line) fail the way mmchattr reports them: a stderr line
# "<path>: Change immutable flag failed: Permission denied." and exit status 2, with the
# other paths still done.
log=${FAKE_MMCHATTR_LOG:-/dev/null}
fail=${FAKE_MMCHATTR_FAIL:-}
printf 'CALL\n' >> "${log}"
for a in "$@"; do printf '%s\n' "${a}" >> "${log}"; done
if [ "$1" != "-E" ] || [ "$3" != "-i" ] || [ "$4" != "no" ]; then
    echo "fake mmchattr: unexpected arguments: $*" >&2
    exit 1
fi
shift 4
rc=0
for p in "$@"; do
    if [ -n "${fail}" ] && [ -f "${fail}" ] && grep -qxF -- "${p}" "${fail}"; then
        echo "${p}: Change immutable flag failed: Permission denied." >&2
        rc=2
    fi
done
exit "${rc}"
