#!/usr/bin/env python3
import socket, threading, sqlite3, hashlib, secrets, time
DB='/app/huddle.db'
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def send(s,line):
 try: s.sendall((line+'\r\n').encode())
 except: pass
def find_user(tok):
 c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone(); c.close(); return r
def chan(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,cn=name[1:].split('/',1); c=db(); r=c.execute('SELECT c.*,w.slug,w.name FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,cn)).fetchone(); c.close(); return r
class Client:
 def __init__(self,s,addr):
  self.s=s; self.addr=addr; self.token=None; self.user=None; self.nick=None; self.registered=False; self.joined={}
 def line(self,x): send(self.s,x)
 def prefix(self): return (self.nick or '*')+'!'+(self.user['username'] if self.user else 'unknown')+'@localhost'
 def run(self):
  f=self.s.makefile('r',encoding='utf8',errors='ignore')
  try:
   for raw in f:
    raw=raw.rstrip('\r\n')
    if not raw: continue
    a=raw.split(' ',2); cmd=a[0].upper(); rest=a[1:]
    if cmd=='PASS' and rest:self.token=rest[0].lstrip(':')
    elif cmd=='NICK' and rest:
     n=rest[0].lstrip(':')
     if n and any(x.nick==n for x in clients if x is not self): self.line(':irc 433 * '+n+' :Nickname is already in use'); continue
     self.nick=n; self.tryreg()
    elif cmd=='USER': self.tryreg()
    elif cmd=='PING': self.line('PONG :'+(rest[-1] if rest else 'ping'))
    elif cmd=='JOIN' and len(rest):
     self.join(rest[-1].lstrip(':'))
    elif cmd=='NAMES' and len(rest): self.names(rest[-1].lstrip(':'))
    elif cmd=='PRIVMSG' and len(rest)>=2: self.privmsg(rest[0],rest[1].lstrip(':'))
    elif cmd=='TOPIC' and len(rest): self.topic(rest[0])
    elif cmd=='WHO' and len(rest): self.names(rest[0])
    elif cmd=='LIST': self.list()
    elif cmd=='MODE': self.line(':irc 324 '+(self.nick or '*')+' '+(rest[0] if rest else '*')+' +nt')
    elif cmd=='QUIT': break
    elif cmd in ('CAP','USERHOST'): pass
    else: self.line(':irc 421 '+(self.nick or '*')+' '+cmd+' :Unknown command')
  except: pass
  finally:
   with lock:
    if self in clients: clients.remove(self)
   try:self.s.close()
   except:pass
 def tryreg(self):
  if self.registered or not self.nick or not self.token:return
  self.user=find_user(self.token)
  if not self.user:
   self.line(':irc 464 * :Password incorrect'); self.token=None; return
  self.registered=True; n=self.nick
  for code,text in [('001','Welcome to Huddle IRC'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 oi'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]: self.line(':irc '+code+' '+n+' :'+text)
 def join(self,name):
  if not self.registered:return
  c=chan(name)
  if not c:self.line(':irc 403 '+self.nick+' '+name+' :No such channel'); return
  self.joined[c['id']]=name
  self.line(':'+self.prefix()+' JOIN '+name)
  self.names(name)
 def names(self,name):
  c=chan(name)
  if not c:self.line(':irc 403 '+self.nick+' '+name+' :No such channel'); return
  with lock: ns=[x.nick for x in clients if c['id'] in x.joined]
  self.line(':irc 353 '+self.nick+' = '+name+' :'+(' '.join(ns)))
  self.line(':irc 366 '+self.nick+' '+name+' :End of NAMES list')
 def topic(self,name):
  c=chan(name)
  if c:self.line(':irc 331 '+self.nick+' '+name+' :No topic is set' if not c['topic'] else ':irc 332 '+self.nick+' '+name+' :'+c['topic'])
 def list(self):
  c=db()
  for r in c.execute('SELECT w.slug,c.name FROM channels c JOIN workspaces w ON w.id=c.workspace_id'):
   self.line(':irc 322 '+self.nick+' #'+r['slug']+'/'+r['name']+' 0 :')
  c.close(); self.line(':irc 323 '+self.nick+' :End of LIST')
 def privmsg(self,name,body):
  if name not in self.joined.values(): self.join(name)
  c=chan(name)
  if not c:return
  u=self.user
  con=db(); con.execute('INSERT OR IGNORE INTO seq(channel_id,n) VALUES(?,0)',(c['id'],)); con.execute('UPDATE seq SET n=n+1 WHERE channel_id=?',(c['id'],)); ev=con.execute('SELECT n FROM seq WHERE channel_id=?',(c['id'],)).fetchone()[0]
  con.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(c['id'],u['id'],body,None,time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),ev)); con.commit(); con.close()
  with lock:
   targets=list(clients)
  for x in targets:
   if c['id'] in x.joined: x.line(':'+self.prefix()+' PRIVMSG '+name+' :'+body)
clients=[]; lock=threading.Lock()
srv=socket.socket(); srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); srv.bind(('0.0.0.0',6667)); srv.listen(50)
while True:
 s,a=srv.accept(); x=Client(s,a)
 with lock: clients.append(x)
 threading.Thread(target=x.run,daemon=True).start()
