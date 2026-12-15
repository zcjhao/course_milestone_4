import asyncio,sqlite3,re,os
from datetime import datetime,timezone
DB='/app/huddle.db'
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
class Client:
 def __init__(self,r,w): self.r=r; self.w=w; self.nick=None; self.uid=None; self.channels=set()
 async def send(self,s):
  try:
   self.w.write((s+'\r\n').encode()); await self.w.drain()
  except (ConnectionResetError,BrokenPipeError): raise
async def handle(r,w):
 c=Client(r,w); clients.add(c)
 try:
  async for raw in r:
   line=raw.decode(errors='ignore').strip(); parts=line.split(' ',2); cmd=parts[0].upper() if parts else ''
   if cmd=='PASS':
    tok=parts[1] if len(parts)>1 else ''; x=db.execute('SELECT user_id FROM tokens WHERE token=?',(tok,)).fetchone()
    if not x: await c.send(':irc 464 * :Password incorrect'); continue
    c.uid=x[0]
   elif cmd=='NICK':
    n=parts[1] if len(parts)>1 else ''
    if any(x.nick==n for x in clients if x is not c): await c.send(':irc 433 * '+n+' :Nickname in use')
    else: c.nick=n
   elif cmd=='USER' and c.uid and c.nick:
    await c.send(':irc 001 '+c.nick+' :Welcome'); await c.send(':irc 002 '+c.nick+' :Huddle'); await c.send(':irc 003 '+c.nick+' :Local'); await c.send(':irc 004 '+c.nick+' huddle 1.0'); await c.send(':irc 005 '+c.nick+' CHANTYPES=# :are supported'); await c.send(':irc 422 '+c.nick+' :MOTD File is missing')
   elif cmd=='PING': await c.send(':'+(' '.join(parts[1:]) if len(parts)>1 else 'ping')+' PONG')
   elif cmd=='JOIN' and c.uid:
    name=parts[1].lstrip('#') if len(parts)>1 else ''
    z=name.split('/',1)
    row=db.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(z[0],z[1] if len(z)>1 else '')).fetchone()
    if not row: await c.send(':irc 403 '+c.nick+' #'+name+' :No such channel'); continue
    c.channels.add(int(row['id'])); joined_tail[(id(c),int(row['id']))]=db.execute('SELECT COALESCE(MAX(id),0) FROM messages WHERE channel_id=?',(int(row['id']),)).fetchone()[0]; db.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(int(row['id']),int(c.uid))); db.commit()
    irc='#'+str(row['slug'])+'/'+str(row['name'])
    for k in list(seen) if False else []: pass
    await c.send(':'+str(c.nick)+'!user@host JOIN '+irc)
    await c.send(':irc 353 '+str(c.nick)+' = '+irc+' :'+str(c.nick))
    await c.send(':irc 366 '+str(c.nick)+' '+irc+' :End of NAMES list')
   elif cmd=='NAMES' and len(parts)>1: await c.send(':irc 366 '+str(c.nick)+' '+parts[1]+' :End of NAMES list')
   elif cmd=='PRIVMSG' and len(parts)>2 and c.uid:
    target=parts[1].lstrip('#'); body=parts[2].lstrip(':'); z=target.split('/',1)
    row=db.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(z[0],z[1] if len(z)>1 else '')).fetchone()
    if row:
     eid=(db.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM messages WHERE channel_id=?',(row['id'],)).fetchone()[0]); db.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(row['id'],c.uid,body,now(),eid)); db.commit()
   elif cmd=='QUIT': break
   elif cmd in ('MODE','WHO','LIST','TOPIC','PONG','CAP'): pass
   elif cmd not in ('USER',): await c.send(':irc 421 '+(c.nick or '*')+' '+cmd+' :Unknown command')
 except Exception as e:
  print('IRC_HANDLER_ERROR',repr(e),flush=True)
 finally:
  clients.discard(c); w.close(); await w.wait_closed()
async def broadcaster():
 seen={}
 while True:
  await asyncio.sleep(.15)
  for c in list(clients):
   for cid in list(c.channels):
    rows=db.execute('SELECT m.*,w.slug,c.name cname FROM messages m JOIN channels c ON c.id=m.channel_id JOIN workspaces w ON w.id=c.workspace_id WHERE m.channel_id=? AND m.id>? ORDER BY m.id',(cid,seen.get((id(c),cid),joined_tail.get((id(c),cid),0)))).fetchall()
    for x in rows:
     seen[(id(c),cid)]=x['id']
     try: await c.send(':user!user@host PRIVMSG #'+x['slug']+'/'+x['cname']+' :'+x['body'])
     except Exception: pass
async def main():
 global db,clients,joined_tail
 db=sqlite3.connect(DB,check_same_thread=False); db.row_factory=sqlite3.Row; clients=set(); joined_tail={}
 server=await asyncio.start_server(handle,'0.0.0.0',6667)
 asyncio.create_task(broadcaster())
 async with server: await server.serve_forever()
asyncio.run(main())
