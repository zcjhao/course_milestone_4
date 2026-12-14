import json, re, sys, glob, os

JOBS = "/Users/jhc/Desktop/Columbia/AdvSoft/M3-UI-FIX/tasks/slack-clone-course/jobs"
RUNS = {
    "mem1": ("2026-11-22__16-09-31", 145), "mem2": ("2026-11-22__16-07-36", 156),
    "tm1": ("2026-11-22__16-28-38", 146), "tm2": ("2026-11-22__15-51-50", 134),
    "all1": ("2026-11-29__13-57-15", 152), "all2": ("2026-11-29__14-43-42", 99),
    "ml1": ("2026-12-03__19-31-29", 101), "ml2": ("2026-12-03__19-33-29", 91),
    "led1": ("2026-11-29__13-49-11", 142), "led2": ("2026-11-29__14-27-03", 116),
    "tool1": ("2026-11-22__15-57-21", 95), "tool2": ("2026-11-22__16-30-41", 28),
    "tmui1": ("2026-12-03__18-51-45", None), "tmui2": ("2026-12-03__18-53-00", None),
    "fin1": ("2026-12-03__21-48-20", 156), "fin2": ("2026-12-03__21-50-27", 165),
    "base1": ("2026-11-22__15-49-41", 54), "base2": ("2026-11-22__16-45-02", 70),
}

def load(key):
    d = RUNS[key][0]
    p = glob.glob(f"{JOBS}/{d}/*/agent/mini-swe-agent.trajectory.json")[0]
    return json.load(open(p))

def cmd_of(a):
    acts = (a.get("extra") or {}).get("actions") or []
    if acts:
        return acts[0].get("command", "")
    m = re.findall(r"```mswea_bash_command\n(.*?)\n```", a["content"] or "", re.S)
    return m[0] if m else ""

def cat(c):
    if "COMPLETE_TASK_AND_SUBMIT" in c: return "submit"
    if "api-coverage" in c: return "cov"
    if "contract-ledger" in c: return "ledger"
    if re.search(r"NOTES\.md", c) and re.search(r"(cat\s*>|>>|tee|write|open\()", c): return "notes"
    if re.search(r"(cat\s*>|<<'?PY|python3 - <<|sed -i|apply|open\(.*'w'\))", c) and "curl" not in c[:200]: return "edit"
    if re.search(r"(curl|websocat|nc |wscat|requests\.|urllib|socket)", c): return "test"
    if re.search(r"(start\.sh|pkill|kill |nohup)", c): return "restart"
    return "other"

def steps(t):
    out = []
    msgs = t["messages"]
    for i, m in enumerate(msgs):
        if m["role"] != "assistant": continue
        u = ((m.get("extra") or {}).get("response") or {}).get("usage") or {}
        obs = msgs[i + 1]["content"] if i + 1 < len(msgs) and isinstance(msgs[i + 1].get("content"), str) else ""
        oex = (msgs[i + 1].get("extra") or {}) if i + 1 < len(msgs) else {}
        c = cmd_of(m)
        out.append(dict(i=i, prompt=u.get("prompt_tokens", 0), compl=u.get("completion_tokens", 0),
                        cmd=c, cat=cat(c), thought=(m["content"] or "").split("```")[0], obs=obs,
                        ts=oex.get("timestamp"), mem=oex.get("memory_block", ""), gap=oex.get("ledger_gap_note", "")))
    return out

if __name__ == "__main__":
    from collections import Counter
    print(f"{'run':6} {'score':>5} {'steps':>5} {'cost':>5} {'sumPrompt(M)':>12} {'maxPrompt':>9} {'medPrompt':>9}  categories")
    for k in RUNS:
        t = load(k); s = steps(t)
        ps = sorted(x["prompt"] for x in s)
        c = Counter(x["cat"] for x in s)
        print(f"{k:6} {str(RUNS[k][1]):>5} {len(s):5d} {t['info']['model_stats']['instance_cost']:5.2f} {sum(ps)/1e6:12.2f} {max(ps):9d} {ps[len(ps)//2]:9d}  " +
              " ".join(f"{a}={c[a]}" for a in ["edit", "test", "cov", "ledger", "notes", "restart", "submit", "other"]))
