"""Rules passed by both memory-only apps but failed by both tool+memory apps (and the reverse).

Reads the per-rule re-check logs of Milestone 3 (PASS/FAIL lines, regression suite excluded).
M = memory only, A = tool + memory, ALL3 = tool + memory + ledger.
"""
import re

RECHECKS = "/Users/jhc/Desktop/Columbia/AdvSoft/m3-work/rechecks"


def parse(name):
    res, sec = {}, None
    for line in open(f"{RECHECKS}/{name}.txt", errors="replace"):
        if line.startswith("=== "):
            sec = line[4:].strip()
            continue
        if not sec or "regression" in sec or "start.log" in sec:
            continue
        m = re.match(r"(PASS|FAIL)\s+(\S+)\s+(.*)", line)
        if m:
            res[(sec.split("/")[0], m[2])] = (m[1] == "PASS", m[3][:100])
    return res


R = {k: parse(k) for k in ["M-1", "M-2", "A-1", "A-2"]}
keys = set.intersection(*(set(v) for v in R.values()))
mem_only = sorted(k for k in keys if R["M-1"][k][0] and R["M-2"][k][0] and not R["A-1"][k][0] and not R["A-2"][k][0])
tool_only = sorted(k for k in keys if not R["M-1"][k][0] and not R["M-2"][k][0] and R["A-1"][k][0] and R["A-2"][k][0])
print(f"passed by both memory runs, failed by both tool+memory runs: {len(mem_only)}")
for k in mem_only:
    print("  ", k, R["A-1"][k][1])
print(f"passed by both tool+memory runs, failed by both memory runs: {len(tool_only)}")
for k in tool_only:
    print("  ", k, R["M-1"][k][1])
