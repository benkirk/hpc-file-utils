"""Compare bash glade_hsm's text output with glade_hsm2's --json, by numbers and states.

  parity_compare.py totals <bash.txt> <hsm2.json> [--suitability equal|report|<n_bash>:<n_hsm2>]
  parity_compare.py files  <bash.txt> <hsm2.json>
  parity_compare.py logs   <bash.txt> <hsm2.json> <dir>

Prints one 'ok'/'FAIL' line per check; exits 1 on any failure. Used by
glade_hsm2_parity_test.sh. Counts are compared exactly. Sizes are compared only to the
precision bash prints (2 decimals of the largest unit: 10 KiB at MiB scale, ~11 TiB at
PiB scale), by formatting glade_hsm2's exact byte counts the same way; below 1 KiB bash
prints bytes, which the parity test uses for an exact check.
"""

import collections
import json
import re
import sys

from hpc_file_utils.hsm.report import human_bytes

FAILED = []


def check(name, bash, hsm2):
    if bash == hsm2:
        print(f"ok   - {name}: {bash}")
    else:
        print(f"FAIL - {name}: bash {bash!r} != glade_hsm2 {hsm2!r}")
        FAILED.append(name)


def parse_bash_totals(text):
    m = re.search(r"Total Files: ([\d,]+)(?: \[(.*?)\])?\n", text)
    files = int(m.group(1).replace(",", ""))
    offline = premig = 0
    for part in (m.group(2) or "").split(", "):
        if part.endswith(" Offline"):
            offline = int(part.split()[0].replace(",", ""))
        elif "Premigrated" in part:
            premig = int(part.split()[0].replace(",", ""))
    m = re.search(r"Total Data:  (.+?) On Disk(?: \[(.+?) True Size)?", text)
    ondisk, true = m.group(1), m.group(2) or m.group(1)
    m = re.search(r"HSM Suitability: ([\d,]+) files?, (.+)", text)
    cand = (int(m.group(1).replace(",", "")), m.group(2).strip()) if m else (0, None)
    return dict(files=files, offline=offline, premigrated=premig, ondisk=ondisk, true=true,
                candidates=cand)


def dir_records(doc):
    return [r for r in doc["results"] if r.get("type") == "dir"]


def totals(bash_txt, hsm2_json, suitability="equal"):
    b = parse_bash_totals(open(bash_txt).read())
    (rec,) = dir_records(json.load(open(hsm2_json)))
    t = rec["totals"]
    check("Total Files", b["files"], t["files"])
    check("Offline", b["offline"], t["offline"])
    check("Premigrated", b["premigrated"], t["premigrated"])
    check("On Disk", b["ondisk"], human_bytes(t["ondisk_bytes"]))
    check("True Size", b["true"], human_bytes(t["true_bytes"]))
    # bash's own rule, recomputed by glade_hsm2: must match exactly
    bc = (t["bash_candidates"], human_bytes(t["bash_candidate_bytes"]) if t["bash_candidates"] else None)
    check("HSM Suitability (bash rule)", b["candidates"], bc)
    pol = t["fates"]["migrates"]["files"]
    if suitability == "report":
        print(f"info - HSM Suitability: bash rule {b['candidates'][0]:,}, policy rule {pol:,}")
    elif suitability == "equal":
        check("HSM Suitability (policy rule) == bash", b["candidates"][0], pol)
    else:
        want_b, want_h = (int(x) for x in suitability.split(":"))
        check("HSM Suitability: documented difference (bash, policy)", (want_b, want_h),
              (b["candidates"][0], pol))


def files(bash_txt, hsm2_json):
    # a file either tool could not examine compares as "error", whatever the message: bash's
    # scanner prints "Error processing file '<path>': <exc>", glade_hsm2 writes a file record
    # with an "error" and no "state"
    pat = re.compile(r"^(/.*): \[[^,\]]+, (on disk|migrated|premigrated)\]$")
    err = re.compile(r"^Error processing file '(/.*)': ")
    bash = {}
    for ln in open(bash_txt).read().splitlines():
        if (m := pat.match(ln)):
            bash[m.group(1)] = m.group(2)
        elif (m := err.match(ln)):
            bash[m.group(1)] = "error"
    doc = json.load(open(hsm2_json))
    hsm2 = {r["path"]: r.get("state", "error")
            for r in doc["results"] if r.get("type") == "file"}
    if bash == hsm2:
        counts = collections.Counter(bash.values())
        print(f"ok   - per-file (path, state) set: {len(bash)} files, "
              + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())))
    else:
        check("per-file (path, state) set",
              sorted(set(bash.items()) - set(hsm2.items())),
              sorted(set(hsm2.items()) - set(bash.items())))
    if not bash:
        print("FAIL - no per-file lines parsed from bash")
        FAILED.append("files")


def logs(bash_txt, hsm2_json, d):
    text = open(bash_txt).read()
    bash_found = f"initiated '{d}' recall request" in text and "Recall status:" in text
    (rec,) = dir_records(json.load(open(hsm2_json)))
    hsm2_found = any(r["kind"] == "recall" and r["relation"] == "this" and r["target"] == d
                     for r in rec["requests"])
    check("planted recall log found", bash_found, hsm2_found)
    check("planted recall log found (expected)", True, hsm2_found)


def main(argv):
    cmd = argv[0]
    if cmd == "totals":
        sv = "equal"
        if len(argv) > 3 and argv[3] == "--suitability":
            sv = argv[4]
        totals(argv[1], argv[2], sv)
    elif cmd == "files":
        files(argv[1], argv[2])
    elif cmd == "logs":
        logs(argv[1], argv[2], argv[3])
    else:
        sys.exit(f"unknown command {cmd}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
