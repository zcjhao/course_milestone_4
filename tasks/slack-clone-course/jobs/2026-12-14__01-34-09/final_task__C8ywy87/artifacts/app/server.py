import os,sys,json,re,sqlite3,hashlib,secrets,datetime,threading,base64,struct, socketserver, urllib.parse, mimetypes
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False,isolation_level=None); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000')
 c.execute('PRAGMA journal_mode=WAL'); c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS attachments(message_id INTEGER,file_id INTEGER UNIQUE);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0,created_at TEXT); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle)); CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));''')
 return c
def user(r): return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def ch(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def send(self,status,obj=None,headers=None):
  b=b'' if obj is None else json.dumps(obj,separators=(',',':')).encode()
  self.send_response(status)
  self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers()
  if b:self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def pathinfo(self):
  u=urllib.parse.urlparse(self.path); return u.path,urllib.parse.parse_qs(u.query)
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t:return None
  c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
 def member(self,cid,uid):
  c=db(); r=c.execute('SELECT c.*,m.user_id FROM channels c JOIN cmembers m ON m.channel_id=c.id WHERE c.id=? AND m.user_id=?',(cid,uid)).fetchone(); c.close(); return r
 def msgobj(self,r,c=None):
  c=c or db(); a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
  rr=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
  files=[dict(x) for x in c.execute('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN attachments a ON a.file_id=f.id WHERE a.message_id=?',(r['id'],))]
  return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr],'mentions':[],'event_id':r['event_id']}
 def require(self):
  u=self.auth()
  if not u:self.send(401,{'error':'unauthorized'})
  return u
 def ws_frame(self,obj):
  b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
  if n<126: h=bytes([0x81,n])
  elif n<65536: h=bytes([0x81,126])+struct.pack('!H',n)
  else: h=bytes([0x81,127])+struct.pack('!Q',n)
  self.wfile.write(h+b); self.wfile.flush()
 def websocket(self):
  p,q=self.pathinfo(); tok=q.get('token',[''])[0].replace('Bearer ','')
  c=db(); ok=c.execute('SELECT user_id FROM tokens WHERE token=?',(tok,)).fetchone()
  uid=ok['user_id'] if ok else None
  c.close()
  if not ok:self.send(401,{'error':'unauthorized'});return
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:self.send(400,{'error':'websocket required'});return
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
  while True:
   h=self.rfile.read(2)
   if len(h)<2:return
   op=h[0]&15; ln=h[1]&127
   if ln==126: ln=struct.unpack('!H',self.rfile.read(2))[0]
   elif ln==127: ln=struct.unpack('!Q',self.rfile.read(8))[0]
   masked=h[1]&128; mask=self.rfile.read(4) if masked else b''
   data=self.rfile.read(ln)
   if masked:data=bytes(x^mask[i%4] for i,x in enumerate(data))
   if op==8:return
   if op==9:
    self.wfile.write(b'\x8a'+bytes([len(data)])+data);self.wfile.flush();continue
   try: msg=json.loads(data.decode())
   except Exception: continue
   cid=int(msg.get('channel_id',0))
   c=db(); allowed=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone(); c.close()
   if not allowed:
    self.ws_frame({'type':'error','error':'forbidden','channel_id':cid}); continue
   if msg.get('type')=='subscribe':
    self.ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':0})
   elif msg.get('type')=='resume':
    self.ws_frame({'type':'resumed','channel_id':cid,'head_event_id':0})
 def do_GET(self):
  p,q=self.pathinfo();
  if p=='/api/ws': return self.websocket()
  c=db(); u=self.auth()
  if p=='/api/health': self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))}); return
  if p=='/': self.html(); return
  if p=='/api/auth/me':
   if not u:self.send(401,{'error':'unauthorized'})
   else:self.send(200,{'user':user(u)})
   return
  if p.startswith('/api/users/'):
   r=c.execute('SELECT * FROM users WHERE id=?',(p.split('/')[-1],)).fetchone(); self.send(200,{'user':user(r)}) if r else self.send(404,{'error':'not found'}); return
  if not u:self.send(401,{'error':'unauthorized'}); return
  if p=='/api/workspaces':
   rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); self.send(200,{'workspaces':[ws(x) for x in rows]}); return
  m=re.match(r'/api/workspaces/([^/]+)(?:/(.*))?$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   wm=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   tail=m.group(2)
   if not tail:
    if not wm:self.send(403,{'error':'forbidden'});return
    include=q.get('include_archived',['0'])[0] in ('1','true')
    rows=c.execute('SELECT c.* FROM channels c WHERE c.workspace_id=? AND (c.is_archived=0 OR ?) AND (c.is_private=0 OR EXISTS (SELECT 1 FROM cmembers x WHERE x.channel_id=c.id AND x.user_id=?))',(w['id'],include,u['id'])).fetchall()
    states=[]
    for x in rows:
     z=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
     states.append({'channel_id':x['id'],'last_read_event_id':z['last_read_event_id'] if z else 0,'unread_count':0,'mention_count':0})
    self.send(200,{'workspace':ws(w),'channels':[ch(x) for x in rows],'read_state':states});return
   if tail=='members':
    if not wm:self.send(403,{'error':'forbidden'});return
    self.send(200,{'members':[dict(x) for x in c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]});return
   if tail=='groups':
    rows=c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall()
    out=[]
    for g in rows: out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]})
    self.send(200,{'groups':out});return
   if tail=='invitations':
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):self.send(403,{});return
    rows=c.execute('SELECT code,workspace_id,invited_user_id,max_uses,uses,created_at FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses',(w['id'],)).fetchall();self.send(200,{'invitations':[dict(x) for x in rows]});return
  m=re.match(r'/api/channels/(\d+)(?:/(.*))?$',p)
  if m:
   cid=int(m.group(1)); tail=m.group(2) or ''; r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not r:self.send(404,{'error':'not found'});return
   if not self.member(cid,u['id']):self.send(403,{'error':'forbidden'});return
   if tail=='members': self.send(200,{'members':[user(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(cid,))]});return
   if tail=='pins':
    rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(cid,)).fetchall()
    self.send(200,{'pins':[{'message':self.msgobj(x,c),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None});return
   if tail=='read': self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}});return
   if tail=='messages':
    try:
     lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
     if lim<1 or lim>200 or (cur is not None and not cur.isdigit()): raise ValueError()
    except Exception:self.send(400,{'error':'invalid pagination'});return
    rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT ?',(cid,lim)).fetchall(); nxt=str(rows[-1]['id']) if len(rows)==lim else None; self.send(200,{'messages':[self.msgobj(x,c) for x in rows],'next_cursor':nxt});return
  if p=='/api/search':
   term=q.get('q',[''])[0]
   rows=c.execute("SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC LIMIT 50",(u['id'],'%'+term+'%')).fetchall()
   self.send(200,{'results':[self.msgobj(x,c) for x in rows],'next_cursor':None});return
  if p.startswith('/api/files/'):
   fid=p.split('/')[3]; r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at,data FROM files WHERE id=?',(fid,)).fetchone()
   if not r:self.send(404,{'error':'not found'});return
   if r['uploader_id']!=u['id'] and not c.execute('SELECT 1 FROM attachments a JOIN messages m ON m.id=a.message_id WHERE a.file_id=? AND m.deleted=0 AND EXISTS (SELECT 1 FROM cmembers cm WHERE cm.channel_id=m.channel_id AND cm.user_id=?)',(fid,u['id'])).fetchone():self.send(403,{'error':'forbidden'});return
   if p.endswith('/download'):
    data=r['data'] or b''; self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
   self.send(200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}});return
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   parent=int(m.group(1)); pr=c.execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
   if not pr:self.send(404,{'error':'not found'});return
   if not self.member(pr['channel_id'],u['id']):self.send(403,{'error':'forbidden'});return
   rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC LIMIT 200',(parent,)).fetchall()
   self.send(200,{'replies':[self.msgobj(x,c) for x in rows],'next_cursor':None});return
  self.send(404,{'error':'not found'})
 def do_POST(self):
  p,q=self.pathinfo(); c=db()
  if p=='/api/auth/register':
   try:
    b=self.body(); 
    if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8: raise ValueError()
    c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']));uid=c.execute('SELECT last_insert_rowid()').fetchone()[0];t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid));c.commit();r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();self.send(201,{'user':user(r),'token':t})
   except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'})
   except:self.send(400,{'error':'invalid'})
   return
  if p=='/api/auth/login':
   b=self.body();r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:self.send(401,{'error':'invalid credentials'});return
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id'],));c.commit();self.send(200,{'user':user(r),'token':t});return
  u=self.auth()
  if not u:self.send(401,{'error':'unauthorized'});return
  if p=='/api/files':
   ct=self.headers.get('Content-Type','')
   mpart=re.search(r'boundary=([^;]+)',ct)
   if not mpart:self.send(400,{'error':'multipart required'});return
   raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   boundary=('--'+mpart.group(1).strip('"')).encode()
   part=next((x for x in raw.split(boundary) if b'filename=' in x),None)
   if not part:self.send(400,{'error':'file required'});return
   hm=re.search(br'filename="([^"]*)"',part); filename=(hm.group(1).decode(errors='replace') if hm else 'upload')
   cm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I); ftype=(cm.group(1).decode() if cm else 'application/octet-stream')
   data=part.split(b'\r\n\r\n',1)[1].rsplit(b'\r\n',1)[0]
   if len(data)>10*1024*1024:self.send(413,{'error':'file too large'});return
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,ftype,len(data),now(),data));c.commit()
   r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=last_insert_rowid()').fetchone()
   self.send(201,{'file':dict(r)});return
  if p=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')): self.send(400,{'error':'invalid slug'}); return
   try:
    c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();self.send(201,{'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except:self.send(400,{'error':'invalid or duplicate'})
   return
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:self.send(404,{});return
   if not role or role['role']=='guest':self.send(403,{});return
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')) or ' ' in b.get('name','') or len(b.get('topic',''))>250: self.send(400,{'error':'invalid channel'}); return
   if b.get('is_private') and role['role'] not in ('owner','admin'): self.send(403,{'error':'forbidden'}); return
   try:
    c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();self.send(201,{'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except:self.send(409,{'error':'duplicate'})
   return
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   cid=int(m.group(1));r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not r:self.send(404,{});return
   existing=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
   if existing:self.send(200,{'channel':ch(r)});return
   if r['is_dm'] or r['is_private']:self.send(403,{'error':'forbidden'});return
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],u['id'])).fetchone()
   if role and role['role']=='guest':self.send(403,{'error':'forbidden'});return
   if w and w['join_mode']=='invite_only' and not role:self.send(403,{'error':'forbidden'});return
   c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(r['workspace_id'],u['id'],'member'));c.commit();self.send(200,{'channel':ch(r)});return
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   cid=int(m.group(1)); val=int(self.body().get('last_read_event_id',0)); old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); val=max(val,old['last_read_event_id'] if old else 0); c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,val)); c.commit(); self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}}); return
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   cid=int(m.group(1));r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not r:self.send(404,{});return
   if r['is_archived']: self.send(423,{'error':'archived'});return
   if not self.member(cid,u['id']):self.send(403,{});return
   b=self.body();body=b.get('body','')
   if not body.strip():self.send(400,{'error':'empty'});return
   if body.startswith('/') and not body.startswith('//'):
    parts=body.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): self.send(400,{'error':'unknown command'});return
    if cmd=='/me' and not arg.strip(): self.send(400,{'error':'text required'});return
    if cmd=='/shrug': body=(arg+' ¯\\_(ツ)_/¯').strip()
    if cmd=='/topic':
     if not arg or len(arg)>250:self.send(400,{'error':'invalid topic'});return
     c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,cid));c.commit();self.send(201,{'message':None,'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())});return
    if cmd in ('/archive','/unarchive'):
     r0=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
     if not r0 or c.execute('SELECT owner_id FROM workspaces WHERE id=?',(r0['workspace_id'],)).fetchone()['owner_id']!=u['id']:self.send(403,{});return
     c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='/archive' else 0,cid));c.commit();self.send(201,{'message':None,'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())});return
   eid=(c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM messages WHERE channel_id=?',(cid,)).fetchone()[0]);c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now(),eid));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();self.send(201,{'message':self.msgobj(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)});return
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   parent=int(m.group(1)); pr=c.execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
   if not pr:self.send(404,{'error':'not found'});return
   rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC LIMIT 200',(parent,)).fetchall();self.send(200,{'replies':[self.msgobj(x,c) for x in rows],'next_cursor':None});return
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   cid=int(m.group(1)); x=c.execute('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); last=x['last_read_event_id'] if x else 0; self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}});return
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   mid=int(m.group(1)); r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
   if not r:self.send(404,{'error':'not found'});return
   if not self.member(r['channel_id'],u['id']):self.send(403,{'error':'forbidden'});return
   emoji=self.body().get('emoji','')
   if not emoji:self.send(400,{'error':'emoji required'});return
   c.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji));c.commit(); rr=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall();self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr]});return
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   mid=int(m.group(1)); r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
   if not r:self.send(404,{'error':'not found'});return
   c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit();x=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone();self.send(200,{'pin':{'message_id':mid,'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}});return
  if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
   slug=p.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:self.send(404,{});return
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):self.send(403,{});return
   b=self.body(); code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); exp=now()
   c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses,created_at) VALUES(?,?,?,?,?,?)',(code,w['id'],target,exp,int(b.get('max_uses',1)),exp));c.commit()
   self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':int(b.get('max_uses',1)),'uses':0}});return
  if p.startswith('/api/invitations/') and p.endswith('/accept'):
   code=p.split('/')[3]; inv=c.execute('SELECT * FROM invitations WHERE code=? AND revoked=0',(code,)).fetchone()
   if not inv or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):self.send(404 if not inv or inv['uses']>=inv['max_uses'] else 403,{});return
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,));c.commit();self.send(200,{'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())});return
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   slug=m.group(1); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not role:self.send(403,{});return
   b=self.body(); handle=b.get('handle','').lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]{2,32}',handle) or not b.get('name'):self.send(400,{});return
   try:
    c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],handle,b['name'],u['id']));gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    for uid in b.get('user_ids',[]): c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(gid,int(uid)))
    c.commit(); self.send(201,{'group':{'id':gid,'handle':handle,'name':b['name'],'member_user_ids':[int(x) for x in b.get('user_ids',[])]}})
   except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'})
   return
  if p=='/api/dms':
   b=self.body();a=min(u['id'],int(b['user_id']));z=max(u['id'],int(b['user_id']));name=f'dm-{a}-{z}';r=c.execute('SELECT * FROM channels WHERE name=? AND is_dm=1',(name,)).fetchone()
   if not r:c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,name));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?),(?,?)',(cid,a,cid,z));c.commit()
   else:cid=r['id']
   self.send(200,{'channel_id':cid});return
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',p)
  if m:
   cid=int(m.group(1)); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not r:self.send(404,{});return
   if m.group(2)=='leave':
    c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']));c.commit();self.send(200,{'channel':ch(r)});return
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
   if w['owner_id']!=u['id']:self.send(403,{});return
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,cid));c.commit();self.send(200,{'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())});return
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p.split('/')[3];w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();b=self.body()
   if not w or w['owner_id']!=u['id']:self.send(403,{});return
   target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
   if not target or target['role']!='admin':self.send(400,{});return
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']));c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']));c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']));c.commit();self.send(200,{'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())});return
  self.send(404,{})
 def do_DELETE(self):
  p,q=self.pathinfo();u=self.auth();c=db()
  if not u:self.send(401,{});return
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m.group(1)),u['id'],urllib.parse.unquote(m.group(2))));c.commit();rr=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(int(m.group(1)),)).fetchall();self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr]});return
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:c.execute('DELETE FROM pins WHERE message_id=?',(int(m.group(1)),));c.commit();self.send(200,{'unpinned':True});return
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   cid=int(m.group(1)); val=int(self.body().get('last_read_event_id',0)); old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone();val=max(val,old['last_read_event_id'] if old else 0);c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,val));c.commit();self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}});return
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2).lstrip('@'))).fetchone() if w else None
   if not g:self.send(200,{'deleted':True});return
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (role['role'] not in ('owner',) and g['creator_id']!=u['id']):self.send(403,{});return
   c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],));c.execute('DELETE FROM groups WHERE id=?',(g['id'],));c.commit();self.send(200,{'deleted':True});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not role or role['role'] not in ('owner','admin'):self.send(403,{});return
   c.execute('UPDATE invitations SET revoked=1 WHERE workspace_id=? AND code=?',(w['id'],m.group(2)));c.commit();self.send(200,{'deleted':True});return
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   mid=int(m.group(1));r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not r or r['author_id']!=u['id']:self.send(403,{});return
   c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,));c.commit();self.send(200,{'deleted':True});return
  self.send(404,{})
 def do_PATCH(self):
  p,q=self.pathinfo();u=self.auth();c=db()
  if not u:self.send(401,{});return
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:self.send(404,{});return
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if w['owner_id']!=u['id'] and (not role or role['role'] not in ('owner','admin')):self.send(403,{});return
   b=self.body()
   if b.get('join_mode') not in (None,'open','invite_only'):self.send(400,{});return
   c.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(b.get('name'),b.get('join_mode'),w['id']));c.commit();self.send(200,{'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())});return

  if p=='/api/users/me':
   b=self.body(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in b.items() if k in allowed}
   if vals:
    if 'timezone' in vals and vals['timezone'] not in ('UTC','America/New_York','Europe/London','Asia/Tokyo'): self.send(400,{'error':'invalid timezone'});return
    if any(not isinstance(v,str) or len(v)>250 for v in vals.values()): self.send(400,{'error':'field too long'});return
    c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id']));c.commit()
   self.send(200,{'user':user(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())});return
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); target=int(m.group(2)); actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not actor or actor['role'] not in ('owner','admin'):self.send(403,{});return
   b=self.body(); role=b.get('role')
   if role not in ('admin','member','guest'):self.send(400,{});return
   old=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
   if not old:self.send(404,{});return
   if old['role']=='owner' or (actor['role']=='admin' and old['role']=='admin'):self.send(403,{});return
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target));c.commit();self.send(200,{'member':{'user_id':target,'role':role}});return
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2).lstrip('@'))).fetchone() if w else None
   if not g:self.send(404,{});return
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (role['role'] not in ('owner',) and g['creator_id']!=u['id']):self.send(403,{});return
   b=self.body(); c.execute('UPDATE groups SET name=? WHERE id=?',(b.get('name',g['name']),g['id']))
   if 'user_ids' in b:
    c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
    for uid in b['user_ids']: c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(g['id'],int(uid)))
   c.commit(); x=c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone(); self.send(200,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':[z['user_id'] for z in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(x['id'],))]}});return
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); target=int(m.group(2)); b=self.body()
   if not w:self.send(404,{'error':'not found'});return
   actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   old=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
   role=b.get('role')
   if not old or role not in ('admin','member','guest') or role=='owner':self.send(400,{'error':'invalid role'});return
   if not actor or actor['role'] not in ('owner','admin') or (actor['role']=='admin' and old['role'] in ('owner','admin')):self.send(403,{'error':'forbidden'});return
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target));c.commit()
   self.send(200,{'member':{'user_id':target,'role':role}});return
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   cid=int(m.group(1));b=self.body()
   if len(b.get('topic',''))>250:self.send(400,{'error':'topic too long'});return
   c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),cid));c.commit();self.send(200,{'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())});return
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   mid=int(m.group(1));r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not r or r['author_id']!=u['id']:self.send(403,{});return
   if r['deleted']:self.send(409,{'error':'deleted'});return
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(self.body().get('body',''),now(),mid));c.commit();self.send(200,{'message':self.msgobj(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)});return
  self.send(404,{})
 def html(self):
  b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}#app{display:flex;height:100vh}.side{width:250px;background:#3f0f45;color:#fff;padding:20px}.main{flex:1;padding:25px}.thread{width:300px;border-left:1px solid #ddd;padding:20px}button{border:0;padding:9px 14px;color:#fff;border-radius:3px;margin:3px}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}input{padding:9px;margin:4px}.msg{padding:12px;border-bottom:1px solid #eee}
</style></head><body><div id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><div data-testid=channel-list></div><div data-testid=dms-list></div><button data-button-role=secondary data-testid=new-channel-btn>New channel</button><button data-button-role=danger data-testid=logout-btn>Logout</button></aside><main class=main><div id=auth-modal data-testid=auth-modal><form data-testid=auth-form><input name=username><input name=password type=password><input name=display_name><button data-button-role=primary data-testid=auth-submit>Sign in</button><button type=button data-testid=auth-toggle>Sign up</button></form></div><form data-testid=workspace-create-form><input name=slug><input name=name><button data-button-role=primary data-testid=workspace-general-submit>Create workspace</button></form><form data-testid=join-workspace-form><input name=slug><button data-button-role=primary data-testid=join-workspace-submit>Join</button><span data-testid=join-workspace-error></span></form><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><button data-button-role=secondary data-testid=workspace-settings-btn>Workspace settings</button><button data-button-role=secondary data-testid=channel-settings-btn>Channel settings</button><div id=workspace-settings-modal><button data-button-role=secondary data-testid=workspace-settings-close>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div></div><div id=channel-settings-modal><h3 data-testid=channel-settings-title>Channel</h3><button data-button-role=secondary data-testid=channel-settings-close>Close</button><div data-testid=channel-members-list></div><div data-testid=channel-member-row></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-button-role=primary data-testid=channel-add-member-submit>Add</button></form><input data-testid=channel-topic-input><button data-button-role=primary data-testid=channel-topic-submit>Save topic</button><button data-button-role=danger data-testid=archive-channel-btn>Archive</button><button data-button-role=secondary data-testid=unarchive-channel-btn>Unarchive</button></div><div data-testid=message-list></div><form><input data-testid=message-input name=body><button data-button-role=primary data-testid=send-btn>Send</button></form><div id=create-channel-modal><form data-testid=create-channel-form><input name=name><input type=checkbox data-testid=create-channel-private><button data-button-role=primary data-testid=create-channel-submit>Create</button><button type=button data-button-role=secondary data-testid=create-channel-cancel>Cancel</button></form></div><section class=thread data-testid=thread-panel><button data-button-role=secondary data-testid=close-thread>Close</button><input data-testid=thread-input><button data-button-role=primary data-testid=thread-send>Reply</button></section><button data-button-role=secondary data-testid=create-invitation-btn>Invite</button><form id=create-invitation-form data-testid=create-invitation-form><button data-button-role=primary data-testid=create-invitation-submit>Create invitation</button></form><div data-testid=invitations-list></div><script>const T='huddle.token';let token=localStorage.getItem(T);function req(x,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+x,o).then(r=>r.json())}function load(){req('/workspaces').then(x=>(x.workspaces||[]).forEach(w=>{document.querySelector('[data-testid=workspace-header]').textContent=w.name;req('/workspaces/'+w.slug).then(y=>(y.channels||[]).forEach(c=>{let a=document.createElement('div');a.dataset.channelId=c.id;a.dataset.channelName=c.name;a.className='channel-entry';a.textContent='# '+c.name;document.querySelector('[data-testid=channel-list]').append(a)}))}))}document.querySelector('[data-testid=auth-form]').onsubmit=e=>{e.preventDefault();let f=new FormData(e.target),signup=document.querySelector('[data-testid=auth-toggle]').textContent==='Log in';req('/auth/'+(signup?'register':'login'),{method:'POST',body:JSON.stringify(Object.fromEntries(f))}).then(x=>{if(x.token){token=x.token;localStorage.setItem(T,x.token);load()}})};document.querySelector('[data-testid=auth-toggle]').onclick=e=>e.target.textContent=e.target.textContent==='Sign up'?'Log in':'Sign up';if(token)load()</script></main></div></body></html>'''

if __name__=='__main__':
 port=int(sys.argv[1]); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
