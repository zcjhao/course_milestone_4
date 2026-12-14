import re,sys
from traj import *
for k in sys.argv[1:]:
    t=load(k); s=steps(t); t0=None
    print(f"===== {k} score={RUNS[k][1]} steps={len(s)}")
    for n,x in enumerate(s,1):
        o=x['obs']; ev=[]
        m=re.search(r'routes: (\d+)/(\d+) OK \| behaviour rules: (\d+)/(\d+) OK',o)
        if m: ev.append(f"COV routes {m[1]}/{m[2]} rules {m[3]}/{m[4]}")
        for m in re.finditer(r'ledger (\d+)/108 verified, (\d+) skipped, (\d+) open',o): last=m
        if 'contract-ledger' in x['cmd'] and re.search(r'ledger (\d+)/108',o): ev.append("LEDGER "+re.findall(r'ledger (\d+/108 verified, \d+ skipped, \d+ open)',o)[-1])
        if 'Submission held back' in o: ev.append("HOLD "+re.search(r'Submission held back \((\d of \d)\) by the ([a-z ]+)',o).group(0))
        if x['gap']: ev.append("GAPNOTE "+x['gap'][:160].replace('\n',' '))
        if 'NOTES.md' in x['cmd'] and re.search(r"(cat\s*>|>>|tee|write)",x['cmd']): ev.append("notes-write")
        if x['cat']=='submit' and 'held back' not in o: ev.append("SUBMIT(ok)")
        mm=re.search(r'step (\d+) \| (\d+) of 50 min',x['mem'] or '')
        if ev: print(f"{n:4d} {('%sm'%mm[2]) if mm else '':>4} p={x['prompt']:6d} | "+" ; ".join(ev))
