import asyncio, sqlite3, json, time, os
DB='/app/data/app.db'
clients={}
def db():
 c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
def lookup(tok):
 c=db(); r=c.execute("SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?",(tok,)).fetchone(); c.close(); return r
def channel(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,cn=name[1:].split('/',1); c=db(); r=c.execute("SELECT ch.*,w.slug,w.name wname FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?",(slug,cn)).fetchone(); c.close(); return r
async def send(w,s): w.write((s+'\r\n').encode()); await w.drain()
async def client(reader,writer):
 nick=None; user=None; tok=None; registered=False; joined=set(); writer.set_close=False
 async def prefix(): return f":{nick}!{user['username']}@localhost"
 try:
  while True:
   line=await reader.readline()
   if not line: break
   line=line.decode(errors='ignore').rstrip('\r\n')
   if not line: continue
   parts=line.split(' ',2); cmd=parts[0].upper(); args=parts[1:]
   if cmd=='PASS':
    tok=(args[0] if args else '').strip()
    if not lookup(tok): await send(writer,":huddle 464 * :Password incorrect"); tok=None
   elif cmd=='NICK':
    nn=args[0] if args else ''
    if any(x[0]==nn for x in clients.values()): await send(writer,f":huddle 433 * {nn} :Nickname is already in use")
    else:
     nick=nn
     if user: clients[writer]=(nick,user,joined)
   elif cmd=='USER':
    if len(args)>=1: user=lookup(tok) if tok else None
   elif cmd=='PING': await send(writer,':huddle PONG '+(args[0].lstrip(':') if args else 'huddle'))
   elif cmd=='PONG': pass
   elif cmd=='QUIT': break
   elif cmd in ('CAP','AUTH'): pass
   elif cmd=='JOIN':
    if not tok or not user: await send(writer,":huddle 451 * :You have not registered"); continue
    if len(args)<1: continue
    name=args[0].split(',')[0]; ch=channel(name)
    if not ch: await send(writer,f":huddle 403 {nick} {name} :No such channel"); continue
    c=db(); ok=c.execute("SELECT 1 FROM cm WHERE channel_id=? AND user_id=?",(ch['id'],user['id'])).fetchone(); c.close()
    if not ok: await send(writer,f":huddle 403 {nick} {name} :Cannot join channel"); continue
    joined.add(ch['id']); clients[writer]=(nick,user,joined)
    await send(writer,f":{nick}!{user['username']}@localhost JOIN :{name}")
    c=db(); ns=c.execute("SELECT u.username FROM users u JOIN cm ON cm.user_id=u.id WHERE cm.channel_id=?",(ch['id'],)).fetchall(); c.close()
    await send(writer,f":huddle 353 {nick} = {name} :"+' '.join(nick if user and x['username']==user['username'] else x['username'] for x in ns))
    await send(writer,f":huddle 366 {nick} {name} :End of /NAMES list")
   elif cmd=='NAMES':
    name=args[0] if args else ''; ch=channel(name)
    if ch:
     c=db(); ns=c.execute("SELECT u.username FROM users u JOIN cm ON cm.user_id=u.id WHERE cm.channel_id=?",(ch['id'],)).fetchall(); c.close()
     await send(writer,f":huddle 353 {nick} = {name} :"+' '.join(nick if user and x['username']==user['username'] else x['username'] for x in ns)); await send(writer,f":huddle 366 {nick} {name} :End of /NAMES list")
   elif cmd=='PRIVMSG':
    if len(args)<2: continue
    name=args[0]; body=args[1][1:] if args[1].startswith(':') else args[1]; ch=channel(name)
    if not ch or ch['id'] not in joined: await send(writer,f":huddle 404 {nick} {name} :Cannot send to channel"); continue
    c=db(); c.execute("INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)",(ch['id'],user['id'],body,time.strftime('%Y-%m-%dT%H:%M:%S.000Z',time.gmtime()))); c.commit(); c.close()
    for w,(nn,uu,js) in list(clients.items()):
     if ch['id'] in js: await send(w,f":{nick}!{user['username']}@localhost PRIVMSG {name} :{body}")
   elif cmd in ('WHO','LIST','TOPIC','MODE'):
    if cmd=='TOPIC' and len(args)>1: await send(writer,f":huddle 332 {nick} {args[0]} :{args[1].lstrip(':')}")
   elif cmd=='UNKNOWN': pass
   else: await send(writer,f":huddle 421 {nick or '*'} {cmd} :Unknown command")
   if not registered and nick and user:
    registered=True
    for n,text in [('001',f'Welcome to Huddle, {nick}'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# :are supported')]:
     await send(writer,f":huddle {n} {nick} :{text}")
    await send(writer,f":huddle 422 {nick} :MOTD File is missing")
    clients[writer]=(nick,user,joined)
 except Exception: pass
 finally:
  clients.pop(writer,None); writer.close()
  try: await writer.wait_closed()
  except: pass
async def main():
 s=await asyncio.start_server(client,'0.0.0.0',6667)
 async with s: await s.serve_forever()
asyncio.run(main())
