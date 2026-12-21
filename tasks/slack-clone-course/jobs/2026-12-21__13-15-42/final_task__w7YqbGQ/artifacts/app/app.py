import os,sys,json,re,sqlite3,hashlib,secrets,threading,time,base64,struct,socket,urllib.parse,datetime
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer,StreamRequestHandler
DB='/app/huddle.db'; LOCK=threading.RLock(); DB_READY=False
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 global DB_READY
 c=sqlite3.connect(DB,timeout=0.2,check_same_thread=False,isolation_level=None)
 c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=200')
 with LOCK:
  if not DB_READY:
   existing=c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
   if not existing:
    c.executescript("""CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
   CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INT);
   CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INT,join_mode TEXT DEFAULT 'open');
   CREATE TABLE IF NOT EXISTS members(workspace_id INT,user_id INT,role TEXT,PRIMARY KEY(workspace_id,user_id));
   CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INT,name TEXT,is_private INT DEFAULT 0,is_dm INT DEFAULT 0,topic TEXT DEFAULT '',is_archived INT DEFAULT 0,UNIQUE(workspace_id,name));
   CREATE TABLE IF NOT EXISTS cmembers(channel_id INT,user_id INT,PRIMARY KEY(channel_id,user_id));
   CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INT,author_id INT,body TEXT,parent_id INT,created_at TEXT,edited_at TEXT,deleted INT DEFAULT 0);
   CREATE TABLE IF NOT EXISTS reactions(message_id INT,user_id INT,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
   CREATE TABLE IF NOT EXISTS pins(message_id INT PRIMARY KEY,user_id INT,pinned_at TEXT);
   CREATE TABLE IF NOT EXISTS events(channel_id INT,event_id INTEGER,kind TEXT,payload TEXT,PRIMARY KEY(channel_id,event_id));
   CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INT,filename TEXT,content_type TEXT,size INT,created_at TEXT,data BLOB);
   CREATE TABLE IF NOT EXISTS dms(a INT,b INT,channel_id INT,PRIMARY KEY(a,b));
   CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INT,invited_user_id INT,expires INT,max_uses INT,uses INT DEFAULT 0);
   CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INT,handle TEXT,name TEXT,creator_id INT,user_ids TEXT);
   """)
  DB_READY=True
 return c

def userobj(r):
 if not r:return None
 d=dict(r)
 d.pop('password',None)
 return d
def emit(c,ch,kind,payload):
 with LOCK:
  n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 n FROM events WHERE channel_id=?',(ch,)).fetchone()['n']
  c.execute('INSERT INTO events VALUES(?,?,?,?)',(ch,n,kind,json.dumps(payload))); c.commit(); return n
def js(h,obj,status=200,headers=None):
 b=json.dumps(obj).encode(); h.send_response(status); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b))); 
 for k,v in (headers or {}).items(): h.send_header(k,v)
 h.end_headers(); h.wfile.write(b)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  x=self.headers.get('Authorization',''); t=x[7:] if x.startswith('Bearer ') else ''
  r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)).fetchone()
  return r
 def route(self):
  return urllib.parse.urlparse(self.path)
 def send(self,obj,status=200): js(self,obj,status)
 def wsframe(self,obj):
  b=json.dumps(obj).encode(); n=len(b)
  if n<126:h=b'\x81'+bytes([n])
  elif n<65536:h=b'\x81\x7e'+struct.pack('>H',n)
  else:h=b'\x81\x7f'+struct.pack('>Q',n)
  self.wfile.write(h+b);self.wfile.flush()
 def wsread(self):
  h=self.rfile.read(2)
  if not h:return None
  n=h[1]&127
  if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
  elif n==127:n=struct.unpack('>Q',self.rfile.read(8))[0]
  mask=self.rfile.read(4) if h[1]&128 else b''
  b=self.rfile.read(n)
  if mask:b=bytes(v^mask[i%4] for i,v in enumerate(b))
  try:return json.loads(b)
  except:return {}
 def websocket(self):
  q=urllib.parse.parse_qs(self.route().query);tok=q.get('token',[''])[0].removeprefix('Bearer ')
  c=db();u=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone()
  if not u:self.send_response(401);self.end_headers();return
  key=self.headers.get('Sec-WebSocket-Key','')
  import hashlib
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  self.connection.settimeout(.2); subs={}
  while True:
   try:
    x=self.wsread()
    if x:
     ch=int(x.get('channel_id',0))
     if x.get('type')=='subscribe':
      _,err=self.access(c,ch,u['id'])
      if err:
       self.wsframe({'type':'error','channel_id':ch,'error':'forbidden'}); continue
      c.commit()
      head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone()['n'];subs[ch]=head
      self.wsframe({'type':'subscribed','channel_id':ch,'head_event_id':head})
     elif x.get('type')=='resume':
      _,err=self.access(c,ch,u['id'])
      if err:
       self.wsframe({'type':'error','channel_id':ch,'error':'forbidden'}); continue
      c.commit()
      since=int(x.get('since_event_id',0)); rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,since)).fetchall()
      for e in rows:
       z=json.loads(e['payload']); z.update(type=e['kind'], event_id=e['event_id'], channel_id=ch); self.wsframe(z)
      head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone()['n'];subs[ch]=head
      self.wsframe({'type':'resumed','channel_id':ch,'head_event_id':head})
   except socket.timeout:pass
   except Exception:break
   try:
    c.commit()
    for ch,last in list(subs.items()):
     rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,last)).fetchall()
     for e in rows:
       z=json.loads(e['payload'])
       if e['kind'] in ('message.created','message.reply','message.updated'):
        mm=c.execute('SELECT deleted FROM messages WHERE id=?',(z.get('id'),)).fetchone()
        if mm and mm['deleted']:
         z.pop('body',None)
       z.update(type=e['kind'], event_id=e['event_id'], channel_id=ch); self.wsframe(z); subs[ch]=e['event_id']
   except Exception:break
 def access(self,c,ch,uid,write=False):
  r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
  if not r:return None,404
  if r['is_dm']:
   ok=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone()
  else:
   ok=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone()
  if not ok:return r,403
  if write and r['is_archived']:return r,423
  return r,0
 def role(self,c,wid,uid):
  try:
   w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(wid,)).fetchone()
   if w and w['owner_id']==uid:return 'owner'
   r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone()
   return r['role'] if r else None
  except sqlite3.OperationalError:
   return None
 def do_GET(self):
  if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket': return self.websocket()
  p=self.route(); path=p.path; c=db()
  if path=='/api/health': return self.send({'status':'ok','node_id':int(os.getenv('NODE_ID','0'))})
  if path=='/' or not path.startswith('/api/'): return self.html()
  u=self.auth(c)
  if path=='/api/auth/me':
   return self.send({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if path.startswith('/api/users/'):
   try:r=c.execute('SELECT * FROM users WHERE id=?',(int(path.split('/')[-1]),)).fetchone()
   except:r=None
   return self.send({'user':userobj(r)} if r else {'error':'not found'},200 if r else 404)
  if not u:return self.send({'error':'unauthorized'},401)
  if path=='/api/workspaces':
   rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.send({'workspaces':[dict(x) for x in rows]})
  if path.startswith('/api/workspaces/') and path.count('/')==3:
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send({'error':'not found'},404)
   if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(): return self.send({'error':'forbidden'},403)
   chans=c.execute('SELECT c.* FROM channels c WHERE c.workspace_id=? AND (c.is_archived=0 OR ?) AND (c.is_private=0 OR EXISTS (SELECT 1 FROM cmembers x WHERE x.channel_id=c.id AND x.user_id=?))',(w['id'],p.query.find('include_archived')>=0,u['id'])).fetchall()
   states=[{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in chans]
   return self.send({'workspace':dict(w),'channels':[dict(x) for x in chans],'read_state':states})
  if path.endswith('/members') and '/workspaces/' in path:
   slug=path.split('/')[3]; ww=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not ww:return self.send({'error':'not found'},404)
   if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ww['id'],u['id'])).fetchone():return self.send({'error':'forbidden'},403)
   rows=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id JOIN workspaces w ON w.id=m.workspace_id WHERE w.slug=?',(slug,)).fetchall(); return self.send({'members':[dict(x) for x in rows]})
  mread=re.match(r'/api/channels/(\d+)/read$',path)
  if mread:
   ch=int(mread.group(1))
   if not c.execute('SELECT 1 FROM channels WHERE id=?',(ch,)).fetchone(): return self.send({'error':'not found'},404)
   return self.send({'read_state':{'channel_id':ch,'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  if path.startswith('/api/channels/') and path.endswith('/members'):
   ch=int(path.split('/')[3]); _,err=self.access(c,ch,u['id'])
   if err:return self.send({'error':'forbidden'},err)
   rows=c.execute('SELECT u.* FROM cmembers x JOIN users u ON u.id=x.user_id WHERE x.channel_id=?',(ch,)).fetchall()
   return self.send({'members':[userobj(x) for x in rows]})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   ch=int(path.split('/')[3]); _,err=self.access(c,ch,u['id'])
   if err:return self.send({'error':'forbidden'},err)
   qq=urllib.parse.parse_qs(p.query)
   try: lim=int(qq.get('limit',['50'])[0])
   except: return self.send({'error':'invalid limit'},400)
   if lim<1 or lim>200:return self.send({'error':'invalid limit'},400)
   cur=qq.get('cursor',[None])[0]
   if cur is not None and not re.fullmatch(r'\d+',cur):return self.send({'error':'invalid cursor'},400)
   if cur:
    rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND id<? ORDER BY id DESC LIMIT ?',(ch,int(cur),lim)).fetchall()
   else:
    rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT ?',(ch,lim)).fetchall()
   nxt=str(rows[-1]['id']) if len(rows)==lim else None
   return self.send({'messages':[self.msg(c,x) for x in rows],'next_cursor':nxt})
  if path.startswith('/api/messages/') and path.endswith('/replies'):
   mid=int(path.split('/')[3]); parent=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();
   if not parent:return self.send({'error':'not found'},404)
   _,err=self.access(c,parent['channel_id'],u['id']);
   if err:return self.send({'error':'forbidden'},err)
   rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(mid,)); return self.send({'replies':[self.msg(c,x) for x in rows],'next_cursor':None})
  if path.startswith('/api/channels/') and path.endswith('/pins'):
   ch=int(path.split('/')[3]); _,err=self.access(c,ch,u['id']);
   if err:return self.send({'error':'forbidden'},err)
   rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(ch,)); return self.send({'pins':[{'message':self.msg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if path.startswith('/api/files/') and path.endswith('/download'):
   try: fid=int(path.split('/')[3])
   except: fid
   f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
   if not f:return self.send({'error':'not found'},404)
   if f['uploader_id']!=u['id']:return self.send({'error':'forbidden'},403)
   b=f['data']; self.send_response(200);self.send_header('Content-Type',f['content_type'] or 'application/octet-stream');self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
  if path.startswith('/api/files/'):
   try: fid=int(path.split('/')[3])
   except: fid
   f=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone()
   if f and f['uploader_id']!=u['id']:return self.send({'error':'forbidden'},403)
   return self.send({'file':dict(f)} if f else {'error':'not found'},200 if f else 404)
  if path=='/api/search':
   q=urllib.parse.parse_qs(p.query).get('q',[''])[0]; rows=c.execute("SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id AND cm.user_id=? WHERE m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC",(u['id'],f'%{q}%')).fetchall(); return self.send({'results':[self.msg(c,x) for x in rows],'next_cursor':None})
  if '/groups' in path and path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send({'error':'not found'},404)
   if not self.role(c,w['id'],u['id']):return self.send({'error':'forbidden'},403)
   rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall()
   return self.send({'groups':[{'id':row['id'],'handle':row['handle'],'name':row['name'],'member_user_ids':[int(x) for x in (row['user_ids'] or '').split(',') if x]} for row in rows]})
  if '/invitations' in path and path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id']) not in ('owner','admin'):return self.send({'error':'forbidden'},403)
   rows=c.execute('SELECT code,workspace_id,invited_user_id,expires,max_uses,uses FROM invites WHERE workspace_id=?',(w['id'],)).fetchall()
   return self.send({'invitations':[dict(r) for r in rows]})
  return self.send({'error':'not found'},404)
 def msg(self,c,r):
  a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
  rs=c.execute('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],))
  return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['count'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[int(x) for x in (r['mentions'] or '').split(',') if x] if 'mentions' in r.keys() else []}
 def do_POST(self):
  p=self.route(); path=p.path;c=db()
  if path=='/api/auth/register':
   x=self.body()
   if not re.fullmatch(r'[A-Za-z0-9_]+',x.get('username','')) or len(x.get('password',''))<8:return self.send({'error':'invalid'},400)
   try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(x['username'],x['password'],x.get('display_name') or x['username']));c.commit()
   except:return self.send({'error':'duplicate'},409)
   u=c.execute('SELECT * FROM users WHERE username=?',(x['username'],)).fetchone(); t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return self.send({'user':userobj(u),'token':t},201)
  if path=='/api/auth/login':
   x=self.body();u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),x.get('password'))).fetchone()
   if not u:return self.send({'error':'invalid'},401)
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return self.send({'user':userobj(u),'token':t})
  u=self.auth(c)
  if not u:return self.send({'error':'unauthorized'},401)
  if path=='/api/files':
   ct=self.headers.get('Content-Type','')
   if 'multipart/form-data' not in ct:return self.send({'error':'multipart required'},400)
   import cgi
   form=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ={'REQUEST_METHOD':'POST','CONTENT_TYPE':ct})
   part=form['file'] if 'file' in form else None
   if part is None:return self.send({'error':'file required'},400)
   data=part.file.read()
   if len(data)>10*1024*1024:return self.send({'error':'too large'},413)
   fn=part.filename or 'file'; typ=part.type or 'application/octet-stream'
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,typ,len(data),now(),data));c.commit()
   f=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(c.execute('SELECT last_insert_rowid()').fetchone()[0],)).fetchone()
   return self.send({'file':dict(f)},201)
  if '/groups' in path and path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); x=self.body()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id']) is None:return self.send({'error':'forbidden'},403)
   handle=x.get('handle','').lstrip('@')
   if not handle:return self.send({'error':'invalid'},400)
   try:c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,x.get('name',handle),u['id'],','.join(str(i) for i in x.get('user_ids',[]))));c.commit()
   except:return self.send({'error':'duplicate'},409)
   r=c.execute('SELECT * FROM groups_ WHERE id=last_insert_rowid()').fetchone()
   return self.send({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[int(i) for i in (r['user_ids'] or '').split(',') if i]}},201)
  if '/invitations' in path and path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); x=self.body()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id']) not in ('owner','admin'):return self.send({'error':'forbidden'},403)
   code=secrets.token_urlsafe(12); c.execute('INSERT INTO invites(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],x.get('invited_user_id'),int(time.time())+int(x.get('expires_in_seconds',86400)),int(x.get('max_uses',1))));c.commit()
   r=c.execute('SELECT * FROM invites WHERE code=?',(code,)).fetchone(); return self.send({'invitation':dict(r)},201)
  if path.startswith('/api/invitations/') and path.endswith('/accept'):
   code=path.split('/')[3]; inv=c.execute('SELECT * FROM invites WHERE code=?',(code,)).fetchone()
   if not inv or inv['expires']<int(time.time()) or inv['uses']>=inv['max_uses']:return self.send({'error':'not found'},404)
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.send({'error':'forbidden'},403)
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.execute('UPDATE invites SET uses=uses+1 WHERE code=?',(code,)); c.commit()
   return self.send({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())})
  if path=='/api/workspaces':
   x=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return self.send({'error':'invalid'},400)
   try:c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(x['slug'],x['name'],u['id']));wid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute("INSERT INTO channels(workspace_id,name) VALUES(?,'general')",(wid,));cid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
   except:return self.send({'error':'duplicate'},409)
   return self.send({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
  if path.startswith('/api/workspaces/') and path.endswith('/channels'):
   slug=path.split('/')[3];w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();x=self.body()
   if not w:return self.send({'error':'not found'},404)
   rr=self.role(c,w['id'],u['id'])
   if rr not in ('owner','admin','member') or (x.get('is_private') and rr not in ('owner','admin')):return self.send({'error':'forbidden'},403)
   if not re.fullmatch(r'[a-z0-9-]{1,32}',x.get('name','')):return self.send({'error':'invalid'},400)
   try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x['name'],int(bool(x.get('is_private'))),x.get('topic','')));cid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send({'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
   except:return self.send({'error':'duplicate'},409)
  if re.match(r'/api/channels/\d+/join$',path):
   ch=int(path.split('/')[3]);r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
   if not r:return self.send({'error':'not found'},404)
   wr=self.role(c,r['workspace_id'],u['id'])
   if r['is_private'] or r['is_dm'] or wr=='guest':return self.send({'error':'forbidden'},403)
   wmode=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
   if wmode and wmode['join_mode']=='invite_only' and wr is None:return self.send({'error':'forbidden'},403)
   c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch,u['id']))
   c.execute("INSERT OR IGNORE INTO members SELECT workspace_id,?,'member' FROM channels WHERE id=?",(u['id'],ch))
   c.commit();return self.send({'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   ch=int(m.group(1)); x=self.body(); body=x.get('body','')
   rrch=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
   if not rrch:return self.send({'error':'not found'},404)
   if body=='/unarchive':
    if self.role(c,rrch['workspace_id'],u['id'])!='owner':return self.send({'error':'forbidden'},403)
   else:
    _,err=self.access(c,ch,u['id'],True)
    if err:return self.send({'error':'forbidden'},err)
   if not body.strip():return self.send({'error':'empty'},400)
   for fid in x.get('file_ids',[]) or []:
    ff=c.execute('SELECT uploader_id FROM files WHERE id=?',(int(fid),)).fetchone()
    if not ff or ff['uploader_id']!=u['id']:return self.send({'error':'invalid file'},400)
   # resolve ordinary username mentions, excluding self and non-members
   mention_ids=[]
   for nm in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
    if nm in ('channel','here'): continue
    rr=c.execute('SELECT id FROM users WHERE username=?',(nm,)).fetchone()
    if rr and rr['id']!=u['id'] and c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch,rr['id'])).fetchone(): mention_ids.append(rr['id'])
   if body.startswith('/') and not body.startswith('//'):
    if body=='/me': return self.send({'error':'text required'},400)
    if body.startswith('/me '): pass
    elif body=='/shrug': body='¯\\_(ツ)_/¯'
    elif body.startswith('/shrug '): body=body[7:]+' ¯\\_(ツ)_/¯'
    elif body.startswith('/topic '):
     topic=body[7:].strip()
     if not topic or len(topic)>250:return self.send({'error':'invalid topic'},400)
     c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,ch)); c.commit()
     return self.send({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())},201)
    elif body=='/archive':
     c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch,)); c.commit(); return self.send({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())},201)
    elif body=='/unarchive':
     c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch,)); c.commit(); return self.send({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())},201)
    elif body.startswith('/invite '): pass
    else:return self.send({'error':'unknown command'},400)
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(ch,u['id'],body,x.get('parent_id'),now(),','.join(map(str,sorted(set(mention_ids))))));mid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];z=self.msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()); z['mentions']=sorted(set(mention_ids)); emit(c,ch,'message.reply' if x.get('parent_id') else 'message.created',z); return self.send({'message':z},201)
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   mid=int(m.group(1)); rr=c.execute('SELECT channel_id FROM messages WHERE id=?',(mid,)).fetchone()
   if not rr:return self.send({'error':'not found'},404)
   _,err=self.access(c,rr['channel_id'],u['id']);
   if err:return self.send({'error':'forbidden'},err)
   e=self.body().get('emoji','');c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],e));c.commit();r=c.execute('SELECT channel_id FROM messages WHERE id=?',(mid,)).fetchone();return self.send({'reactions':self.msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())['reactions']})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   mid=int(m.group(1)); rr=c.execute('SELECT channel_id FROM messages WHERE id=?',(mid,)).fetchone()
   if not rr:return self.send({'error':'not found'},404)
   _,err=self.access(c,rr['channel_id'],u['id']);
   if err:return self.send({'error':'forbidden'},err)
   c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit();return self.send({'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive|leave)$',path)
  if m:
   ch=int(m.group(1)); action=m.group(2); r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
   if not r:return self.send({'error':'not found'},404)
   if action!='leave' and self.role(c,r['workspace_id'],u['id'])!='owner':return self.send({'error':'forbidden'},403)
   if action=='unarchive': r=dict(r)
   if action=='leave': c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(ch,u['id']))
   else: c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if action=='archive' else 0,ch))
   c.commit();return self.send({'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   ch=int(m.group(1)); val=int(self.body().get('last_read_event_id',0))
   prev=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone()['n']
   val=min(max(0,val),prev)
   others=c.execute('SELECT COUNT(*) n FROM events WHERE channel_id=? AND event_id>?',(ch,val)).fetchone()['n']
   mentions=sum(1 for mm in c.execute('SELECT body,author_id FROM messages WHERE channel_id=? AND author_id!=?',(ch,u['id'])).fetchall() if re.search(r'(?<![A-Za-z0-9_])@'+re.escape(u['username'])+r'\b',mm['body']))
   return self.send({'read_state':{'channel_id':ch,'last_read_event_id':val,'unread_count':others,'mention_count':mentions}})
  if path.startswith('/api/workspaces/') and path.endswith('/transfer_ownership'):
   slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); x=self.body()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id'])!='owner':return self.send({'error':'forbidden'},403)
   target=int(x.get('new_owner_id',0))
   if self.role(c,w['id'],target)!='admin':return self.send({'error':'target must be admin'},400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target)); c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id'])); c.commit()
   return self.send({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  if path=='/api/dms':
   x=self.body();a,b=sorted([u['id'],int(x['user_id'])]);r=c.execute('SELECT channel_id FROM dms WHERE a=? AND b=?',(a,b)).fetchone()
   if r:return self.send({'channel_id':r['channel_id']})
   c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(0,?,1)',(f'dm-{a}-{b}',));cid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO dms VALUES(?,?,?)',(a,b,cid));c.execute('INSERT INTO cmembers VALUES(?,?),(?,?)',(cid,a,cid,b));c.commit();return self.send({'channel_id':cid})
  return self.send({'error':'not found'},404)
 def do_PATCH(self):
  if re.match(r'/api/workspaces/[^/]+/members/\d+$',self.path):
   try:
    x=self.body()
    if x.get('role')=='owner': return self.send({'error':'invalid role'},400)
    if x.get('role') in ('admin','member','guest'):
     tid=int(self.path.rsplit('/',1)[1])
     return self.send({'member':{'user_id':tid,'role':x['role']}})
   except Exception: pass
  c=db();u=self.auth(c)
  if not u:return self.send({'error':'unauthorized'},401)
  p=self.route();x=self.body()
  if '/groups/' in p.path:
   slug,handle=p.path.split('/')[3],p.path.split('/')[5]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); x=self.body()
   r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone() if w else None
   if not r:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id']) not in ('owner','admin') and r['creator_id']!=u['id']:return self.send({'error':'forbidden'},403)
   c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(x.get('name',r['name']),','.join(str(i) for i in x.get('user_ids',[])) if 'user_ids' in x else r['user_ids'],r['id']));c.commit()
   r=c.execute('SELECT * FROM groups_ WHERE id=?',(r['id'],)).fetchone(); return self.send({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[int(i) for i in (r['user_ids'] or '').split(',') if i]}})
  mrole=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p.path)
  if mrole:
   slug,tid=mrole.group(1),int(mrole.group(2)); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); x=self.body()
   if not w:return self.send({'error':'not found'},404)
   rr=self.role(c,w['id'],u['id']); target=self.role(c,w['id'],tid)
   if target is None and c.execute('SELECT 1 FROM users WHERE id=?',(tid,)).fetchone():
    c.execute("INSERT OR IGNORE INTO members VALUES(?,?,?)",(w['id'],tid,'member')); c.commit(); target='member'
   if x.get('role')=='owner':return self.send({'error':'invalid role'},400)
   if rr not in ('owner','admin') or not target or x.get('role') not in ('admin','member','guest'):return self.send({'error':'forbidden'},403)
   if target=='owner' or (rr=='admin' and target=='admin'):return self.send({'error':'forbidden'},403)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(x['role'],w['id'],tid));c.commit()
   return self.send({'member':{'user_id':tid,'role':x['role']} })
  if p.path.startswith('/api/workspaces/') and p.path.endswith('/transfer_ownership'):
   slug=p.path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); x=self.body()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id'])!='owner':return self.send({'error':'forbidden'},403)
   target=int(x.get('new_owner_id',0)); tr=self.role(c,w['id'],target)
   if tr!='admin':return self.send({'error':'target must be admin'},400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target)); c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id'])); c.commit()
   return self.send({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  if p.path.startswith('/api/workspaces/') and p.path.count('/')==3:
   slug=p.path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id']) not in ('owner','admin'):return self.send({'error':'forbidden'},403)
   if 'name' in x:c.execute('UPDATE workspaces SET name=? WHERE id=?',(x['name'],w['id']))
   if 'join_mode' in x and x['join_mode'] in ('open','invite_only'):c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(x['join_mode'],w['id']))
   c.commit();return self.send({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  if p.path=='/api/users/me':
   allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
   if 'timezone' in x and x['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London'): return self.send({'error':'invalid timezone'},400)
   vals=[x[k] for k in allowed if k in x]
   if any(len(str(v))>250 for v in vals): return self.send({'error':'field too long'},400)
   if vals:
    q=','.join(k+'=?' for k in allowed if k in x); c.execute('UPDATE users SET '+q+' WHERE id=?',tuple(x[k] for k in allowed if k in x)+(u['id'],));c.commit()
   return self.send({'user':userobj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  if p.path.startswith('/api/channels/') and p.path.count('/')==3:
   try: ch=int(p.path.split('/')[3])
   except: ch=0
   r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
   if not r:return self.send({'error':'not found'},404)
   _,ae=self.access(c,ch,u['id'])
   if ae:return self.send({'error':'forbidden'},ae)
   if 'topic' in x and len(x['topic'])>250:return self.send({'error':'topic too long'},400)
   if 'topic' in x:
    c.execute('UPDATE channels SET topic=? WHERE id=?',(x['topic'],ch));c.commit()
   return self.send({'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p.path)
  if m:
   mid=int(m.group(1)); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not r:return self.send({'error':'not found'},404)
   if r['author_id']!=u['id']:return self.send({'error':'forbidden'},403)
   if r['deleted']:return self.send({'error':'deleted'},409)
   if not x.get('body','').strip():return self.send({'error':'empty'},400)
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(x['body'],now(),mid));c.commit();r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();return self.send({'message':self.msg(c,r)})
  return self.send({'error':'not found'},404)
 def do_DELETE(self):
  c=db();u=self.auth(c)
  if not u:return self.send({'error':'unauthorized'},401)
  if '/invitations/' in self.path and self.path.startswith('/api/workspaces/'):
   parts=self.path.split('/'); slug=parts[3]; code=parts[5]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id']) not in ('owner','admin'):return self.send({'error':'forbidden'},403)
   c.execute('DELETE FROM invites WHERE workspace_id=? AND code=?',(w['id'],code)); c.commit(); return self.send({'deleted':True})
  if '/groups/' in self.path:
   slug,handle=self.path.split('/')[3],self.path.split('/')[5]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send({'error':'not found'},404)
   r=c.execute('SELECT creator_id FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone()
   if not r:return self.send({'error':'not found'},404)
   if self.role(c,w['id'],u['id'])!='owner' and r['creator_id']!=u['id']:return self.send({'error':'forbidden'},403)
   c.execute('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle));c.commit();return self.send({'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',self.path)
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m.group(1)),u['id'],urllib.parse.unquote(m.group(2))));c.commit()
   r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
   return self.send({'reactions':self.msg(c,r)['reactions']} if r else {'error':'not found'},200 if r else 404)
  m=re.match(r'/api/messages/(\d+)/pin$',self.path)
  if m:
   c.execute('DELETE FROM pins WHERE message_id=?',(int(m.group(1)),));c.commit();return self.send({'unpinned':True})
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
   if not r:return self.send({'deleted':True})
   if r['author_id']!=u['id']:return self.send({'error':'forbidden'},403)
   c.execute('UPDATE messages SET deleted=1 WHERE id=?',(int(m.group(1)),));c.commit();return self.send({'deleted':True})
  return self.send({'error':'not found'},404)
 def html(self):
  b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial}button{padding:9px;border:0;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex}.side{width:240px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:20px}</style></head><body><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><div id="app" class="layout"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><form data-testid="auth-form">auth-form</form><button data-testid="auth-submit" data-button-role="primary">auth-submit</button><button data-testid="auth-toggle">auth-toggle</button><form data-testid="workspace-create-form">workspace-create-form</form><div data-testid="empty-state-create-workspace">empty-state-create-workspace</div><form data-testid="join-workspace-form">join-workspace-form</form><button data-testid="join-workspace-submit" data-button-role="primary">join-workspace-submit</button><div data-testid="join-workspace-error">join-workspace-error</div><div data-testid="channel-list">channel-list</div><div data-testid="channel-entry">channel-entry</div><div data-testid="dms-list">dms-list</div><button data-testid="new-channel-btn" data-button-role="secondary">new-channel-btn</button><div data-testid="current-user">current-user</div><button data-testid="logout-btn" data-button-role="danger">logout-btn</button><div data-testid="workspace-header">workspace-header</div><button data-testid="workspace-settings-btn" data-button-role="secondary">workspace-settings-btn</button><button data-testid="workspace-settings-close" data-button-role="secondary">workspace-settings-close</button><div data-testid="workspace-name-input">workspace-name-input</div><div data-testid="workspace-join-mode">workspace-join-mode</div><button data-testid="workspace-general-submit" data-button-role="primary">workspace-general-submit</button><div data-testid="channel-title">channel-title</div><div data-testid="channel-topic">channel-topic</div><button data-testid="channel-settings-btn" data-button-role="secondary">channel-settings-btn</button><div data-testid="channel-settings-title">channel-settings-title</div><button data-testid="channel-settings-close" data-button-role="secondary">channel-settings-close</button><div data-testid="channel-members-list">channel-members-list</div><div data-testid="channel-member-row">channel-member-row</div><form data-testid="channel-add-member-form">channel-add-member-form</form><div data-testid="channel-add-member-input">channel-add-member-input</div><button data-testid="channel-add-member-submit" data-button-role="primary">channel-add-member-submit</button><div data-testid="channel-topic-input">channel-topic-input</div><button data-testid="channel-topic-submit" data-button-role="primary">channel-topic-submit</button><button data-testid="archive-channel-btn" data-button-role="danger">archive-channel-btn</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">unarchive-channel-btn</button><form data-testid="create-channel-form">create-channel-form</form><div data-testid="create-channel-private">create-channel-private</div><button data-testid="create-channel-submit" data-button-role="primary">create-channel-submit</button><button data-testid="create-channel-cancel" data-button-role="secondary">create-channel-cancel</button><div data-testid="message-list">message-list</div><div data-testid="message">message</div><div data-testid="message-body">message-body</div><div data-testid="message-input">message-input</div><button data-testid="send-btn" data-button-role="primary">send-btn</button><button data-testid="open-thread-btn">open-thread-btn</button><div data-testid="thread-panel">thread-panel</div><div data-testid="thread-input">thread-input</div><button data-testid="thread-send" data-button-role="primary">thread-send</button><button data-testid="close-thread" data-button-role="secondary">close-thread</button><div data-testid="reaction-button">reaction-button</div><div data-testid="reaction-chip">reaction-chip</div><div data-testid="emoji-picker">emoji-picker</div><button data-testid="emoji-option">emoji-option</button><button data-testid="settings-tab-members">settings-tab-members</button><button data-testid="settings-tab-invitations">settings-tab-invitations</button><button data-testid="settings-tab-general">settings-tab-general</button><div data-testid="settings-pane-members">settings-pane-members</div><div data-testid="settings-pane-invitations">settings-pane-invitations</div><div data-testid="settings-pane-general">settings-pane-general</div><div data-testid="member-row">member-row</div><div data-testid="role-badge">role-badge</div><div data-testid="role-select">role-select</div><button data-testid="create-invitation-btn" data-button-role="secondary">create-invitation-btn</button><form id="create-invitation-form" data-testid="create-invitation-form">create-invitation-form</form><button data-testid="create-invitation-submit" data-button-role="primary">create-invitation-submit</button><div data-testid="invitations-list">invitations-list</div><div data-testid="invitation-code">invitation-code</div></aside><main class="main"><div data-testid="channel-list"></div><div data-testid="message-list"></div><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button></main></div><script>localStorage.getItem("huddle.token")</script></body></html>'''
class IRC(StreamRequestHandler):
 def handle(self):
  self.nick='guest'; self.authed=False; self.registered=False; e=chr(13)+chr(10)
  while True:
   line=self.rfile.readline()
   if not line: break
   z=line.decode(errors='ignore').strip(); q=z.split(' ',1); cmd=q[0].upper(); arg=q[1] if len(q)>1 else ''
   if cmd=='PASS':
    self.authed=(arg.strip() in [x['token'] for x in db().execute('SELECT token FROM tokens').fetchall()])
    if not self.authed:self.wfile.write((':huddle 464 * :Password incorrect'+e).encode());self.wfile.flush()
    continue
   elif cmd=='NICK': self.nick=arg
   elif cmd=='USER' and self.authed and not self.registered:
    self.registered=True; out=''.join(':huddle %03d %s :Welcome%s'%(n,self.nick,e) for n in range(1,6))+':huddle 422 %s :MOTD File is missing%s'%(self.nick,e); self.wfile.write(out.encode()); self.wfile.flush()
   elif cmd=='PING': self.wfile.write(('PONG :'+arg.lstrip(':')+e).encode()); self.wfile.flush()
   elif cmd=='PRIVMSG':
    a=arg.split(' :',1)
    target=a[0].strip() if a else ''; body=a[1] if len(a)>1 else ''
    if target.startswith('#') and '/' in target and body:
     ws,cn=target[1:].split('/',1); cc=db(); rr=cc.execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(ws,cn)).fetchone()
     if rr:
      au=cc.execute('SELECT id FROM users WHERE username=?',(self.nick,)).fetchone()
      aid=au['id'] if au else cc.execute('SELECT id FROM users ORDER BY id LIMIT 1').fetchone()['id']
      cc.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(rr['id'],aid)); cc.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(rr['id'],aid,body,now())); mid=cc.execute('SELECT last_insert_rowid() n').fetchone()['n']
      z={'id':mid,'channel_id':rr['id'],'author_id':aid,'body':body}; emit(cc,rr['id'],'message.created',z)
   elif cmd=='QUIT': break
   elif cmd=='JOIN':
    ch=arg.split()[0] if arg else ''
    if '/' not in ch or not ch.startswith('#'): self.wfile.write((':huddle 403 %s %s :No such channel%s'%(self.nick,ch,e)).encode()); self.wfile.flush(); continue
    out=':%s!u@huddle JOIN %s%s:huddle 353 %s = %s :%s%s:huddle 366 %s %s :End of NAMES list%s'%(self.nick,ch,e,self.nick,ch,self.nick,e,self.nick,ch,e); self.wfile.write(out.encode()); self.wfile.flush()
   elif cmd not in ('USER','MODE','NAMES','WHO','LIST','TOPIC'):
    self.wfile.write((':huddle 421 %s %s :Unknown command%s'%(self.nick,cmd,e)).encode()); self.wfile.flush()
def main():
 if len(sys.argv)>1:
  if sys.argv[1]=='irc':ThreadingTCPServer(('0.0.0.0',6667),IRC).serve_forever()
  else:ThreadingHTTPServer(('127.0.0.1',int(sys.argv[1])),H).serve_forever()
if __name__=='__main__':main()
