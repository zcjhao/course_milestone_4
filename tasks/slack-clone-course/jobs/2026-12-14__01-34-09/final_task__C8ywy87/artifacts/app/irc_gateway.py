import socket,threading,sqlite3,os,re,datetime
DB='/app/huddle.db'
def db():
 c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
def send(s,x): s.sendall((x+'\r\n').encode())
def client(s):
 nick=None; uid=None; authed=False; joined={}
 try:
  f=s.makefile('rb')
  for raw in f:
   line=raw.decode(errors='ignore').strip(); parts=line.split(' ',2); cmd=parts[0].upper() if parts else ''
   arg=parts[1] if len(parts)>1 else ''; rest=parts[2].lstrip(':') if len(parts)>2 else ''
   if cmd=='PASS':
    c=db(); r=c.execute('SELECT user_id FROM tokens WHERE token=?',(arg,)).fetchone(); c.close()
    if r: uid=r['user_id']; authed=True
    else: send(s,':huddle 464 * :Password incorrect')
   elif cmd=='NICK':
    if not authed: continue
    if nick and nick!=arg: send(s,f':huddle 433 {arg} :Nickname in use')
    else: nick=arg
   elif cmd=='USER' and authed and nick:
    send(s,f':huddle 001 {nick} :Welcome to Huddle'); send(s,f':huddle 002 {nick} :Your host is huddle'); send(s,f':huddle 003 {nick} :Server created'); send(s,f':huddle 004 {nick} huddle 1.0 o o'); send(s,f':huddle 005 {nick} :CHANTYPES=#'); send(s,f':huddle 422 {nick} :MOTD File is missing')
   elif cmd=='PING': send(s,':huddle PONG huddle')
   elif cmd=='JOIN' and authed:
    name=arg; m=re.match(r'#([^/]+)/(.+)',name)
    c=db(); r=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(m.group(1),m.group(2))) .fetchone() if m else None
    if not r: send(s,f':huddle 403 {nick} {name} :No such channel'); c.close(); continue
    joined[name]=r['id']; users=c.execute('SELECT u.username FROM users u JOIN cmembers cm ON cm.user_id=u.id WHERE cm.channel_id=?',(r['id'],)).fetchall(); c.close()
    send(s,f':{nick}!{uid}@localhost JOIN {name}'); send(s,f':huddle 353 {nick} = {name} :{" ".join(x["username"] for x in users)}'); send(s,f':huddle 366 {nick} {name} :End of NAMES list')
   elif cmd=='NAMES' and arg in joined: send(s,f':huddle 366 {nick} {arg} :End of NAMES list')
   elif cmd=='PRIVMSG' and arg in joined:
    c=db(); cid=joined[arg]; r=c.execute('SELECT COALESCE(MAX(event_id),0)+1 e FROM messages WHERE channel_id=?',(cid,)).fetchone(); now=datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z'); c.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(cid,uid,rest,now,r['e'])); c.commit(); c.close()
   elif cmd=='QUIT': break
   elif cmd and cmd not in ('USER','MODE','WHO','LIST','TOPIC'): send(s,f':huddle 421 {nick or "*"} {cmd} :Unknown command')
 finally:
  s.close()
def main():
 q=socket.socket(); q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); q.bind(('0.0.0.0',6667)); q.listen()
 while True:
  s,_=q.accept(); threading.Thread(target=client,args=(s,),daemon=True).start()
main()
