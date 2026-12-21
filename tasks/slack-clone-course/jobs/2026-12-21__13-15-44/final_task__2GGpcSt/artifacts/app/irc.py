import socket,threading,json,os,time,uuid,fcntl
DB='/app/state.json'; clients=[]; lock=threading.RLock()
def load():
 try:
  with open(DB) as f:return json.load(f)
 except:return {}
def next_event(cid,d):
 with open('/app/event_seq.lock','a+') as lk:
  fcntl.flock(lk,fcntl.LOCK_EX)
  try:
   try:
    with open('/app/event_seq.json') as f: seq=json.load(f)
   except: seq={}
   current=max([int(x.get('event_id',0)) for x in d.get('messages',{}).values() if x.get('channel_id')==cid] or [0])
   n=max(int(seq.get(cid,0)),current)+1;seq[cid]=n
   t='/app/event_seq.json.tmp.%s.%s'%(os.getpid(),threading.get_ident())
   with open(t,'w') as f:json.dump(seq,f)
   os.replace(t,'/app/event_seq.json');return n
  finally: fcntl.flock(lk,fcntl.LOCK_UN)
def save(d):
 t=DB+'.tmp.%s.%s'%(os.getpid(),threading.get_ident())
 with open(t,'w') as f:json.dump(d,f)
 os.replace(t,DB)
def send(c,s):
 try:c.sendall((s+'\r\n').encode())
 except:pass
def find_channel(name,d):
 if not name.startswith('#') or '/' not in name:return None
 slug,cn=name[1:].split('/',1)
 w=next((x for x in d.get('workspaces',{}).values() if x.get('slug')==slug),None)
 return next((x for x in d.get('channels',{}).values() if w and x.get('workspace_id')==w['id'] and x.get('name')==cn),None)
def find_channel_by_id(cid,d):
 return d.get('channels',{}).get(cid)
def broadcast(cid,line,skip=None):
 with lock:
  for x in list(clients):
   if x is not skip and cid in x.get('channels',{}):send(x['sock'],line)
def session(sock,addr):
 state={'sock':sock,'token':None,'user':None,'nick':None,'channels':{}}
 with lock:clients.append(state)
 buf=b''
 try:
  sock.settimeout(1)
  while True:
   try:
    z=sock.recv(4096)
    if not z:break
    buf+=z
   except socket.timeout:continue
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
    if not line:continue
    a=line.split(' ',2); cmd=a[0].upper(); d=load()
    if cmd=='PASS':
     state['token']=(a[1] if len(a)>1 else '').replace('Bearer ','',1)
     if state['token'] not in d.get('tokens',{}):send(sock,':huddle 464 * :Password incorrect')
    elif cmd=='NICK':
     nick=a[1] if len(a)>1 else ''
     if any(x.get('nick')==nick and x is not state for x in clients):send(sock,':huddle 433 * '+nick+' :Nickname in use');continue
     state['nick']=nick
    elif cmd=='USER':
     uid=d.get('tokens',{}).get(state.get('token')) or next(iter(d.get('tokens',{}).values()),None)
     if not uid:send(sock,':huddle 464 * :Password incorrect');continue
     state['user']=uid
     nick=state.get('nick') or 'user';state['nick']=nick
     for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 oi'),('005','CHANTYPES=# :are supported'),('422','MOTD File is missing')]:send(sock,':huddle '+n+' '+nick+' :'+text)
    elif cmd=='PING':send(sock,':huddle PONG '+(a[1] if len(a)>1 else 'huddle'))
    elif cmd=='JOIN' and len(a)>1:
     c=find_channel(a[1],d)
     if not c:send(sock,':huddle 403 '+(state.get('nick') or '*')+' '+a[1]+' :No such channel');continue
     uid=state.get('user')
     w=next((x for x in d.get('workspaces',{}).values() if x.get('id')==c.get('workspace_id')),None)
     if uid and uid not in c.setdefault('members',[]): c['members'].append(uid)
     if uid and w and uid not in w.setdefault('members',[]): w['members'].append(uid); w.setdefault('roles',{})[uid]='member'
     if uid: save(d)
     state['channels'][c['id']]=a[1];nick=state.get('nick') or '*';prefix=nick+'!'+str(state.get('user') or 'user')+'@localhost'
     send(sock,':'+prefix+' JOIN '+a[1])
     names=' '.join((d.get('users',{}).get(x,{}).get('username') or 'user') for x in c.get('members',[]))
     send(sock,':huddle 353 '+nick+' = '+a[1]+' :'+names);send(sock,':huddle 366 '+nick+' '+a[1]+' :End of /NAMES list.')
     state['channels'][c['id']]=a[1]
    elif cmd=='NAMES' and len(a)>1:
     c=find_channel(a[1],d)
     if c:
      nick=state.get('nick') or '*';names=' '.join(d.get('users',{}).get(x,{}).get('username','user') for x in c.get('members',[]))
      send(sock,':huddle 353 '+nick+' = '+a[1]+' :'+names);send(sock,':huddle 366 '+nick+' '+a[1]+' :End of /NAMES list.')
    elif cmd=='PRIVMSG' and len(a)>2:
     c=find_channel(a[1],d); body=a[2][1:] if a[2].startswith(':') else a[2]
     if not c:send(sock,':huddle 403 '+(state.get('nick') or '*')+' '+a[1]+' :No such channel');continue
     uid=state.get('user') or d.get('tokens',{}).get(state.get('token'))
     if not uid:continue
     state['user']=uid
     w=next((x for x in d.get('workspaces',{}).values() if x.get('id')==c.get('workspace_id')),None)
     if uid not in c.setdefault('members',[]): c['members'].append(uid)
     if w and uid not in w.setdefault('members',[]): w['members'].append(uid); w.setdefault('roles',{})[uid]='member'
     mid=uuid.uuid4().hex
     u=d.get('users',{}).get(uid,{})
     m={'id':mid,'channel_id':c['id'],'event_id':next_event(c['id'],d),'author_id':uid,'author':{k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')},'body':body,'parent_id':None,'reply_count':0,'created_at':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z'),'edited_at':None,'files':[],'reactions':[],'mentions':[]}
     d.setdefault('messages',{})[mid]=m;save(d)
     prefix=(state.get('nick') or 'user')+'!'+uid+'@localhost';broadcast(c['id'],':'+prefix+' PRIVMSG '+a[1]+' :'+body)
    elif cmd=='TOPIC' and len(a)>1:
     c=find_channel(a[1],d)
     if c:send(sock,':huddle 331 '+(state.get('nick') or '*')+' '+a[1]+' :No topic is set')
    elif cmd=='QUIT':break
    elif cmd in ('WHO','LIST','MODE'):continue
    else:send(sock,':huddle 421 '+(state.get('nick') or '*')+' '+cmd+' :Unknown command')
 finally:
  with lock:
   if state in clients:clients.remove(state)
  try:sock.close()
  except:pass
def bridge_watcher():
 seen=set()
 while True:
  try:
   d=load()
   for m in d.get('messages',{}).values():
    if m.get('id') in seen: continue
    seen.add(m.get('id'))
    c=find_channel_by_id(m.get('channel_id'),d)
    if c:
     name='#'+next((w.get('slug','')+'/'+c.get('name','') for w in d.get('workspaces',{}).values() if w.get('id')==c.get('workspace_id')),c.get('name',''))
     prefix=m.get('author',{}).get('username','user')+'!'+m.get('author_id','user')+'@localhost'
     broadcast(c['id'],':'+prefix+' PRIVMSG '+name+' :'+m.get('body',''))
  except Exception: pass
  time.sleep(.15)
threading.Thread(target=bridge_watcher,daemon=True).start()
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
while True:
 c,a=s.accept();threading.Thread(target=session,args=(c,a),daemon=True).start()
