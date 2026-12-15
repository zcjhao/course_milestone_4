import socket,threading,sqlite3,hashlib,time
subs=[]; sublock=threading.Lock()
DB='/app/data/huddle.db'
def user(token):
 c=sqlite3.connect(DB); r=c.execute('select u.username from users u join tokens t on u.id=t.user_id where t.token=?',(token,)).fetchone(); c.close(); return r[0] if r else None
def client(conn):
 nick=None; authed=False; buf=b''; joined=set(); last={}
 def send(s): conn.sendall((s+'\r\n').encode())
 try:
  while True:
   x=conn.recv(4096)
   if not x: break
   buf+=x
   while b'\r\n' in buf:
    raw,buf=buf.split(b'\r\n',1); line=raw.decode(errors='ignore'); a=line.split(' ',2); cmd=a[0].upper() if a else ''
    if cmd=='PASS':
     authed=bool(user(a[1] if len(a)>1 else ''))
     if not authed: send(':huddle 464 * :Password incorrect')
    elif cmd=='NICK' and len(a)>1:
     nick=a[1]
     if authed: send(':huddle 001 %s :Welcome to Huddle'%nick); send(':huddle 002 %s :Your host is huddle'%nick); send(':huddle 003 %s :Server created'%nick); send(':huddle 004 %s huddle huddle 0 0'%nick); send(':huddle 005 %s CHANTYPES=# :are supported'%nick); send(':huddle 422 %s :MOTD File is missing'%nick)
    elif cmd=='PING': send('PONG '+(a[1] if len(a)>1 else ''))
    elif cmd=='JOIN' and len(a)>1:
     ch=a[1]
     if not ch.startswith('#') or '/' not in ch: send(':huddle 403 %s %s :No such channel'%(nick,ch))
     else:
      slug,name=ch[1:].split('/',1); cc=sqlite3.connect(DB); row=cc.execute('select ch.id from ch join ws on ws.id=ch.workspace_id where ws.slug=? and ch.name=?',(slug,name)).fetchone(); cc.close()
      if not row: send(':huddle 403 %s %s :No such channel'%(nick,ch)); continue
      joined.add(row[0]); last[row[0]]=0
      with sublock: subs.append((conn,nick,ch,row[0],last))
      send(':%s!%s@localhost JOIN %s'%(nick,nick,ch)); send(':huddle 353 %s = %s :%s'%(nick,ch,nick)); send(':huddle 366 %s %s :End of NAMES list'%(nick,ch))
    elif cmd=='PRIVMSG' and len(a)>2:
     target=a[1]; body=a[2][1:] if a[2].startswith(':') else a[2]
     if not target.startswith('#') or '/' not in target:
      send(':huddle 403 %s %s :No such channel'%(nick,target)); continue
     slug,name=target[1:].split('/',1); cc=sqlite3.connect(DB); cc.row_factory=sqlite3.Row
     ch=cc.execute('select ch.* from ch join ws on ws.id=ch.workspace_id where ws.slug=? and ch.name=?',(slug,name)).fetchone()
     if not ch: send(':huddle 403 %s %s :No such channel'%(nick,target)); cc.close(); continue
     uu=cc.execute('select id from users where username=?',(nick,)).fetchone()
     if not uu: cc.close(); continue
     eid=cc.execute('select coalesce(max(event_id),0)+1 from msg where channel_id=?',(ch['id'],)).fetchone()[0]
     cc.execute('insert into msg(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],uu['id'],body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z'),eid)); cc.commit(); cc.close()
    elif cmd=='NAMES' and len(a)>1: send(':huddle 353 %s = %s :%s'%(nick,a[1],nick)); send(':huddle 366 %s %s :End of NAMES list'%(nick,a[1]))
    elif cmd=='QUIT': return
    elif cmd and cmd not in ('USER','MODE','WHO','LIST','TOPIC','PRIVMSG'): send(':huddle 421 %s %s :Unknown command'%(nick or '*',cmd))
 finally:
  with sublock: subs[:]=[x for x in subs if x[0] is not conn]
  conn.close()
def broadcaster():
 while True:
  try:
   cc=sqlite3.connect(DB); cc.row_factory=sqlite3.Row
   with sublock: current=list(subs)
   for conn,nick,ch,cid,last in current:
    rows=cc.execute('select m.*,u.username from msg m join users u on u.id=m.author_id where m.channel_id=? and m.event_id>? and m.deleted=0 order by m.event_id',(cid,last.get(cid,0))).fetchall()
    for r in rows:
     try: conn.sendall((':%s!%s@localhost PRIVMSG %s :%s\r\n'%(r['username'],r['username'],ch,r['body'])).encode()); last[cid]=r['event_id']
     except Exception: pass
   cc.close()
  except Exception: pass
  time.sleep(.2)
def main():
 threading.Thread(target=broadcaster,daemon=True).start()
 s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',6667)); s.listen()
 while True:
  c,_=s.accept(); threading.Thread(target=client,args=(c,),daemon=True).start()
if __name__=='__main__': main()
