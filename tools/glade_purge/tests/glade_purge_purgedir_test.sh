#!/usr/bin/env bash
#
# glade_purge's purge-directory search and its stash and --clean paths, anywhere:
# no /glade needed. A fake mmlsattr (MMLSATTR) names the fileset of each path,
# and FAKE_ROOT bounds each case: everything above it is another fileset, so the
# search stops there, as it would at a GLADE fileset junction.
#   - names with spaces and symlinks to directories remove only what was named
#   - a nested fileset gets its own .PURGE, and "fileset" in a path changes nothing
#   - refusals (unwritable parent, junction, .PURGE itself) come before anything moves
#   - a new .PURGE is as shared as the directory it is made in
#   - --where changes nothing; --clean finishes without lfs and reports leftovers

set -uo pipefail
tool="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/glade_purge"

for cmd in flock perl realpath; do
    command -v "${cmd}" >/dev/null 2>&1 || { echo "SKIP: ${cmd} not found"; exit 77; }
done
stat --format=%s / >/dev/null 2>&1 || { echo "SKIP: needs GNU stat"; exit 77; }
[[ 0 -ne "$(id -u)" ]] || { echo "SKIP: root can write anywhere, so the refusals cannot be tested"; exit 77; }

scratch="$(mktemp -d)"
trap 'chmod -R u+w "${scratch}" 2>/dev/null; rm -rf "${scratch}"' EXIT
scratch="$(realpath "${scratch}")"
export HOME="${scratch}/home" MMLSATTR="${scratch}/bin/mmlsattr"
mkdir -p "${HOME}" "${scratch}/bin"

# 'mmlsattr -L <path>': fileset "nested" under ${FAKE_ROOT}/top/nested, "root"
# elsewhere under ${FAKE_ROOT}, "outside" above it. Like the real one, it prints
# a 'file name:' line, which the old grep for "fileset" also matched.
cat > "${MMLSATTR}" <<'EOF'
#!/usr/bin/env bash
p="${2}"
case "${p}" in
    "${FAKE_ROOT}/top/nested"|"${FAKE_ROOT}/top/nested/"*) fs=nested ;;
    "${FAKE_ROOT}"|"${FAKE_ROOT}/"*) fs=root ;;
    *) fs=outside ;;
esac
printf 'file name:            %s\nmetadata replication: 1 max 2\n' "${p}"
printf 'storage pool name:    system\nfileset name:         %s\n' "${fs}"
EOF
chmod +x "${MMLSATTR}"

status=0
ok()   { echo "ok   - $*"; }
fail() { echo "FAIL - $*"; status=1; }

# run <case root> <glade_purge args...>: sets out and rc
run()
{
    local root=${1}; shift
    out="$(FAKE_ROOT="${root}" bash "${tool}" "$@" 2>&1)"; rc=$?
}

# one directory per case, each its own FAKE_ROOT
new_case()
{
    local root="${scratch}/${1}"
    mkdir -p "${root}"
    echo "${root}"
}

#----------------------------------------------------------------------------
c=$(new_case spaces)
mkdir -p "${c}/w/a b" "${c}/w/a" "${c}/w/b"
touch "${c}/w/f g" "${c}/w/f" "${c}/w/g"
run "${c}" -q -f "${c}/w/a b" "${c}/w/f g"
if [[ ${rc} -eq 0 && ! -e "${c}/w/a b" && ! -e "${c}/w/f g" \
        && -d "${c}/w/a" && -d "${c}/w/b" && -f "${c}/w/f" && -f "${c}/w/g" ]]; then
    ok "a name with a space removes only itself"
else
    fail "a name with a space (rc ${rc}): ${out}"; ls -A "${c}/w"
fi
stashed=("${c}"/.PURGE/*/"a b")
[[ -d ${stashed[0]} ]] && ok "the directory with a space is stashed whole" \
    || fail "no stashed 'a b' under ${c}/.PURGE"

#----------------------------------------------------------------------------
c=$(new_case symlink)
mkdir -p "${c}/target/keep" "${c}/w"
ln -s ../target "${c}/w/link"
run "${c}" -q -f "${c}/w/link"
if [[ ${rc} -eq 0 && ! -L "${c}/w/link" && -d "${c}/target/keep" && ! -e "${c}/.PURGE" ]]; then
    ok "a symlink to a directory removes the link, not its target"
else
    fail "symlink to a directory (rc ${rc}): ${out}"
fi

#----------------------------------------------------------------------------
run "${scratch}" --prompt --help
[[ ${rc} -eq 0 && ${out} == *"usage: glade_purge"* ]] && ok "--prompt is accepted" \
    || fail "--prompt --help: exit ${rc}: ${out}"

#----------------------------------------------------------------------------
c=$(new_case filesets)
mkdir -p "${c}/top/nested/fileset_x/y" "${c}/top/other/fileset_z"
run "${c}" --where "${c}/top/nested/fileset_x/y" "${c}/top/other/fileset_z"
if [[ ${rc} -eq 0 && ${out} == *"${c}/top/nested/fileset_x/y -> ${c}/top/nested/.PURGE (new;"* \
        && ${out} == *"${c}/top/other/fileset_z -> ${c}/.PURGE (new;"* ]]; then
    ok "--where: a nested fileset uses its own .PURGE, the rest the topmost writable directory"
else
    fail "--where over two filesets (rc ${rc}): ${out}"
fi
[[ ! -e "${c}/.PURGE" && ! -e "${c}/top/nested/.PURGE" ]] && ok "--where creates nothing" \
    || fail "--where created a .PURGE"
run "${c}" -q -f "${c}/top/nested/fileset_x/y"
stashed=("${c}"/top/nested/.PURGE/*/y)
[[ ${rc} -eq 0 && -d ${stashed[0]} && ! -e "${c}/.PURGE" ]] \
    && ok "a directory on a nested fileset is stashed on that fileset" \
    || fail "nested fileset stash (rc ${rc}): ${out}"

run "${c}" -q -f "${c}/top/nested"
[[ ${rc} -ne 0 && ${out} == *"fileset junction"* && -d "${c}/top/nested" ]] \
    && ok "a fileset junction is refused" || fail "junction (rc ${rc}): ${out}"

run "${c}" -q -f "${c}/top/nested/.PURGE"
[[ ${rc} -ne 0 && ${out} == *".PURGE directory"* ]] && ok "a .PURGE itself is refused" \
    || fail ".PURGE itself (rc ${rc}): ${out}"
run "${c}" -q -f "${stashed[0]}"
[[ ${rc} -ne 0 && -d ${stashed[0]} ]] && ok "an item inside a .PURGE is refused" \
    || fail "inside .PURGE (rc ${rc}): ${out}"

# refusals come before the prompt: nothing earlier in the list is touched
mkdir -p "${c}/top/f2"; touch "${c}/top/f1"
run "${c}" -q -f "${c}/top/f1" "${c}/top/f2" "${c}/top/nested"
[[ ${rc} -ne 0 && -e "${c}/top/f1" && -d "${c}/top/f2" ]] \
    && ok "one refusal leaves every item in place" \
    || fail "refusal partway through the list (rc ${rc}): ${out}"

#----------------------------------------------------------------------------
c=$(new_case topmost)
mkdir -p "${c}/proj/data"
chmod 555 "${c}"
run "${c}" -q -f "${c}/proj"
[[ ${rc} -ne 0 && ${out} == *"is not writable"* && -d "${c}/proj/data" && ! -e "${c}/proj/.PURGE" ]] \
    && ok "the topmost writable directory itself is refused, and gets no .PURGE inside it" \
    || fail "topmost writable directory (rc ${rc}): ${out}"
chmod 755 "${c}"

c=$(new_case unwritable-parent)
mkdir -p "${c}/ro/item"
chmod 555 "${c}/ro"
run "${c}" -q -f "${c}/ro/item"
[[ ${rc} -ne 0 && -d "${c}/ro/item" && ! -e "${c}/.PURGE" ]] \
    && ok "an unwritable parent is refused before any .PURGE is made" \
    || fail "unwritable parent (rc ${rc}): ${out}"
chmod 755 "${c}/ro"

# an existing .PURGE that is unusable is refused before the prompt, and by --where
for kind in symlink unwritable; do
    c=$(new_case "purge-${kind}")
    mkdir -p "${c}/d1"; touch "${c}/f1"
    case ${kind} in
        symlink)    mkdir "${c}/elsewhere"; ln -s elsewhere "${c}/.PURGE" ;;
        unwritable) mkdir "${c}/.PURGE"; chmod 555 "${c}/.PURGE" ;;
    esac
    run "${c}" -q -f "${c}/f1" "${c}/d1"
    [[ ${rc} -ne 0 && -e "${c}/f1" && -d "${c}/d1" ]] \
        && ok "a .PURGE that is a ${kind/unwritable/read-only directory} is refused before anything is removed" \
        || fail "${kind} .PURGE (rc ${rc}): ${out}"
    run "${c}" --where "${c}/d1"
    [[ ${rc} -ne 0 ]] && ok "--where refuses a .PURGE that is a ${kind/unwritable/read-only directory}" \
        || fail "--where with a ${kind} .PURGE (rc ${rc}): ${out}"
    # this test's own .PURGE, not one glade_purge made: --clean below must not see it
    chmod 755 "${c}/.PURGE" 2>/dev/null; rm -rf "${c:?}/.PURGE"
done

#----------------------------------------------------------------------------
for mode in 755 2775 777; do
    c=$(new_case "mode-${mode}")
    mkdir -p "${c}/x"
    chmod "${mode}" "${c}"
    run "${c}" -q -f "${c}/x"
    got=$(stat -c %A "${c}/.PURGE" 2>/dev/null)
    case ${mode} in
        755)  want=drwxr-xr-x ;;
        2775) want=drwxrwsr-t ;;
        777)  want=drwxrwsrwt ;;
    esac
    [[ ${rc} -eq 0 && ${got} == "${want}" ]] \
        && ok "a ${mode} directory gets a ${want} .PURGE" \
        || fail "mode ${mode}: got '${got}', want ${want} (rc ${rc}): ${out}"
done

# a shared .PURGE takes the group of the directory above, which is not setgid
# here, so mkdir alone would give it our primary group
other_group=$(id -G | tr ' ' '\n' | grep -vx "$(id -g)" | head -n 1)
if [[ -n ${other_group} ]]; then
    c=$(new_case group)
    mkdir -p "${c}/x"
    chgrp "${other_group}" "${c}"; chmod 775 "${c}"
    run "${c}" -q -f "${c}/x"
    got=$(stat -c %g "${c}/.PURGE" 2>/dev/null)
    [[ ${rc} -eq 0 && ${got} == "${other_group}" ]] \
        && ok "a shared .PURGE takes the group of the directory it is made in" \
        || fail "group of a shared .PURGE: got '${got}', want ${other_group} (rc ${rc}): ${out}"
else
    echo "ok   - (not checked: the group of a shared .PURGE needs a secondary group)"
fi

#----------------------------------------------------------------------------
run "${scratch}" --clean -q -f
left=$(find "${scratch}" -name .PURGE | wc -l)
[[ ${rc} -eq 0 && ${left} -eq 0 ]] \
    && ok "--clean without lfs removes every stash and the empty .PURGE directories" \
    || fail "--clean (rc ${rc}, ${left} .PURGE left): ${out}"

# more directories than one rmdir batch (10,000): the folder pass alone removes
# them, in order. Parallel batches left parents behind for rm -rf.
c=$(new_case big)
mkdir -p "${scratch}/home-big"
( cd "${c}" && for a in $(seq 1 120); do for b in $(seq 1 100); do
      printf 't/a%s/b%s\0' "${a}" "${b}"; done; done | xargs -0 mkdir -p )
HOME="${scratch}/home-big" run "${c}" -q -f "${c}/t"
HOME="${scratch}/home-big" run "${c}" --clean -f
if [[ ${rc} -eq 0 && ${out} != *"rm -rf"* && ! -e "${c}/.PURGE" ]]; then
    ok "a stash of 12,121 directories goes without the rm -rf pass"
else
    fail "big stash (rc ${rc}): ${out:0:300}"
fi

c=$(new_case leftover)
mkdir -p "${c}/k/ro"; touch "${c}/k/ro/f"
run "${c}" -q -f "${c}/k"
stuck=("${c}"/.PURGE/*/k/ro)
chmod 555 "${stuck[0]}"
run "${c}" --clean -q -f
[[ ${rc} -ne 0 && ${out} == *"could not remove all of"* && -d "${c}/.PURGE" ]] \
    && ok "--clean reports what it could not remove, and exits 1" \
    || fail "--clean with a leftover (rc ${rc}): ${out}"
chmod 755 "${stuck[0]}"
run "${c}" --clean -q -f
[[ ${rc} -eq 0 && ! -e "${c}/.PURGE" ]] && ok "a later --clean finishes the job" \
    || fail "second --clean (rc ${rc}): ${out}"

exit "${status}"
