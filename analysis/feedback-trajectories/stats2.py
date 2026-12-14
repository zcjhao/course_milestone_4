import re, glob, os
from traj import *
from collections import Counter
print(f"{'run':6} {'score':>5} notesW notesKB  covObsKB/step ledObsKB/step  share_tool_obs%  timeouts stale  holds(mem/led/chk)  after-hold-next5")
for k in RUNS:
    t=load(k); s=steps(t)
    nw=sum(1 for x in s if 'NOTES.md' in x['cmd'] and re.search(r"(cat\s*>|>>|tee |write|open\()",x['cmd']))
    p=glob.glob(f"{JOBS}/{RUNS[k][0]}/*/artifacts/app/NOTES.md")
    nkb=os.path.getsize(p[0])/1000 if p else 0
    cov=[len(x['obs']) for x in s if x['cat']=='cov']; led=[len(x['obs']) for x in s if x['cat']=='ledger']
    tot=sum(len(x['obs']) for x in s)
    to=sum(1 for x in s if re.search(r'timed out|TimeoutExpired|exceeded.*30',x['obs'][:3000]))
    st=sum(1 for x in s if re.search(r'stale|EADDRINUSE|Address already in use',x['thought']+x['obs'][:3000]))
    holds=Counter(re.search(r'by the ([a-z ]+?)[:.]',x['obs']).group(1) for x in s if 'Submission held back' in x['obs'])
    nxt=[]
    for n,x in enumerate(s):
        if 'Submission held back' in x['obs']:
            nxt.append("".join(y['cat'][0] for y in s[n+1:n+6]))
    print(f"{k:6} {str(RUNS[k][1]):>5} {nw:6d} {nkb:7.1f}  {sum(cov)/max(1,len(cov))/1000:12.1f} {sum(led)/max(1,len(led))/1000:12.1f}  {100*(sum(cov)+sum(led))/max(1,tot):14.0f}  {to:8d} {st:5d}  {holds.get('memory system',0)}/{holds.get('contract ledger',0)}/{holds.get('submit check',0)}  {' '.join(nxt)}")
