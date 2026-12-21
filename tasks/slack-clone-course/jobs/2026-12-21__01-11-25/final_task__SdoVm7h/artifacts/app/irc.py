#!/usr/bin/env python3
import socket,threading,sqlite3,os,json,time
DB='/app/data/huddle.sqlite3'
def db():
 c=sqlite3.connect(DB,check_same_thread=False);c.row_factory=sqlite3.Row;return c
def send(s,x):
 try:s.sendall((x+'\r\n').encode())
 except:pass
def client(sock):
 c=db(); token=None; uid=None; nick=None; joined=set(); seen={}; registered=False
 def user():
  nonlocal uid
  if uid:return uid
  if token:
   r=c.execute('select user_id from tokens where token=?',(token,)).fetchone()
   if r:uid=r[0]
  return uid
 try:
  f=sock.makefile('r',encoding='utf8',errors='ignore')
  for line in f:
   a=line.rstrip('\r\n'); p=a.split(' ',2); cmd=p[0].upper() if p else ''
   if cmd=='PASS' and len(p)>1: token=p[1]
   elif cmd=='NICK' and len(p)>1:
    if c.execute('select id from users where username=?',(p[1],)).fetchone(): send(sock,':huddle 433 * '+p[1]+' :Nickname is already in use')
    else:nick=p[1]
   elif cmd=='USER' and nick and user():
    registered=True
    for n,t in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# PREFIX=(o)@ :are supported'),('422','MOTD File is missing')]:send(sock,':huddle '+n+' '+nick+' :'+t)
   elif cmd=='PING':send(sock,'PONG :'+(p[1] if len(p)>1 else 'huddle'))
   elif cmd in ('NICK','USER') and token and not user(): send(sock,':huddle 464 '+(nick or '*')+' :Password incorrect')
   elif cmd=='JOIN' and len(p)>1:
    name=p[1]
    if not name.startswith('#') or '/' not in name:send(sock,':huddle 403 '+(nick or '*')+' '+name+' :No such channel');continue
    slug,chname=name[1:].split('/',1);r=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,chname)).fetchone()
    if not r:send(sock,':huddle 403 '+nick+' '+name+' :No such channel');continue
    c.execute('insert or ignore into channel_members values(?,?)',(r['id'],user()));c.commit();joined.add(r['id']);seen[r['id']]=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(r['id'],)).fetchone()[0]
    send(sock,':'+nick+'!user@huddle JOIN '+name)
    names=[x['username'] for x in c.execute('select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(r['id'],))]
    send(sock,':huddle 353 '+nick+' = '+name+' :'+(' '.join(names)));send(sock,':huddle 366 '+nick+' '+name+' :End of NAMES list')
   elif cmd=='NAMES' and len(p)>1:
    send(sock,':huddle 366 '+(nick or '*')+' '+p[1]+' :End of NAMES list')
   elif cmd=='PRIVMSG' and len(p)>2:
    name=p[1];body=p[2].lstrip(':');slug,chname=name[1:].split('/',1) if name.startswith('#') and '/' in name else ('','')
    r=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,chname)).fetchone()
    if r and user() in [x[0] for x in c.execute('select user_id from channel_members where channel_id=?',(r['id'],))]:
     c.execute('BEGIN IMMEDIATE'); q=c.execute('select next_event_id from channel_sequences where channel_id=?',(r['id'],)).fetchone(); eid=(q[0] if q else c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['id'],)).fetchone()[0]); c.execute('insert into channel_sequences(channel_id,next_event_id) values(?,?) on conflict(channel_id) do update set next_event_id=excluded.next_event_id',(r['id'],eid+1)); c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(r['id'],user(),body,time.strftime('%Y-%m-%dT%H:%M:%S.000Z'),eid));c.commit()
   elif cmd=='QUIT':break
   else:
    if cmd not in ('PASS','USER','NICK',''):send(sock,':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
 finally:
  try:sock.close()
  except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while 1:
  x,_=s.accept();threading.Thread(target=client,args=(x,),daemon=True).start()
if __name__=='__main__':main()
