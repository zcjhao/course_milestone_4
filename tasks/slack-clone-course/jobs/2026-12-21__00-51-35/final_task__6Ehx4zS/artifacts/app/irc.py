import socket,threading,sqlite3,uuid,hashlib,os,time
DB='/app/huddle.db'
def conn():
 c=sqlite3.connect(DB,timeout=20,check_same_thread=False);c.row_factory=sqlite3.Row;return c
def send(s,x): s.sendall((x+'\r\n').encode())
def client(sock,addr):
 token=None; nick=None; user=None; joined=set(); c=conn()
 try:
  sock.settimeout(1)
  while True:
   try: raw=sock.recv(4096)
   except socket.timeout:
    for cid in list(joined):
     rows=c.execute('select m.*,u.username from messages m join users u on u.id=m.author_id where m.channel_id=? and m.event_id>? order by m.event_id',(cid,getattr(client,'seen_'+cid,0))).fetchall()
     for r in rows:
      w=c.execute('select w.slug,ch.name from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(cid,)).fetchone()
      send(sock,':'+r['username']+'!user@huddle PRIVMSG #'+w['slug']+'/'+w['name']+' :'+r['body'])
      setattr(client,'seen_'+cid,r['event_id'])
    continue
   if not raw: break
   for line in raw.decode(errors='ignore').splitlines():
    a=line.split(' ',2); cmd=a[0].upper() if a else ''
    if cmd=='PASS': token=a[1] if len(a)>1 else ''
    elif cmd=='NICK':
     n=a[1].lstrip(':') if len(a)>1 else ''
     holder=c.execute('select u.username from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
     if c.execute('select 1 from users where username=?',(n,)).fetchone() and (not holder or holder['username']!=n) and n!=nick: send(sock,':huddle 433 * '+n+' :Nickname in use'); continue
     nick=n
    elif cmd=='USER':
     user=a[1] if len(a)>1 else nick
     if token and nick and c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone():
      host='huddle'; send(sock,':huddle 001 '+nick+' :Welcome to Huddle');send(sock,':huddle 002 '+nick+' :Your host is huddle');send(sock,':huddle 003 '+nick+' :This server');send(sock,':huddle 004 '+nick+' huddle 1.0 o o');send(sock,':huddle 005 '+nick+' CHANTYPES=# :are supported');send(sock,':huddle 422 '+nick+' :MOTD File is missing')
     else: send(sock,':huddle 464 * :Password incorrect')
    elif cmd=='PING': send(sock,':huddle PONG huddle')
    elif cmd=='JOIN' and len(a)>1:
     name=a[1]; wch=name[1:] if name.startswith('#') else name
     if '/' not in wch: send(sock,':huddle 403 '+str(nick)+' '+name+' :No such channel');continue
     ws,ch=wch.split('/',1); r=c.execute('select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(ws,ch)).fetchone()
     if not r: send(sock,':huddle 403 '+str(nick)+' '+name+' :No such channel');continue
     joined.add(r['id']); send(sock,':'+str(nick)+'!user@huddle JOIN '+name)
     names=[x['username'] for x in c.execute('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(r['id'],))]
     send(sock,':huddle 353 '+str(nick)+' = '+name+' :'+(' '.join(names)));send(sock,':huddle 366 '+str(nick)+' '+name+' :End of NAMES list')
    elif cmd=='NAMES' and len(a)>1:
     name=a[1]; send(sock,':huddle 353 '+str(nick)+' = '+name+' :');send(sock,':huddle 366 '+str(nick)+' '+name+' :End of NAMES list')
    elif cmd=='PRIVMSG' and len(a)>2:
     target=a[1]; body=a[2].lstrip(':'); wch=target[1:] if target.startswith('#') else target
     if '/' in wch:
      ws,ch=wch.split('/',1); r=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(ws,ch)).fetchone()
      ur=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
      if r and ur:
       eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['id'],)).fetchone()[0]
       c.execute('insert into messages values(?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,r['id'],ur['id'],body,None,time.strftime('%Y-%m-%dT%H:%M:%S.000Z'),None,0,eid));c.commit()
    elif cmd=='QUIT': return
    elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
    else:
     if cmd not in ('NICK','USER','PASS'): send(sock,':huddle 421 '+str(nick)+' '+cmd+' :Unknown command')
 finally:
  c.close();sock.close()
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(100)
 while True:
  x,a=s.accept();threading.Thread(target=client,args=(x,a),daemon=True).start()
if __name__=='__main__':main()
