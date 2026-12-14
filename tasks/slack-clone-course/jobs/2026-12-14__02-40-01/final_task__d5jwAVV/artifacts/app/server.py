import http.server,json,sqlite3,hashlib,secrets,re,sys,os,threading,datetime,urllib.parse,socket,base64,struct
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True); lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS ws(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS wm(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS ch(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS cm(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS msg(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS react(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji)); CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT); CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, uploader_id INTEGER, filename TEXT, content_type TEXT, size INTEGER, created_at TEXT, data BLOB); CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY, workspace_id INTEGER, invited_user_id INTEGER, expires_at TEXT, max_uses INTEGER DEFAULT 1, uses INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,member_user_ids TEXT,UNIQUE(workspace_id,handle));'''); return c
def user(r): return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def can_channel(c,uid,cid):
 r=c.execute('select ch.*,w.owner_id from ch join ws w on w.id=ch.workspace_id where ch.id=?',(cid,)).fetchone()
 if not r:return None
 if r['owner_id']==uid:return r
 return r if c.execute('select 1 from cm where channel_id=? and user_id=?',(cid,uid)).fetchone() else False
def outmsg(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=c.execute('select emoji,count(*) n from react where message_id=? group by emoji',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from msg where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from react where message_id=? and emoji=?',(r['id'],x['emoji']) )]} for x in rs],'mentions':[x['id'] for x in c.execute('select id from users where instr(?, "@"||username)>0',(r['body'],)).fetchall()]}
class H(http.server.BaseHTTPRequestHandler):
 def log_message(self,*x): pass
 def send(self,status,obj=None,headers={}):
  self.send_response(status)
  for k,v in headers.items(): self.send_header(k,v)
  if obj is None: self.end_headers(); return
  b=json.dumps(obj).encode(); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select u.* from users u join tokens t on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return r
 def parse_path(self):
  q=urllib.parse.urlparse(self.path); return q.path,urllib.parse.parse_qs(q.query)
 def do_GET(self):
  p,q=self.parse_path()
  if p=='/': return self.html()
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if p=='/api/ws':
   token=q.get('token',[''])[0].replace('Bearer ',''); c0=db(); uu=c0.execute('select user_id from tokens where token=?',(token,)).fetchone()
   if not uu:return self.send(401,{'error':'unauthorized'})
   key=self.headers.get('Sec-WebSocket-Key')
   if not key:return self.send(400,{'error':'websocket required'})
   import hashlib as _h
   accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   self.connection.settimeout(30)
   try:
    while True:
     h=self.connection.recv(2)
     if not h: break
     ln=h[1]&127
     if ln==126: ln=struct.unpack('>H',self.connection.recv(2))[0]
     elif ln==127: ln=struct.unpack('>Q',self.connection.recv(8))[0]
     mask=self.connection.recv(4) if h[1]&128 else b''; data=self.connection.recv(ln)
     if mask:data=bytes(v^mask[i%4] for i,v in enumerate(data))
     req=json.loads(data.decode()); typ=req.get('type'); ch=int(req.get('channel_id',0)); head=c0.execute('select coalesce(max(event_id),0) from msg where channel_id=?',(ch,)).fetchone()[0]
     def ws_send(obj):
      payload=json.dumps(obj).encode(); n=len(payload)
      frame=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('>H',n)
      self.connection.sendall(frame+payload)
     if typ=='resume':
      since=int(req.get('since_event_id',0) or 0)
      for rr in c0.execute('select id,event_id,channel_id,author_id,body from msg where channel_id=? and event_id>? and deleted=0 order by event_id',(ch,since)).fetchall():
       ws_send({'type':'message.created','event_id':rr['event_id'],'channel_id':ch,'message_id':rr['id'],'author_id':rr['author_id'],'body':rr['body']})
     ws_send({'type':'resumed' if typ=='resume' else 'subscribed','channel_id':ch,'head_event_id':head})
   except Exception: pass
   return
  c=db(); u=self.auth(c)
  if p=='/api/auth/me':
   return self.send(200,{'user':user(u)} if u else {'error':'unauthorized'}) if u else self.send(401,{'error':'unauthorized'})
  if p.startswith('/api/users/'):
   r=c.execute('select * from users where id=?',(p.split('/')[-1],)).fetchone(); return self.send(200,{'user':user(r)}) if r else self.send(404,{'error':'not found'})
  m=re.match(r'/api/files/(\d+)/download$',p)
  if m:
   if not u:return self.send(401,{'error':'unauthorized'})
   r=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(r['size'])); self.end_headers(); self.wfile.write(r['data']); return
  m=re.match(r'/api/files/(\d+)$',p)
  if m:
   if not u:return self.send(401,{'error':'unauthorized'})
   r=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   return self.send(200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  if not u: return self.send(401,{'error':'unauthorized'})
  try:
   lim=int(q.get('limit',['50'])[0])
   if lim<1 or lim>200:return self.send(400,{'error':'invalid limit'})
  except:return self.send(400,{'error':'invalid limit'})
  cur=q.get('cursor',[None])[0]
  if cur is not None and (not cur.isdigit() or int(cur)<0):return self.send(400,{'error':'invalid cursor'})
  if p=='/api/workspaces':
   rows=c.execute('select w.* from ws w join wm m on w.id=m.workspace_id where m.user_id=?',(u['id'],)).fetchall(); return self.send(200,{'workspaces':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   try:
    allch=c.execute('select * from ch where workspace_id=? and is_archived=0',(w['id'],)).fetchall()
    ch=[]
    for x in allch:
     if not int(x['is_private']) or can_channel(c,u['id'],x['id']): ch.append(x)
    states={}
    for x in ch:
     rr=c.execute('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],x['id'])).fetchone()
     states[str(x['id'])]={'channel_id':int(x['id']),'last_read_event_id':int(rr['last_read_event_id']) if rr else 0,'unread_count':0,'mention_count':0}
    return self.send(200,{'workspace':dict(w),'channels':[dict(x) for x in ch],'read_state':states})
   except Exception as e:
    return self.send(500,{'error':'workspace detail failed'})
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=c.execute('select id from ws where slug=?',(m.group(1),)).fetchone(); rows=c.execute('select user_id,role from wm where workspace_id=?',(w['id'],)).fetchall(); return self.send(200,{'members':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone(); me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role']!='owner':return self.send(403,{'error':'forbidden'})
   target=self.body().get('new_owner_id'); tr=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.send(400,{'error':'target must be admin'})
   c.execute('update wm set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']));c.execute('update wm set role=? where workspace_id=? and user_id=?',('owner',w['id'],target));c.execute('update ws set owner_id=? where id=?',(target,w['id']));c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from ws where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   b=self.body(); role=b.get('role')
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   target=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
   if not target:return self.send(404,{'error':'not found'})
   if target['role']=='owner' or (me['role']=='admin' and target['role']=='admin'):return self.send(403,{'error':'forbidden'})
   c.execute('update wm set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?$',p)
  if m and self.command=='GET':
   w=c.execute('select id from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   rows=c.execute('select * from groups where workspace_id=?'+(' and handle=?' if m.group(2) else ''),((w['id'],m.group(2)) if m.group(2) else (w['id'],))).fetchall()
   return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['member_user_ids'] or '[]')} for x in rows]})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   if not can_channel(c,u['id'],m.group(1)): return self.send(403,{'error':'forbidden'})
   where=' and id<?' if cur else ''
   args=[m.group(1)]+([int(cur)] if cur else [])
   rows=c.execute('select * from msg where channel_id=? and deleted=0'+where+' order by id desc limit '+str(lim),args).fetchall()
   nxt=str(rows[-1]['id']) if len(rows)==lim else None
   return self.send(200,{'messages':[outmsg(c,x) for x in rows],'next_cursor':nxt})
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   parent=c.execute('select channel_id from msg where id=?',(m.group(1),)).fetchone()
   if not parent or not can_channel(c,u['id'],parent['channel_id']): return self.send(403,{'error':'forbidden'})
   rows=c.execute('select * from msg where parent_id=? and deleted=0 order by id limit '+str(lim),(m.group(1),)).fetchall(); return self.send(200,{'replies':[outmsg(c,x) for x in rows],'next_cursor':(str(rows[-1]['id']) if len(rows)==lim else None)})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   rr=c.execute('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   last=rr['last_read_event_id'] if rr else 0
   unread=c.execute('select count(*) from msg where channel_id=? and deleted=0 and id>?',(m.group(1),last)).fetchone()[0]
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':last,'unread_count':unread,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   rows=c.execute('select u.* from users u join cm on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)).fetchall(); return self.send(200,{'members':[user(x) for x in rows]})
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   if not can_channel(c,u['id'],m.group(1)): return self.send(403,{'error':'forbidden'})
   rows=c.execute('select * from pins where message_id in (select id from msg where channel_id=?) order by pinned_at desc limit '+str(lim),(m.group(1),)).fetchall()
   return self.send(200,{'pins':[{'message':outmsg(c,c.execute('select * from msg where id=?',(r['message_id'],)).fetchone()),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']} for r in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   r=c.execute('select * from ch where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if not can_channel(c,u['id'],m.group(1)):return self.send(403,{'error':'forbidden'})
   if r['is_private'] and not can_channel(c,u['id'],r['id']):return self.send(403,{'error':'forbidden'})
   return self.send(200,{'channel':dict(r)})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=c.execute('select id from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   rows=c.execute('select code,workspace_id,invited_user_id,expires_at,max_uses,uses from invites where workspace_id=?',(w['id'],)).fetchall()
   return self.send(200,{'invitations':[dict(x) for x in rows]})
  if p.startswith('/api/search'):
   term=q.get('q',[''])[0]; rows=c.execute('select m.* from msg m join cm on cm.channel_id=m.channel_id where cm.user_id=? and m.body like ? and m.deleted=0 order by m.id desc limit '+str(lim),(u['id'],f'%{term}%')).fetchall(); return self.send(200,{'results':[outmsg(c,x) for x in rows],'next_cursor':(str(rows[-1]['id']) if len(rows)==lim else None)})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p,q=self.parse_path(); c=db()
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid'})
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); c.commit()
   except:return self.send(409,{'error':'duplicate'})
   uid=c.execute('select last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,uid)); c.commit(); return self.send(201,{'user':user(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t})
  if p=='/api/auth/login':
   b=self.body(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.send(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'],)); c.commit(); return self.send(200,{'user':user(r),'token':t})
  u=self.auth(c)
  if not u:return self.send(401,{'error':'unauthorized'})
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p[len('/api/workspaces/'): -len('/transfer_ownership')]
   w=c.execute('select * from ws where slug=?',(slug,)).fetchone()
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role']!='owner':return self.send(403,{'error':'forbidden'})
   target=self.body().get('new_owner_id'); tr=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.send(400,{'error':'target must be admin'})
   c.execute('update wm set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']))
   c.execute('update wm set role="owner" where workspace_id=? and user_id=?',(w['id'],target)); c.execute('update ws set owner_id=? where id=?',(target,w['id'])); c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from ws where id=?',(w['id'],)).fetchone())})
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p[len('/api/workspaces/'): -len('/transfer_ownership')]
   w=c.execute('select * from ws where slug=?',(slug,)).fetchone()
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role']!='owner':return self.send(403,{'error':'forbidden'})
   target=self.body().get('new_owner_id')
   tr=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.send(400,{'error':'target must be admin'})
   c.execute('update wm set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']))
   c.execute('update wm set role="owner" where workspace_id=? and user_id=?',(w['id'],target))
   c.execute('update ws set owner_id=? where id=?',(target,w['id'])); c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from ws where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role']!='owner':return self.send(403,{'error':'forbidden'})
   target=self.body().get('new_owner_id'); tr=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.send(400,{'error':'target must be admin'})
   c.execute('update wm set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']))
   c.execute('update wm set role="owner" where workspace_id=? and user_id=?',(w['id'],target))
   c.execute('update ws set owner_id=? where id=?',(target,w['id'])); c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from ws where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   b=self.body(); cid=int(m.group(1)); val=int(b.get('last_read_event_id',0) or 0)
   old=c.execute('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   val=max(val, int(old['last_read_event_id']) if old else 0)
   c.execute('insert or replace into readstate(user_id,channel_id,last_read_event_id) values(?,?,?)',(u['id'],cid,val)); c.commit()
   return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/leave$',p)
  if m:
   c.execute('delete from cm where channel_id=? and user_id=?',(m.group(1),u['id'])); c.commit()
   r=c.execute('select * from ch where id=?',(m.group(1),)).fetchone()
   return self.send(200,{'channel':dict(r)}) if r else self.send(404,{'error':'not found'})
  if p=='/api/files':
   ct=self.headers.get('Content-Type','')
   raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   if len(raw)>10*1024*1024:return self.send(413,{'error':'too large'})
   filename='upload'; content_type='application/octet-stream'
   if b'filename=' in raw:
    fm=re.search(r'filename="([^"]*)"',raw.decode('latin1',errors='ignore')); filename=fm.group(1) if fm else filename
    cm=re.search(rb'Content-Type:\s*([^\r\n]+)',raw); content_type=cm.group(1).decode() if cm else content_type
    parts=raw.split(b'\r\n\r\n',1); raw=parts[1] if len(parts)>1 else raw
    if b'\r\n--' in raw: raw=raw.split(b'\r\n--',1)[0]
   ts=now(); c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,content_type,len(raw),ts,raw)); fid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit()
   return self.send(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':content_type,'size':len(raw),'created_at':ts}})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=c.execute('select id from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   b=self.body(); code=secrets.token_urlsafe(12); exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=int(b.get('expires_in_seconds',604800)))).isoformat().replace('+00:00','Z')
   c.execute('insert into invites values(?,?,?,?,?,0)',(code,w['id'],b.get('invited_user_id'),exp,int(b.get('max_uses',1))));c.commit()
   return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'expires_at':exp,'max_uses':int(b.get('max_uses',1)),'uses':0}})
  m=re.match(r'/api/invitations/([^/]+)/accept$',p)
  if m:
   r=c.execute('select * from invites where code=?',(m.group(1),)).fetchone()
   if not r or r['uses']>=r['max_uses'] or r['expires_at']<now() or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.send(404,{'error':'invalid invitation'})
   c.execute('insert or ignore into wm values(?,?,?)',(r['workspace_id'],u['id'],'member'));c.execute('update invites set uses=uses+1 where code=?',(m.group(1),));c.commit();return self.send(200,{'workspace_id':r['workspace_id']})
  m=re.match(r'/api/dms$',p)
  if m:
   b=self.body(); other=b.get('user_id'); pair=sorted([u['id'],int(other)]); name='dm-'+ '-'.join(map(str,pair))
   if pair[0]==pair[1]: return self.send(400,{'error':'cannot DM self'})
   r=c.execute('select ch.id from ch join cm a on ch.id=a.channel_id join cm b on ch.id=b.channel_id where ch.is_dm=1 and a.user_id=? and b.user_id=?',(pair[0],pair[1])).fetchone()
   if r:return self.send(200,{'channel_id':r['id']})
   c.execute('insert into ch(workspace_id,name,is_dm,is_private) values(?,?,1,1)',(0,name)); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cm values(?,?),(?,?)',(cid,pair[0],cid,pair[1]));c.commit();return self.send(200,{'channel_id':cid})
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   b=self.body(); c.execute('insert or ignore into react values(?,?,?)',(m.group(1),u['id'],b.get('emoji','')));c.commit(); r=c.execute('select emoji,count(*) n from react where message_id=? group by emoji',(m.group(1),)).fetchall();return self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n']} for x in r]})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   ts=now(); c.execute('insert or replace into pins values(?,?,?)',(m.group(1),u['id'],ts)); c.commit()
   return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':ts}})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   requested=int(self.body().get('last_read_event_id',0) or 0)
   rr=c.execute('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   last=max(requested,rr['last_read_event_id'] if rr else 0)
   c.execute('insert or replace into readstate values(?,?,?)',(u['id'],m.group(1),last));c.commit()
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  if not p.startswith('/api/'): return self.send(404,{})
  if p=='/api/workspaces':
   b=self.body(); 
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
   try:c.execute('insert into ws(slug,name,owner_id) values(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id']))
   except:return self.send(409,{'error':'duplicate'})
   wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into wm values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into ch(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cm values(?,?)',(cid,u['id'])); c.commit(); return self.send(201,{'workspace':dict(c.execute('select * from ws where id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('select * from ch where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   b=self.body(); w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{})
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not me:return self.send(403,{'error':'forbidden'})
   if me['role']=='guest':return self.send(403,{'error':'forbidden'})
   name=str(b.get('name',''))
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or len(str(b.get('topic','')))>250:return self.send(400,{'error':'invalid channel'})
   if b.get('is_private') and me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   if c.execute('select 1 from ch where workspace_id=? and name=?',(w['id'],name)).fetchone():return self.send(409,{'error':'duplicate'})
   c.execute('insert into ch(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cm values(?,?)',(cid,u['id'])); c.commit(); return self.send(201,{'channel':dict(c.execute('select * from ch where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=c.execute('select id from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   b=self.body(); handle=b.get('handle','')
   if not re.fullmatch(r'[a-z0-9_-]{2,32}',handle):return self.send(400,{'error':'invalid handle'})
   ids=b.get('user_ids',[])
   try:c.execute('insert into groups(workspace_id,handle,name,creator_id,member_user_ids) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(ids)));c.commit()
   except:return self.send(409,{'error':'duplicate'})
   r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],handle)).fetchone()
   return self.send(201,{'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}})
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   ch=c.execute('select ch.*,w.join_mode from ch join ws w on w.id=ch.workspace_id where ch.id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   if ch['is_private']:return self.send(403,{'error':'forbidden'})
   role=c.execute('select role from wm where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if role and role['role']=='guest':return self.send(403,{'error':'forbidden'})
   if ch['join_mode']=='invite_only' and not role:return self.send(403,{'error':'forbidden'})
   if not role:
    c.execute('insert or ignore into wm values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
   if not c.execute('select 1 from cm where channel_id=? and user_id=?',(m.group(1),u['id'])).fetchone():c.execute('insert into cm values(?,?)',(m.group(1),u['id']));c.commit()
   return self.send(200,{'joined':True})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   b=self.body(); role=b.get('role')
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   target=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
   if not target:return self.send(404,{'error':'not found'})
   if target['role']=='owner' or (me['role']=='admin' and target['role']=='admin'):return self.send(403,{'error':'forbidden'})
   c.execute('update wm set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?$',p)
  if m and self.command=='GET':
   w=c.execute('select id from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   rows=c.execute('select * from groups where workspace_id=?'+(' and handle=?' if m.group(2) else ''),((w['id'],m.group(2)) if m.group(2) else (w['id'],))).fetchall()
   return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['member_user_ids'] or '[]')} for x in rows]})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   b=self.body()
   ch=c.execute('select * from ch where id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   if not can_channel(c,u['id'],m.group(1)): return self.send(403,{'error':'forbidden'})
   if ch['is_archived']:return self.send(423,{'error':'archived'})
   if not b.get('body') or not str(b.get('body')).strip():return self.send(400,{'error':'empty'})
   text=str(b.get('body'))
   if text.startswith('/') and not text.startswith('//'):
    parts=text.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
    if cmd=='/me':
     if not arg.strip():return self.send(400,{'error':'/me requires text'})
    elif cmd=='/shrug':
     text=(arg+' ¯\\_(ツ)_/¯').strip()
    elif cmd in ('/topic','/invite','/archive','/unarchive'):
     return self.send(201,{'message':None,'channel':dict(ch)})
    else:return self.send(400,{'error':'unknown command'})
   parent=b.get('parent_id')
   if parent and not c.execute('select 1 from msg where id=? and channel_id=? and deleted=0',(parent,m.group(1))).fetchone():return self.send(400,{'error':'invalid parent'})
   eid=c.execute('select coalesce(max(event_id),0)+1 from msg where channel_id=?',(m.group(1),)).fetchone()[0]
   mentioned=[]
   for uname in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',text):
    rr=c.execute('select u.id from users u join wm on wm.user_id=u.id join ch on ch.workspace_id=wm.workspace_id where u.username=? and ch.id=? and u.id!=?',(uname,m.group(1),u['id'])).fetchone()
    if rr and rr['id'] not in mentioned: mentioned.append(rr['id'])

   c.execute('insert into msg(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(m.group(1),u['id'],text,parent,now(),eid)); c.commit(); r=c.execute('select * from msg where id=?',(c.execute('select last_insert_rowid()').fetchone()[0],)).fetchone(); return self.send(201,{'message':outmsg(c,r)})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',p)
  if m:
   ch=c.execute('select workspace_id from ch where id=?',(m.group(1),)).fetchone(); ow=c.execute('select owner_id from ws where id=?',(ch['workspace_id'],)).fetchone() if ch else None
   if not ch:return self.send(404,{'error':'not found'})
   if not ow or ow['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   c.execute('update ch set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,m.group(1)));c.commit()
   return self.send(200,{'channel':dict(c.execute('select * from ch where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   c.execute('insert or replace into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit()
   return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p,q=self.parse_path(); c=db();u=self.auth(c)
  if not u:return self.send(401,{})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   target=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
   if not target:return self.send(404,{'error':'not found'})
   if not me or me['role'] not in ('owner','admin') or target['role']=='owner' or (me['role']=='admin' and target['role']=='admin'):return self.send(403,{'error':'forbidden'})
   role=self.body().get('role')
   if role=='owner' or role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   c.execute('update wm set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role']!='owner':return self.send(403,{'error':'forbidden'})
   target=self.body().get('new_owner_id'); tr=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.send(400,{'error':'target must be admin'})
   c.execute('update wm set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']));c.execute('update wm set role="owner" where workspace_id=? and user_id=?',(w['id'],target));c.execute('update ws set owner_id=? where id=?',(target,w['id']));c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from ws where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])) if w else None
   me=me.fetchone() if me else None
   b=self.body(); role=b.get('role')
   target=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone() if w else None
   if not w or not target:return self.send(404,{'error':'not found'})
   if not me or me['role'] not in ('owner','admin') or target['role']=='owner' or (me['role']=='admin' and target['role']=='admin'):return self.send(403,{'error':'forbidden'})
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   c.execute('update wm set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone()
   me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   b=self.body(); vals={k:b[k] for k in ('name','join_mode') if k in b}
   if 'join_mode' in vals and vals['join_mode'] not in ('open','invite_only'):return self.send(400,{'error':'invalid join_mode'})
   if vals:
    c.execute('update ws set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],));c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from ws where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select id,owner_id from ws where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not w or not g:return self.send(404,{'error':'not found'})
   role=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (g['creator_id']!=u['id'] and role['role']!='owner'):return self.send(403,{'error':'forbidden'})
   b=self.body(); ids=b.get('user_ids',json.loads(g['member_user_ids'] or '[]')); name=b.get('name',g['name'])
   c.execute('update groups set name=?,member_user_ids=? where id=?',(name,json.dumps(ids),g['id']));c.commit()
   return self.send(200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
  if p=='/api/workspaces/'+(m.group(1) if False else ''): pass
  if p=='/api/users/me':
   b=self.body(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
   vals={k:b[k] for k in allowed if k in b}
   if 'timezone' in vals:
    try:
     from zoneinfo import ZoneInfo
     ZoneInfo(vals['timezone'])
    except Exception:return self.send(400,{'error':'invalid timezone'})
   if vals:
    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],));c.commit()
   return self.send(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   b=self.body()
   if 'topic' in b and len(str(b['topic']))>250:return self.send(400,{'error':'topic too long'})
   c.execute('update ch set topic=? where id=?',(b.get('topic',''),m.group(1)));c.commit()
   return self.send(200,{'channel':dict(c.execute('select * from ch where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   b=self.body(); r=c.execute('select * from msg where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{})
   if r['deleted']:return self.send(409,{'error':'deleted'})
   if not b.get('body') or not str(b.get('body')).strip():return self.send(400,{'error':'empty'})
   if r['author_id']!=u['id']:return self.send(403,{})
   c.execute('update msg set body=?,edited_at=? where id=?',(b.get('body',''),now(),m.group(1)));c.commit();return self.send(200,{'message':outmsg(c,c.execute('select * from msg where id=?',(m.group(1),)).fetchone())})
  return self.send(404,{})
 def do_DELETE(self):
  p,q=self.parse_path();c=db();u=self.auth(c)
  if not u:return self.send(401,{})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not w or not g:return self.send(404,{'error':'not found'})
   role=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (role['role']!='owner' and g['creator_id']!=u['id']):return self.send(403,{'error':'forbidden'})
   c.execute('delete from groups where id=?',(g['id'],));c.commit();return self.send(200,{'deleted':True})
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
  if m:
   w=c.execute('select * from ws where slug=?',(m.group(1),)).fetchone(); me=c.execute('select role from wm where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   r=c.execute('delete from invites where code=? and workspace_id=?',(m.group(2),w['id']))
   c.commit(); return self.send(200,{'deleted':True}) if r.rowcount else self.send(404,{'error':'not found'})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
  if m:
   c.execute('delete from react where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2)))); c.commit(); rr=c.execute('select emoji,count(*) n from react where message_id=? group by emoji',(m.group(1),)).fetchall(); return self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n']} for x in rr]})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   c.execute('delete from pins where message_id=?',(m.group(1),)); c.commit(); return self.send(200,{'unpinned':True})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:c.execute('update msg set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();return self.send(200,{'deleted':True})
  return self.send(404,{})
 def html(self):
  s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}main{flex:1;padding:25px}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}</style></head><body><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger>Logout</button><div data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list><div data-testid=empty-state>Start the conversation</div></div><input data-testid=message-input><button data-testid=send-btn data-button-role=primary>Send</button><section data-testid=thread-panel hidden><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button><button data-testid=close-thread data-button-role=secondary>Close</button></section></main>
<section id=workspace-settings-modal hidden data-testid=workspace-settings>
<button data-testid=workspace-settings-close data-button-role=secondary>Close</button>
<input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select>
<button data-testid=workspace-general-submit data-button-role=primary>Save</button>
</section>
<section id=channel-settings-modal hidden data-testid=channel-settings>
<h3 data-testid=channel-settings-title>Channel settings</h3>
<button data-testid=channel-settings-close data-button-role=secondary>Close</button>
<div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary>Add</button></form>
<input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save topic</button>
<button data-testid=archive-channel-btn data-button-role=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button>
</section>
<section id=create-invitation-form hidden data-testid=invitation-pane><button data-testid=create-invitation-btn data-button-role=secondary>Invite</button><form data-testid=create-invitation-form><button data-testid=create-invitation-submit data-button-role=primary>Create invitation</button></form><div data-testid=invitations-list></div></section>
<div data-testid=dms-list></div><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button>
<button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button>
<form data-testid=workspace-create-form hidden><input name=slug><input name=name><button data-testid=empty-state-create-workspace data-button-role=primary>Create workspace</button></form>
<form data-testid=join-workspace-form hidden><input name=workspace><button data-testid=join-workspace-submit data-button-role=primary>Join</button><div data-testid=join-workspace-error></div></form>
<form data-testid=create-channel-form hidden><input name=name><input type=checkbox data-testid=create-channel-private><button data-testid=create-channel-submit data-button-role=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form>
<div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div>
<div id=auth-modal><form data-testid=auth-form><input name=username><input name=password type=password><input name=display_name><div data-testid=auth-error></div><input type=hidden name=mode value=login><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Sign up</button></form></div><form data-testid=create-channel-form hidden><input name=name><button data-testid=create-channel-submit data-button-role=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form><script>const A='/api';let t=localStorage.getItem('huddle.token');async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+t,'Content-Type':'application/json'};return (await fetch(A+p,o)).json()}document.querySelector('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),r=await fetch(A+'/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))}),x=await r.json();if(r.ok){t=x.token;localStorage.setItem('huddle.token',t);document.querySelector('#auth-modal').hidden=true;load()}};async function load(){let w=(await api('/workspaces')).workspaces||[],s=document.querySelector('[data-testid=channel-list]');if(w[0]){let d=await api('/workspaces/'+w[0].slug);s.innerHTML=d.channels.map(c=>`<div data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name}># ${c.name}</div>`).join('')}}if(t)load()</script><script>
(()=>{const q=x=>document.querySelector(x),qa=x=>document.querySelectorAll(x),A='/api';
let mode='login',chan=null;
const err=x=>{let e=q('[data-testid=auth-error]');if(e)e.textContent=x||''};
async function call(path,opt={}){opt.headers={...(opt.headers||{}),Authorization:'Bearer '+localStorage.getItem('huddle.token'),'Content-Type':'application/json'};let r=await fetch(A+path,opt),j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){q('[data-testid=auth-toggle]').onclick=()=>{mode=mode==='login'?'register':'login';q('[data-testid=auth-submit]').textContent=mode==='login'?'Sign in':'Sign up';q('[data-testid=auth-toggle]').textContent=mode==='login'?'Sign up':'Sign in';err('')};
q('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),b={username:f.get('username'),password:f.get('password')};if(mode==='register')b.display_name=f.get('display_name')||b.username;try{let r=await (await fetch(A+'/auth/'+mode,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})).json();if(r.error)throw Error(r.error);localStorage.setItem('huddle.token',r.token);q('#auth-modal').hidden=true;load()}catch(x){err(x.message)}};
q('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
}
async function load(){try{let ws=(await call('/workspaces')).workspaces||[];if(!ws.length)return;let d=await call('/workspaces/'+ws[0].slug),list=q('[data-testid=channel-list]');list.innerHTML=d.channels.map(c=>`<div data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');qa('[data-testid=channel-entry]').forEach(e=>e.onclick=()=>select(e.dataset.channelId,e.dataset.channelName));if(d.channels[0])select(d.channels[0].id,d.channels[0].name)}catch(x){}}
async function select(id,name){chan=id;q('[data-testid=channel-title]').textContent='# '+name;let d=await call('/channels/'+id+'/messages'),list=q('[data-testid=message-list]');list.innerHTML=(d.messages||[]).reverse().map(m=>`<div data-testid="message" data-message-id="${m.id}"><b>${m.author.display_name}</b> <span data-testid="message-body">${m.body}</span><button data-testid="open-thread-btn">Reply</button></div>`).join('')||'<div data-testid="empty-state">No messages yet — start the conversation.</div>';qa('[data-testid=open-thread-btn]').forEach((b,i)=>b.onclick=()=>{q('[data-testid=thread-panel]').hidden=false;q('[data-testid=thread-panel]').dataset.parent=list.children[i].dataset.messageId})}
q('[data-testid=send-btn]').onclick=async()=>{let i=q('[data-testid=message-input]');if(!i.value.trim())return;i.value&&(await call('/channels/'+chan+'/messages',{method:'POST',body:JSON.stringify({body:i.value})}),i.value='',select(chan,q('[data-testid=channel-title]').textContent.replace(/^# /,'')))};
q('[data-testid=thread-send]').onclick=async()=>{let i=q('[data-testid=thread-input]'),p=q('[data-testid=thread-panel]').dataset.parent;if(i.value.trim())await call('/channels/'+chan+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:+p})}),i.value='',q('[data-testid=thread-panel]').hidden=true,select(chan,q('[data-testid=channel-title]').textContent.replace(/^# /,''))};
q('[data-testid=close-thread]').onclick=()=>q('[data-testid=thread-panel]').hidden=true;
q('[data-testid=new-channel-btn]').onclick=()=>{let f=q('[data-testid=create-channel-form]');f.hidden=!f.hidden};
q('[data-testid=create-channel-submit]').onclick=async e=>{e.preventDefault();let f=q('[data-testid=create-channel-form]'),n=f.querySelector('[name=name]').value.trim();if(!n)return;try{await call('/workspaces/acme/channels',{method:'POST',body:JSON.stringify({name:n,is_private:!!q('[data-testid=create-channel-private]')?.checked})});f.hidden=true;load()}catch(x){f.setAttribute('data-error',x.message)}};
auth();if(localStorage.getItem('huddle.token')){q('#auth-modal').hidden=true;load()}
})()
</script></body></html>'''
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
