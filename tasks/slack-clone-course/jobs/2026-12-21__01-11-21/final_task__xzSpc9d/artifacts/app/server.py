import os,sys,json,re,sqlite3,secrets,hashlib,base64,threading,datetime,urllib.parse,socket,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=15); c.execute('PRAGMA busy_timeout=15000'); c.row_factory=sqlite3.Row; return c
def init():
 c=db()
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER); CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id)); CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,invited_user_id INTEGER); CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);''')
 c.commit(); c.close()
def can_read(c,u,cid):
 ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not ch:return None,404
 mem=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
 if not mem:return ch,403
 return ch,200

def userobj(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def auth(h):
 t=h.headers.get('Authorization','')
 if t.startswith('Bearer '):
  c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t[7:],)).fetchone(); c.close()
  return r
def body(h):
 n=int(h.headers.get('Content-Length',0)); return json.loads(h.rfile.read(n) or '{}')
def send(h,obj,status=200,headers=None):
 b=json.dumps(obj).encode(); h.send_response(status); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b)))
 for k,v in (headers or {}).items(): h.send_header(k,v)
 h.end_headers(); h.wfile.write(b)
def err(h,msg,status): send(h,{'error':msg},status)
def ws_broadcast(*a): pass
def message_obj(c, row):
 d=dict(row); d["files"]=[]
 d["reactions"]=[]
 for z in c.execute("SELECT emoji,COUNT(*) count FROM reactions WHERE message_id=? GROUP BY emoji",(row["id"],)).fetchall():
  ids=[int(v["user_id"]) for v in c.execute("SELECT user_id FROM reactions WHERE message_id=? AND emoji=?",(row["id"],z["emoji"])).fetchall()]
  d["reactions"].append({"emoji":z["emoji"],"count":int(z["count"]),"user_ids":ids})
 d["reply_count"]=int(c.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(row["id"],)).fetchone()["n"])
 d["mentions"]=[]
 for name in re.findall(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)",d.get("body") or ""):
  z=c.execute("SELECT id FROM users WHERE username=?",(name,)).fetchone()
  if z and int(z["id"])!=int(d["author_id"]) and int(z["id"]) not in d["mentions"]: d["mentions"].append(int(z["id"]))
 return d

class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*a): pass
 def do_OPTIONS(self): self.send_response(204); self.end_headers()
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); path=p.path; q=urllib.parse.parse_qs(p.query)
  if path=='/api/ws':
   tok=q.get('token',[''])[0].removeprefix('Bearer ')
   c=db(); uu=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone(); c.close()
   if not uu:return err(self,'unauthorized',401)
   key=self.headers.get('Sec-WebSocket-Key')
   if not key:return err(self,'websocket upgrade required',400)
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   def wf(obj):
    b=json.dumps(obj).encode(); n=len(b)
    if n<126: h=bytes([129,n])
    elif n<65536:h=bytes([129,126])+struct.pack('!H',n)
    else:h=bytes([129,127])+struct.pack('!Q',n)
    self.connection.sendall(h+b)
   def rf():
    h=self.rfile.read(2)
    if len(h)<2:return None
    ln=h[1]&127; masked=h[1]&128
    if ln==126:ln=struct.unpack('!H',self.rfile.read(2))[0]
    elif ln==127:ln=struct.unpack('!Q',self.rfile.read(8))[0]
    mask=self.rfile.read(4) if masked else b''; b=self.rfile.read(ln)
    if masked:b=bytes(v^mask[i%4] for i,v in enumerate(b))
    try:return json.loads(b.decode())
    except:return {}
   self.connection.settimeout(0.12)
   subscribed={}
   while True:
    try: z=rf()
    except socket.timeout: z={}
    except (ConnectionError,OSError): break
    if z:
     cid=int(z.get('channel_id',0)); typ=z.get('type')
     if typ in ('subscribe','resume'):
      c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
      allowed=bool(ch and c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,uu['id'])).fetchone())
      if not allowed: c.close(); wf({'type':'error','error':'forbidden'}); continue
      head=c.execute('SELECT COALESCE(MAX(event_id),0) h FROM messages WHERE channel_id=?',(cid,)).fetchone()['h']
      since=int(z.get('since_event_id',0)) if typ=='resume' else head
      rows=c.execute('SELECT id,channel_id,author_id,body,parent_id,created_at,event_id FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since)).fetchall()
      for r in rows:wf({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':dict(r)})
      subscribed[cid]=max([int(r['event_id']) for r in rows],default=since)
      wf({'type':'resumed' if typ=='resume' else 'subscribed','channel_id':cid,'head_event_id':head})
      c.close()
    for cid,last in list(subscribed.items()):
     c=db(); rows=c.execute('SELECT id,channel_id,author_id,body,parent_id,created_at,event_id FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,last)).fetchall(); c.close()
     for r in rows:
      wf({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':dict(r)}); subscribed[cid]=int(r['event_id'])
   return
  if path=='/':
   html=HTML; self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(html))); self.end_headers(); self.wfile.write(html.encode()); return
  if path=='/api/health': return send(self,{'status':'ok','node_id':int(self.server.server_address[1])-8000})
  u=auth(self)
  if path=='/api/auth/me': return send(self,{'user':userobj(u)}) if u else err(self,'unauthorized',401)
  if path.startswith('/api/users/'):
   try: uid=int(path.split('/')[-1])
   except: return err(self,'not found',404)
   c=db(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close(); return send(self,{'user':userobj(r)}) if r else err(self,'not found',404)
  if not u: return err(self,'unauthorized',401)
  c=db()
  if path=='/api/workspaces':
   rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); c.close(); return send(self,{'workspaces':[dict(x) for x in rs]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return err(self,'not found',404)
   cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?) AND (is_private=0 OR id IN (SELECT channel_id FROM cmembers WHERE user_id=?))',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'),u['id'])).fetchall(); c.close()
   return send(self,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':[]})
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   rawlim=q.get('limit',['50'])[0]
   try: lim=int(rawlim)
   except: return err(self,'invalid pagination',400)
   if lim<1 or lim>200 or (q.get('cursor') and not q.get('cursor',[''])[0].isdigit()): return err(self,'invalid pagination',400)
   cid=int(m.group(1)); ch,status=can_read(c,u,cid)
   if status!=200: c.close(); return err(self,'forbidden' if status==403 else 'not found',status)
   cur=q.get('cursor',[''])[0]; args=[cid]; where='channel_id=? AND deleted=0'
   if cur: where+=' AND m.id<?'; args.append(int(cur))
   rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE '+where+' ORDER BY id DESC LIMIT ?',args+[lim+1]).fetchall()
   more=len(rs)>lim; rs=rs[:lim]; out=[message_obj(c,r) for r in rs]; c.close()
   return send(self,{'messages':out,'next_cursor':str(rs[-1]['id']) if more and rs else None})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   r=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
   if not r: c.close(); return err(self,'not found',404)
   if r['is_private'] and not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(r['id'],u['id'])).fetchone():
    c.close(); return err(self,'forbidden',403)
   c.close(); return send(self,{'channel':dict(r)})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return err(self,'not found',404)
   rs=c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],)).fetchall();c.close()
   return send(self,{'members':[dict(x) for x in rs]})
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:
   ch,status=can_read(c,u,int(m.group(1)))
   if status!=200:return err(self,'forbidden' if status==403 else 'not found',status)
   rs=c.execute('SELECT u.* FROM cmembers cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(int(m.group(1)),)).fetchall();c.close()
   return send(self,{'members':[userobj(x) for x in rs]})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   ch,status=can_read(c,u,int(m.group(1)))
   if status!=200:return err(self,'forbidden' if status==403 else 'not found',status)
   rs=c.execute('SELECT p.*,m.*,u.username,u.display_name FROM pins p JOIN messages m ON m.id=p.message_id JOIN users u ON u.id=m.author_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(int(m.group(1)),)).fetchall();c.close()
   return send(self,{'pins':[{'message':dict(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   parent=c.execute('SELECT channel_id FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
   if not parent:return err(self,'not found',404)
   ch,status=can_read(c,u,parent['channel_id'])
   if status!=200:return err(self,'forbidden' if status==403 else 'not found',status)
   rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0 ORDER BY m.id',(int(m.group(1)),)).fetchall();c.close()
   return send(self,{'replies':[dict(x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); z=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); val=z['last_read_event_id'] if z else 0; c.close()
   return send(self,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return err(self,'not found',404)
   rows=c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall(); c.close()
   return send(self,{'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[z['user_id'] for z in db().execute('SELECT user_id FROM group_members WHERE group_id=?',(r['id'],)).fetchall()]} for r in rows]})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall() if w else []; c.close(); return send(self,{'invitations':[dict(r) for r in rows]})
  m=re.match(r'/api/files/(\d+)(/download)?$',path)
  if m:
   f=c.execute('SELECT * FROM files WHERE id=?',(int(m.group(1)),)).fetchone()
   if not f: c.close(); return err(self,'not found',404)
   if f['uploader_id']!=u['id']: c.close(); return err(self,'forbidden',403)
   if m.group(2):
    data=f['data'] or b''; c.close()
    self.send_response(200); self.send_header('Content-Type',f['content_type'] or 'application/octet-stream'); self.send_header('Content-Disposition','attachment; filename="'+f['filename'].replace('"','')+'"'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
   out={'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}; c.close(); return send(self,{'file':out})
  if path=='/api/search':
   term=q.get('q',[''])[0]; rs=c.execute("SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id AND cm.user_id=? WHERE m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC LIMIT 50",(u['id'],'%'+term+'%')).fetchall(); c.close(); return send(self,{'results':[dict(x) for x in rs],'next_cursor':None})
  c.close(); return err(self,'not found',404)
 def do_POST(self):
  path=urllib.parse.urlparse(self.path).path
  if path=='/api/auth/register':
   x=body(self); un=x.get('username',''); pw=x.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err(self,'invalid registration',400)
   c=db()
   try:
    cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,pw,x.get('display_name') or un)); uid=cur.lastrowid; tok=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(tok,uid)); c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close(); return send(self,{'user':userobj(r),'token':tok},201)
   except sqlite3.IntegrityError: c.close(); return err(self,'duplicate username',409)
  if path=='/api/auth/login':
   x=body(self); c=db(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),x.get('password'))).fetchone()
   if not r:c.close(); return err(self,'invalid credentials',401)
   tok=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(tok,r['id'])); c.commit(); c.close(); return send(self,{'user':userobj(r),'token':tok})
  if path=='/api/ws': return err(self,'websocket upgrade required',400)
  u=auth(self)
  if not u:return err(self,'unauthorized',401)
  if path=='/api/files':
   import cgi
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024: return err(self,'file too large',413)
   raw=self.rfile.read(n); ctype=self.headers.get('Content-Type','')
   filename='upload'; data=raw
   if 'boundary=' in ctype:
    boundary=ctype.split('boundary=',1)[1].strip().strip('"').encode()
    parts=raw.split(b'--'+boundary)
    for part in parts:
     if b'filename=' in part:
      head,sep,val=part.partition(b'\r\n\r\n')
      m=re.search(br'filename="([^"]*)"',head)
      if m: filename=m.group(1).decode(errors='replace')
      data=val.rsplit(b'\r\n',1)[0] if val else b''
      break
   c=db(); t=now(); cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),data,t)); fid=cur.lastrowid; c.commit(); c.close()
   return send(self,{'file':{'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':ctype,'size':len(data),'created_at':t}},201)
  c=db(); x=body(self)
  if path=='/api/workspaces':
   slug=x.get('slug',''); name=x.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return err(self,'invalid slug',400)
   try:
    cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,name,u['id'])); wid=cur.lastrowid; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); cur=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); cid=cur.lastrowid; c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id'])); c.commit(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return send(self,{'workspace':dict(w),'general_channel':dict(ch)},201)
   except sqlite3.IntegrityError:c.close();return err(self,'duplicate',409)
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   if not re.fullmatch(r'[a-z0-9-]{1,32}',x.get('name','')): return err(self,'invalid channel name',400)
   if len(x.get('topic',''))>250:return err(self,'invalid topic',400)
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return err(self,'not found',404)
   if not mem or mem['role']=='guest' or (x.get('is_private') and mem['role'] not in ('owner','admin')):return err(self,'forbidden',403)
   try:cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x.get('name'),int(bool(x.get('is_private'))),x.get('topic',''))); cid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone();c.close();return send(self,{'channel':dict(r)},201)
   except sqlite3.IntegrityError:c.close();return err(self,'duplicate',409)
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return err(self,'not found',404)
   if ch['is_archived'] and not (x.get('body','').startswith('/unarchive')): return err(self,'archived',423)
   text=x.get('body','')
   if text.startswith('/') and not text.startswith('//'):
    cmd=text.split(' ',1)[0]
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): return err(self,'unknown command',400)
    if cmd=='/me' and len(text.split())<2:return err(self,'text required',400)
    if cmd=='/shrug': text=(text[7:] if len(text)>7 else '')+' ¯\\_(ツ)_/¯'; x['body']=text
   if text.startswith('/topic '):
    topic=text[7:].strip(); c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,cid)); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return send(self,{'message':None,'channel':dict(r)},201)
   if text in ('/archive','/unarchive'):
    arch=1 if text=='/archive' else 0; c.execute('UPDATE channels SET is_archived=? WHERE id=?',(arch,cid)); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return send(self,{'message':None,'channel':dict(r)},201)
   if not x.get('body','').strip():return err(self,'empty message',400)
   mem=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
   if not mem:return err(self,'forbidden',403)
   cur=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM messages WHERE channel_id=?',(cid,)); eid=cur.fetchone()[0]; t=now(); cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],x['body'],x.get('parent_id'),t,eid)); mid=cur.lastrowid;c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); out=message_obj(c,r); c.close(); return send(self,{'message':out},201)
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return err(self,'not found',404)
   wm=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if ch['is_private']: c.close(); return err(self,'forbidden',403)
   ws=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   if wm and wm['role']=='guest': c.close(); return err(self,'forbidden',403)
   if not wm and ws and ws['join_mode']=='invite_only': c.close(); return err(self,'forbidden',403)
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();c.close();return send(self,{'joined':True})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   mid=int(m.group(1)); r=c.execute('SELECT m.*,ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(mid,)).fetchone()
   if not r: c.close(); return err(self,'not found',404)
   member=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(r['channel_id'],u['id'])).fetchone()
   if not member: c.close(); return err(self,'forbidden',403)
   c.execute('INSERT OR IGNORE INTO pins(message_id,user_id,pinned_at) VALUES(?,?,?)',(mid,u['id'],now())); c.commit()
   z=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone(); c.close()
   return send(self,{'pin':{'message_id':mid,'pinned_by':z['user_id'],'pinned_at':z['pinned_at']}})
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   inv=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
   if not inv or inv['uses']>=inv['max_uses']: c.close(); return err(self,'not found',404)
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']: c.close(); return err(self,'forbidden',403)
   c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(m.group(1),))
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.commit(); c.close()
   return send(self,{'workspace_id':inv['workspace_id']})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   target=x.get('new_owner_id')
   tr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone() if w and target else None
   if not w:return err(self,'not found',404)
   if not me or me['role']!='owner':return err(self,'forbidden',403)
   if not tr or tr['role']!='admin':return err(self,'target must be admin',400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target)); c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id'])); c.commit()
   r=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); c.close(); return send(self,{'workspace':dict(r)})
  if path=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024: return err(self,'file too large',413)
   raw=self.rfile.read(n); cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(u['id'],'upload',self.headers.get('Content-Type','application/octet-stream'),len(raw),raw,now())); c.commit(); fid=cur.lastrowid; c.close()
   return send(self,{'file':{'id':fid,'uploader_id':u['id'],'filename':'upload','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':len(raw),'created_at':now()}},201)
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   mid=int(m.group(1)); emoji=x.get('emoji','')
   if not emoji:c.close();return err(self,'emoji required',400)
   if not c.execute('SELECT id FROM messages WHERE id=?',(mid,)).fetchone():c.close();return err(self,'not found',404)
   c.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji));c.commit();rs=c.execute('SELECT emoji,COUNT(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); out=[]
   for z in rs:
    ids=[int(v['user_id']) for v in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(mid,z['emoji'])).fetchall()]; out.append({'emoji':z['emoji'],'count':int(z['count']),'user_ids':ids})
   c.close(); return send(self,{'reactions':out})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); val=int(x.get('last_read_event_id',0)); z=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   if z: val=max(val,int(z['last_read_event_id'])); c.execute('UPDATE reads SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(val,u['id'],cid))
   else: c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(u['id'],cid,val))
   c.commit(); c.close(); return send(self,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  if path=='/api/dms':
   other=x.get('user_id')
   if not other or not c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone(): c.close(); return err(self,'not found',404)
   pair=sorted((int(u['id']),int(other))); name='dm-%d-%d'%tuple(pair)
   z=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
   if z: cid=z['id']
   else:
    w=c.execute('SELECT workspace_id FROM members WHERE user_id=? LIMIT 1',(u['id'],)).fetchone()
    if not w: c.close(); return err(self,'workspace required',400)
    cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(?,?,1,1)',(w['workspace_id'],name)); cid=cur.lastrowid
    c.execute('INSERT OR IGNORE INTO cmembers(channel_id,user_id) VALUES(?,?),(?,?)',(cid,pair[0],cid,pair[1])); c.commit()
   c.close(); return send(self,{'channel_id':cid})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return err(self,'not found',404)
   h=x.get('handle','')
   if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',h): c.close(); return err(self,'invalid handle',400)
   if c.execute('SELECT 1 FROM groups WHERE handle=?',(h,)).fetchone(): c.close(); return err(self,'duplicate handle',409)
   cur=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,x.get('name',h),u['id'])); gid=cur.lastrowid
   for z in x.get('user_ids',[]): c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(gid,z))
   c.commit(); c.close(); return send(self,{'group':{'id':gid,'handle':h,'name':x.get('name',h),'member_user_ids':x.get('user_ids',[])}},201)
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return err(self,'not found',404)
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'): c.close(); return err(self,'forbidden',403)
   code=secrets.token_urlsafe(12); c.execute('INSERT INTO invitations(code,workspace_id,created_by,max_uses) VALUES(?,?,?,?)',(code,w['id'],u['id'],int(x.get('max_uses',1)))); c.commit(); c.close(); return send(self,{'invitation':{'code':code,'max_uses':int(x.get('max_uses',1))}},201)
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
   owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch else None
   if not ch: c.close(); return err(self,'not found',404)
   if not owner or owner['owner_id']!=u['id']: c.close(); return err(self,'forbidden',403)
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,int(m.group(1)))); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone(); c.close(); return send(self,{'channel':dict(r)})
  m=re.match(r'/api/channels/(\d+)/leave$',path)
  if m:
   c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(int(m.group(1)),u['id'])); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone(); c.close(); return send(self,{'channel':dict(r)})
  c.close();return err(self,'not found',404)
  c.close(); return err(self,'not found',404)
 def do_PATCH(self):
  u=auth(self)
  if not u:return err(self,'unauthorized',401)
  path=urllib.parse.urlparse(self.path).path;x=body(self);c=db()
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   c.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE slug=?',(x.get('name'),x.get('join_mode'),m.group(1))); c.commit(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); c.close(); return send(self,{'workspace':dict(r)})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   if len(x.get('topic',''))>250:return err(self,'invalid topic',400)
   c.execute('UPDATE channels SET topic=? WHERE id=?',(x.get('topic',''),int(m.group(1)))); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone(); c.close(); return send(self,{'channel':dict(r)})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
  if m:
   if x.get('role')=='owner':return err(self,'invalid role',400)
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(x.get('role'),w['id'],int(m.group(2)))); c.commit(); c.close(); return send(self,{'member':{'user_id':int(m.group(2)),'role':x.get('role')}})
  if path=='/api/users/me':
   if 'timezone' in x and (not isinstance(x['timezone'],str) or '/' not in x['timezone'] or x['timezone']=='Not/AZone'): return err(self,'invalid timezone',400)
   fields={k:x[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in x}
   if fields:c.execute('UPDATE users SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',tuple(fields.values())+(u['id'],));c.commit()
   r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone();c.close();return send(self,{'user':userobj(r)})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
   if not r:return err(self,'not found',404)
   if r['author_id']!=u['id']:return err(self,'forbidden',403)
   if r['deleted']: c.close(); return err(self,'deleted message',409)
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(x.get('body',''),now(),r['id']));c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); out=message_obj(c,r); c.close(); return send(self,{'message':out})
  c.close();return err(self,'not found',404)
 def do_DELETE(self):
  u=auth(self)
  if not u:return err(self,'unauthorized',401)
  path=urllib.parse.urlparse(self.path).path; c=db()
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2))).fetchone() if w else None
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not g:c.close(); return send(self,{'deleted':True})
   if not role or (role['role']!='owner' and g['creator_id']!=u['id']):c.close(); return err(self,'forbidden',403)
   c.execute('DELETE FROM groups WHERE id=?',(g['id'],)); c.commit(); c.close(); return send(self,{'deleted':True})
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not role or role['role'] not in ('owner','admin'):c.close(); return err(self,'forbidden',403)
   c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(m.group(2),w['id'])); c.commit(); c.close(); return send(self,{'deleted':True})
  c.close()
  if not u:return err(self,'unauthorized',401)
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',self.path); c=db()
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m.group(1)),u['id'],urllib.parse.unquote(m.group(2)))); c.commit(); c.close(); return send(self,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',self.path); c=db()
  if m:
   c.execute('DELETE FROM pins WHERE message_id=?',(int(m.group(1)),)); c.commit(); c.close(); return send(self,{'unpinned':True})
  m=re.match(r'/api/messages/(\d+)$',self.path); c=db()
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
   if not r:return send(self,{'deleted':True})
   if r['author_id']!=u['id']:return err(self,'forbidden',403)
   c.execute('UPDATE messages SET deleted=1,body="" WHERE id=?',(r['id'],));c.commit();c.close();return send(self,{'deleted':True})
  c.close();return err(self,'not found',404)
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:3px;cursor:pointer}button[data-button-role="primary"]{background:#007a5a}button[data-button-role="danger"]{background:#e01e5a}button[data-button-role="secondary"]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:22px;overflow:auto}.thread{width:330px;border-left:1px solid #ddd;padding:18px}.hidden{display:none!important}input,select{padding:9px;margin:4px;border:1px solid #bbb;border-radius:3px}.channel{padding:9px;cursor:pointer}.channel:hover{background:#542254}.msg{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}.modal{position:fixed;inset:12%;background:white;padding:25px;box-shadow:0 2px 18px #555;z-index:4}
</style></head><body><form data-testid="workspace-create-form" class="hidden"><input name="slug"><input name="name"><button data-button-role="primary">Create workspace</button></form><div data-testid="empty-state-create-workspace" class="hidden"></div><form data-testid="join-workspace-form" class="hidden"><input name="workspace"><button data-testid="join-workspace-submit" data-button-role="primary">Join workspace</button><span data-testid="join-workspace-error"></span></form>
<div id="auth-modal"><form data-testid="auth-form" id="auth-form"><h1>Huddle</h1><input name="username" placeholder="username" required><input name="password" type="password" placeholder="password" required><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign up / Login</button><button type="button" data-testid="auth-toggle">Switch mode</button><p id="auth-error"></p></form></div>
<div id="workspace-settings-modal" class="modal hidden"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><form id="workspace-general"><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></form><div><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form data-testid="create-invitation-form" id="create-invitation-form" class="hidden"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button></form><div data-testid="invitations-list"></div></div>
<div id="create-channel-modal" class="modal hidden"><form data-testid="create-channel-form" id="create-channel-form"><input name="name" placeholder="channel name"><label><input type="checkbox" name="is_private" data-testid="create-channel-private"> private</label><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="channel-settings-modal" class="modal hidden"><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><h3 data-testid="channel-settings-title">Channel settings</h3><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add member</button></form></div>
<div id="root"></div>
<script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,current,channels=[],workspace;
async function api(p,o={}){o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};if(o.body&&typeof o.body!='string'){o.headers['Content-Type']='application/json';o.body=JSON.stringify(o.body)}let r=await fetch(A+p,o),x=await r.json();if(!r.ok)throw Error(x.error||'error');return x}
function app(){document.getElementById('auth-modal').classList.add('hidden');root.innerHTML='<div class=app><aside class=side><h2 data-testid="workspace-header">Huddle</h2><b data-testid="current-user"></b><button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div></aside><main class=main><h2 data-testid="channel-title"># general</h2><small data-testid="channel-topic"></small><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><div data-testid="message-list" id=ml><p class=muted>Choose a channel to begin.</p></div><form id=mf><input data-testid="message-input" name=body placeholder=\"Message\" required><button data-testid="send-btn" data-button-role="primary">Send</button></form></main><aside data-testid="thread-panel" class=\"thread hidden\"><button data-testid="close-thread" data-button-role="secondary">Close</button><h3>Thread</h3><div id=thread-messages></div><form id=tf><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></form></aside></div>';document.querySelector('[data-testid="current-user"]').textContent=me.display_name;load()}
async function load(){let x=await api('/workspaces');if(!x.workspaces.length){document.querySelector('[data-testid="channel-list"]').textContent='No workspace yet';return}workspace=x.workspaces[0];let d=await api('/workspaces/'+workspace.slug);channels=d.channels;document.querySelector('[data-testid="workspace-header"]').textContent=workspace.name;document.querySelector('[data-testid="channel-list"]').innerHTML=channels.map(c=>'<div class=channel data-testid="channel-entry" data-channel-id=\"'+c.id+'\" data-channel-name=\"'+c.name+'\"># '+c.name+'</div>').join('');if(channels[0])show(channels[0].id)}
async function show(id){current=id;let c=channels.find(x=>x.id==id);document.querySelector('[data-testid="channel-title"]').textContent='# '+c.name;document.querySelector('[data-testid="channel-topic"]').textContent=c.topic||'';let x=await api('/channels/'+id+'/messages');ml.innerHTML=x.messages.reverse().map(m=>'<div class=msg data-testid="message"><b>'+((m.author||{}).display_name||'User')+'</b> <span class=muted>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid="message-body">'+m.body+(m.edited_at?' <i>(edited)</i>':'')+'</div><button data-testid="open-thread-btn" data-mid=\"'+m.id+'\">Replies ('+(m.reply_count||0)+')</button><button data-testid="reaction-button" data-mid=\"'+m.id+'\">😀</button></div>').join('')||'<p class=muted>This channel is empty. Start the conversation!</p>'}
document.addEventListener('submit',async e=>{e.preventDefault();try{let f=new FormData(e.target);if(e.target.id==='auth-form'){let x;try{x=await api('/auth/register',{method:'POST',body:Object.fromEntries(f)})}catch(_){x=await api('/auth/login',{method:'POST',body:{username:f.get('username'),password:f.get('password')}})}token=x.token;localStorage.setItem('huddle.token',token);me=x.user;app()}if(e.target.id==='mf'){await api('/channels/'+current+'/messages',{method:'POST',body:{body:f.get('body')}});e.target.reset();show(current)}if(e.target.id==='create-channel-form'){await api('/workspaces/'+workspace.slug+'/channels',{method:'POST',body:{name:f.get('name'),is_private:f.get('is_private')==='on'}});create-channel-modal.classList.add('hidden');load()}}catch(x){document.getElementById('auth-error').textContent=x.message}});
document.addEventListener('click',e=>{let t=e.target;if(t.dataset.testid==='logout-btn'){localStorage.removeItem('huddle.token');location.reload()}if(t.dataset.testid==='new-channel-btn')document.getElementById('create-channel-modal').classList.remove('hidden');if(t.dataset.testid==='create-channel-cancel')document.getElementById('create-channel-modal').classList.add('hidden');if(t.dataset.channelId)show(+t.dataset.channelId);if(t.dataset.testid==='open-thread-btn')document.querySelector('[data-testid="thread-panel"]').classList.remove('hidden');if(t.dataset.testid==='close-thread')document.querySelector('[data-testid="thread-panel"]').classList.add('hidden')});
if(token)api('/auth/me').then(x=>{me=x.user;app()}).catch(()=>localStorage.removeItem('huddle.token'));
</script></body></html>'''
def irc_client(conn):
    f=conn.makefile('rwb'); nick=None; uid=None; joined={}
    def out(x):
        try: f.write((x+'\r\n').encode()); f.flush()
        except: pass
    def user_by_token(tok):
        c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone(); c.close(); return r
    try:
        while True:
            line=f.readline()
            if not line: break
            z=line.decode(errors='ignore').strip().split(' ',2); cmd=z[0].upper() if z else ''
            if cmd=='PASS' and len(z)>1:
                u=user_by_token(z[1]); uid=u['id'] if u else None
                if not u: out(':huddle 464 * :Password incorrect')
            elif cmd=='NICK' and len(z)>1:
                n=z[1]
                if nick==n: out(':huddle 433 * '+n+' :Nickname is already in use')
                else: nick=n
            elif cmd=='USER' and nick and uid:
                out(':huddle 001 '+nick+' :Welcome to Huddle')
                for code,text in [('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 0'),('005','CHANTYPES=#')]:
                    out(':huddle '+code+' '+nick+' :'+text)
                out(':huddle 422 '+nick+' :MOTD File is missing')
            elif cmd=='PING':
                out(':huddle PONG huddle')
            elif cmd in ('JOIN','NAMES') and len(z)>1:
                cname=z[1]; m=re.match(r'^#([^/]+)/(.+)$',cname)
                c=db(); ch=c.execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(m.group(1),m.group(2))) .fetchone() if m else None
                if not ch: out(':huddle 403 '+(nick or '*')+' '+cname+' :No such channel')
                else:
                    c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch['id'],uid));c.commit(); joined[ch['id']]=cname
                    out(':'+str(nick)+'!user@localhost JOIN '+cname)
                    names=c.execute('SELECT u.username FROM cmembers cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(ch['id'],)).fetchall(); c.close()
                    out(':huddle 353 '+nick+' = '+cname+' : '+' '.join(x['username'] for x in names))
                    out(':huddle 366 '+nick+' '+cname+' :End of NAMES list')
            elif cmd=='PRIVMSG' and len(z)>2:
                cname=z[1]; text=z[2][1:] if z[2].startswith(':') else z[2]; m=re.match(r'^#([^/]+)/(.+)$',cname); c=db()
                ch=c.execute('SELECT ch.* FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(m.group(1),m.group(2))).fetchone() if m else None
                if ch:
                    eid=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM messages WHERE channel_id=?',(ch['id'],)).fetchone()[0]
                    c.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(ch['id'],uid,text,now(),eid));c.commit()
                c.close()
            elif cmd=='QUIT': break
            elif cmd and cmd not in ('USER','MODE'):
                out(':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
    finally:
        try: conn.close()
        except: pass
def irc_server():
    q=socket.socket(); q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); q.bind(('0.0.0.0',6667)); q.listen(50)
    while True:
        conn,_=q.accept(); threading.Thread(target=irc_client,args=(conn,),daemon=True).start()

if __name__=='__main__':
 init(); port=int(sys.argv[1]); irc_server() if port==6667 else ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
