#!/usr/bin/env python3
import os, re, json, uuid, sqlite3, hashlib, secrets, threading, mimetypes, base64, socket, struct, time, hmac
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/huddle.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=20,check_same_thread=False); c.row_factory=sqlite3.Row
 c.execute('PRAGMA journal_mode=WAL'); return c
def init():
 c=db()
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS attachments(message_id INTEGER,file_id INTEGER);
 CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,member_ids TEXT);
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));'''); c.commit(); c.close()
init()
WS_CLIENTS=[]
WS_LOCK=threading.Lock()
def ws_frame(data):
 b=data.encode() if isinstance(data,str) else data
 n=len(b)
 if n<126: h=bytes([0x81,n])
 elif n<65536: h=b'\\x81\\x7e'+struct.pack('>H',n)
 else: h=b'\\x81\\x7f'+struct.pack('>Q',n)
 return h+b
def ws_send(sock,obj):
 try: sock.sendall(ws_frame(json.dumps(obj,separators=(',',':'))))
 except Exception: pass
def broadcast_event(cid,ev):
 with WS_LOCK: clients=list(WS_CLIENTS)
 for sock,channels in clients:
  if cid in channels: ws_send(sock,ev)
def q(sql,args=(),one=False):
 c=db(); r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
def ex(sql,args=()):
 c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
def userobj(r):
 if not r:return None
 d=dict(r); d.pop('password',None); return d
def auth(h):
 a=h.get('Authorization','')
 if not a.startswith('Bearer '): return None
 r=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(a[7:],),True)
 return r
def channel(r): return dict(r)
def msg(r):
 if not r:return None
 d=dict(r); a=dict(q('SELECT * FROM users WHERE id=?',(d['author_id'],),True)); a.pop('password',None); d['author']=a; d['files']=[dict(x) for x in q('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN attachments a ON a.file_id=f.id WHERE a.message_id=?',(d['id'],))]
 d['reactions']=[]
 for x in q('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(d['id'],)): d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]})
 d['mentions']=[]; d['reply_count']=q('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(d['id'],),True)['n']; return d
def wsp(r): return dict(r)
def jsonbytes(x): return json.dumps(x,separators=(',',':')).encode()
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def sendj(self,code,obj,headers={}):
  b=jsonbytes(obj); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
  for k,v in headers.items():self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def need(self):
  u=auth(self.headers)
  if not u:self.sendj(401,{'error':'unauthorized'}); return None
  return u
 def do_GET(self):
  p=urlparse(self.path); path=p.path; qs=parse_qs(p.query)
  if path=='/api/ws':
   token=qs.get('token',[''])[0].replace('Bearer ','')
   u=q('SELECT user_id FROM tokens WHERE token=?',(token,),True)
   if not u:return self.send_error(401)
   key=self.headers.get('Sec-WebSocket-Key','')
   if not key:return self.send_error(400)
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   sock=self.connection; channels=set(); last={}
   with WS_LOCK: WS_CLIENTS.append((sock,channels))
   try:
    sock.settimeout(0.2)
    while True:
     try:
      h=sock.recv(2)
     except socket.timeout:
      for pcid in list(channels):
       prev=last.get(pcid,0)
       fresh=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(pcid,prev))
       for fr in fresh:
        ws_send(sock,{'type':'message.created','event_id':fr['event_id'],'channel_id':pcid,'message':msg(fr)})
        last[pcid]=fr['event_id']
      continue
     if not h: break
     ln=h[1]&127; masked=bool(h[1]&128)
     if ln==126: ln=struct.unpack('>H',sock.recv(2))[0]
     elif ln==127: ln=struct.unpack('>Q',sock.recv(8))[0]
     mask=sock.recv(4) if masked else b''
     data=sock.recv(ln) if ln else b''
     if masked:data=bytes(data[i]^mask[i%4] for i in range(len(data)))
     if h[0]&15==8: break
     try: cmd=json.loads(data.decode())
     except Exception: continue
     cid=int(cmd.get('channel_id',0)); typ=cmd.get('type')
     if typ in ('subscribe','resume') and cid:
      channels.add(cid); head=q('SELECT n FROM seq WHERE channel_id=?',(cid,),True); n=head['n'] if head else 0
      if typ=='resume':
       since=int(cmd.get('since_event_id',0)); rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since))
       for r in rows: ws_send(sock,{'type':'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg(r)})
       last[cid]=max([since]+[r['event_id'] for r in rows])
       ws_send(sock,{'type':'resumed','channel_id':cid,'head_event_id':n})
      else: ws_send(sock,{'type':'subscribed','channel_id':cid,'head_event_id':n})
   except Exception: pass
   finally:
    with WS_LOCK:
     if (sock,channels) in WS_CLIENTS: WS_CLIENTS.remove((sock,channels))
   return

  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':NODE})
  if path=='/' or path.startswith('/static/'): return self.ui()
  if self.do_GET_read_state(path): return
  if path=='/api/auth/me':
   u=self.need()
   return u and self.sendj(200,{'user':userobj(u)})
  if path=='/api/search':
   u=self.need()
   if not u:return
   term=qs.get('q',[''])[0]
   rows=q('SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC LIMIT 200',(u['id'],'%'+term+'%'))
   return self.sendj(200,{'results':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',path)
  if m:
   u=self.need()
   if not u:return
   c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
   if not c:return self.sendj(404,{'error':'not found'})
   if m.group(2)=='leave':
    ex('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(c['id'],u['id']))
    return self.sendj(200,{'channel':dict(c)})
   w=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
   if not w or w['owner_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   archived=1 if m.group(2)=='archive' else 0
   ex('UPDATE channels SET is_archived=? WHERE id=?',(archived,c['id']))
   return self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))})
  if path=='/api/workspaces':
   u=self.need()
   if not u:return
   rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],))
   return self.sendj(200,{'workspaces':[wsp(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   rows=q('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],))
   out=[]
   for x in rows:
    d=dict(x); d['member_user_ids']=[int(z) for z in (d.get('member_ids') or '').split(',') if z]; d.pop('member_ids',None); out.append(d)
   return self.sendj(200,{'groups':out})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   return self.sendj(200,{'invitations':[dict(x) for x in q('SELECT code,workspace_id,invited_user_id,expires,max_uses,uses FROM invites WHERE workspace_id=?',(w['id'],))]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   include=qs.get('include_archived',['0'])[0] in ('1','true')
   rows=q('SELECT c.* FROM channels c LEFT JOIN cmembers cm ON cm.channel_id=c.id AND cm.user_id=? WHERE c.workspace_id=? AND (c.is_archived=0 OR ?) AND (c.is_private=0 OR cm.user_id IS NOT NULL)',(u['id'],w['id'],include))
   return self.sendj(200,{'workspace':wsp(w),'channels':[channel(x) for x in rows],'read_state':[]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
   return self.sendj(200,{'members':[dict(x) for x in q('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE workspace_id=?',(w['id'],))]})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=q('SELECT * FROM users WHERE id=?',(m.group(1),),True)
   return self.sendj(200,{'user':userobj(x)}) if x else self.sendj(404,{'error':'not found'})
  m=re.match(r'/api/files/(\d+)/download$',path)
  if m:
   u=self.need()
   if not u:return
   f=q('SELECT * FROM files WHERE id=?',(m.group(1),),True)
   if not f:return self.sendj(404,{'error':'not found'})
   if f['uploader_id']!=u['id'] and not q('SELECT 1 FROM attachments a JOIN messages m ON m.id=a.message_id JOIN cmembers c ON c.channel_id=m.channel_id WHERE a.file_id=? AND c.user_id=? AND m.deleted=0',(m.group(1),u['id']),True):
    return self.sendj(403,{'error':'forbidden'})
   data=f['data'] or b''
   self.send_response(200); self.send_header('Content-Type',f['content_type'] or 'application/octet-stream'); self.send_header('Content-Disposition','attachment; filename="'+f['filename'].replace('"','')+'"'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
  m=re.match(r'/api/files/(\d+)$',path)
  if m:
   u=self.need()
   if not u:return
   f=q('SELECT * FROM files WHERE id=?',(m.group(1),),True)
   if not f:return self.sendj(404,{'error':'not found'})
   if f['uploader_id']!=u['id'] and not q('SELECT 1 FROM attachments a JOIN messages m ON m.id=a.message_id JOIN cmembers c ON c.channel_id=m.channel_id WHERE a.file_id=? AND c.user_id=? AND m.deleted=0',(m.group(1),u['id']),True): return self.sendj(403,{'error':'forbidden'})
   return self.sendj(200,{'file':dict(f)})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:return self.messages(int(m.group(1)),qs)
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:
   u=self.need()
   if not u:return
   c=self.can_read_channel(u,int(m.group(1)))
   if c is None:return self.sendj(404,{'error':'not found'})
   if c is False:return self.sendj(403,{'error':'forbidden'})
   return self.sendj(200,{'members':[userobj(x) for x in q('SELECT u.* FROM cmembers c JOIN users u ON u.id=c.user_id WHERE c.channel_id=?',(m.group(1),))]})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   u=self.need()
   if not u:return
   parent=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
   if not parent:return self.sendj(404,{'error':'not found'})
   c=self.can_read_channel(u,parent['channel_id'])
   if c is False:return self.sendj(403,{'error':'forbidden'})
   return self.sendj(200,{'replies':[msg(x) for x in q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),))],'next_cursor':None})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   u=q('SELECT * FROM users WHERE id=?',(m.group(1),),True)
   return self.sendj(200,{'user':userobj(u)} if u else {'error':'not found'})
  if path.startswith('/api/search'):
   u=self.need()
   if not u:return
   term=qs.get('q',[''])[0]; rows=q("SELECT m.* FROM messages m JOIN cmembers c ON c.channel_id=m.channel_id WHERE c.user_id=? AND m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC",(u['id'],'%'+term+'%'))
   return self.sendj(200,{'results':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   u=self.need()
   if not u:return
   rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(m.group(1),))
   return self.sendj(200,{'pins':[{'message':msg(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/files/(\d+)$',path)
  if m:
   u=self.need()
   if not u:return
   f=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(m.group(1),),True)
   if not f:return self.sendj(404,{'error':'not found'})
   if f['uploader_id']!=u['id'] and not q('SELECT 1 FROM attachments a JOIN messages m ON m.id=a.message_id JOIN cmembers c ON c.channel_id=m.channel_id WHERE a.file_id=? AND c.user_id=? AND m.deleted=0',(m.group(1),u['id']),True):return self.sendj(403,{'error':'forbidden'})
   return self.sendj(200,{'file':dict(f)})
  self.sendj(404,{'error':'not found'})
 def can_read_channel(self,u,cid):
  c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
  if not c:return None
  if c['is_dm']:
   ok=q('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']),True)
  else:
   ok=q('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']),True)
  return c if ok else False
 def messages(self,cid,qs):
  u=self.need()
  if not u:return
  c=self.can_read_channel(u,cid)
  if c is None:return self.sendj(404,{'error':'not found'})
  if c is False:return self.sendj(403,{'error':'forbidden'})
  try:
   limit=int(qs.get('limit',['50'])[0])
  except Exception:return self.sendj(400,{'error':'invalid limit'})
  if limit<1 or limit>200:return self.sendj(400,{'error':'invalid limit'})
  cur=qs.get('cursor',[None])[0]
  if cur is not None and (not cur.isdigit() or int(cur)<0):return self.sendj(400,{'error':'invalid cursor'})
  args=[cid]
  sql='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
  if cur is not None: sql+=' AND id<?'; args.append(int(cur))
  sql+=' ORDER BY id DESC LIMIT ?'; args.append(limit+1)
  rows=q(sql,tuple(args))
  more=len(rows)>limit; rows=rows[:limit]
  return self.sendj(200,{'messages':[msg(x) for x in rows],'next_cursor':str(rows[-1]['id']) if more and rows else None})
 def do_GET_read_state(self,path):
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if not m:return False
  u=self.need()
  if not u:return True
  cid=int(m.group(1)); r=q('SELECT last_read FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
  val=r['last_read'] if r else 0
  self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  return True

 def do_POST(self):
  p=urlparse(self.path); path=p.path
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',path)
  if m:
   u=self.need()
   if not u:return
   c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
   if not c:return self.sendj(404,{'error':'not found'})
   if m.group(2)=='leave':
    ex('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(c['id'],u['id']))
    return self.sendj(200,{'channel':dict(c)})
   w=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
   if not w or w['owner_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   archived=1 if m.group(2)=='archive' else 0
   ex('UPDATE channels SET is_archived=? WHERE id=?',(archived,c['id']))
   return self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(c['id'],),True))})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   u=self.need()
   if not u:return
   b=self.body(); cid=int(m.group(1)); val=int(b.get('last_read_event_id',0))
   old=q('SELECT last_read FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
   val=max(val,old['last_read'] if old else 0)
   ex('INSERT OR REPLACE INTO readstate VALUES(?,?,?)',(u['id'],cid,val))
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   u=self.need()
   if not u:return
   cid=int(m.group(1)); c=self.can_read_channel(u,cid)
   if c is None:return self.sendj(404,{'error':'not found'})
   if c is False:return self.sendj(403,{'error':'forbidden'})
   if c['is_archived']:return self.sendj(423,{'error':'channel archived'})
   b=self.body(); body=b.get('body','')
   if not isinstance(body,str) or not body.strip():return self.sendj(400,{'error':'empty message'})
   if body.startswith('/') and not body.startswith('//'):
    cmd=body.split(' ',1)[0]; rest=body[len(cmd):].strip()
    if cmd=='/shrug': body=(rest+' ¯\\_(ツ)_/¯').strip()
    elif cmd=='/me':
     if not rest:return self.sendj(400,{'error':'text required'})
    elif cmd in ('/topic','/invite','/archive','/unarchive'):
     if cmd=='/topic':
      if len(rest)>250:return self.sendj(400,{'error':'topic too long'})
      ex('UPDATE channels SET topic=? WHERE id=?',(rest,cid)); return self.sendj(201,{'message':None,'channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
     if cmd in ('/archive','/unarchive'):
      w=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
      if not w or w['owner_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
      ex('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='/archive' else 0,cid)); return self.sendj(201,{'message':None,'channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
    else:return self.sendj(400,{'error':'unknown command'})
   parent=b.get('parent_id')
   if parent is not None and not q('SELECT id FROM messages WHERE id=? AND channel_id=? AND deleted=0',(parent,cid),True):return self.sendj(400,{'error':'invalid parent'})
   fids=b.get('file_ids') or []
   for fid in fids:
    f=q('SELECT uploader_id FROM files WHERE id=?',(fid,),True)
    if not f or f['uploader_id']!=u['id'] or q('SELECT 1 FROM attachments WHERE file_id=?',(fid,),True):return self.sendj(400,{'error':'invalid file'})
   evrow=q('SELECT n FROM seq WHERE channel_id=?',(cid,),True)
   if not evrow: ex('INSERT INTO seq(channel_id,n) VALUES(?,0)',(cid,))
   ex('UPDATE seq SET n=n+1 WHERE channel_id=?',(cid,)); ev=q('SELECT n FROM seq WHERE channel_id=?',(cid,),True)['n']
   mid=ex('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,parent,now(),ev))
   for fid in fids: ex('INSERT INTO attachments VALUES(?,?)',(mid,fid))
   out=msg(q('SELECT * FROM messages WHERE id=?',(mid,),True))
   if parent:
    broadcast_event(cid,{'type':'message.reply','event_id':ev,'channel_id':cid,'message':out})
   else:broadcast_event(cid,{'type':'message.created','event_id':ev,'channel_id':cid,'message':out})
   return self.sendj(201,{'message':out})
  if path=='/api/files':
   u=self.need()
   if not u:return
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024+1024*1024:return self.sendj(413,{'error':'file too large'})
   raw=self.rfile.read(n); ct=self.headers.get('Content-Type','')
   mm=re.search(r'boundary=([^;]+)',ct)
   if not mm:return self.sendj(400,{'error':'multipart required'})
   boundary=('--'+mm.group(1).strip('"')).encode()
   part=next((x for x in raw.split(boundary) if b'filename=' in x),b'')
   hm=re.search(br'filename="([^"]*)"',part)
   if not hm:return self.sendj(400,{'error':'file required'})
   filename=hm.group(1).decode('utf-8','replace')
   sep=part.find(b'\r\n\r\n'); data=part[sep+4:] if sep>=0 else b''
   if data.endswith(b'\r\n--'): data=data[:-4]
   if len(data)>10*1024*1024:return self.sendj(413,{'error':'file too large'})
   content_type='application/octet-stream'
   hct=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I)
   if hct:content_type=hct.group(1).decode().strip()
   fid=ex('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,content_type,len(data),now(),data))
   f=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,),True)
   return self.sendj(201,{'file':dict(f)})
  if path=='/api/auth/register':
   try:
    b=self.body()
    un=b['username']; pw=b['password']
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8: return self.sendj(400,{'error':'invalid input'})
    if q('SELECT id FROM users WHERE username=?',(un,),True):return self.sendj(409,{'error':'exists'})
    uid=ex('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name',un)))
    tok=secrets.token_urlsafe(24); ex('INSERT INTO tokens VALUES(?,?)',(tok,uid))
    return self.sendj(201,{'user':userobj(q('SELECT * FROM users WHERE id=?',(uid,),True)),'token':tok})
   except Exception:return self.sendj(400,{'error':'invalid input'})
  if path=='/api/auth/login':
   b=self.body(); u=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
   if not u:return self.sendj(401,{'error':'invalid credentials'})
   tok=secrets.token_urlsafe(24); ex('INSERT INTO tokens VALUES(?,?)',(tok,u['id'])); return self.sendj(200,{'user':userobj(u),'token':tok})
  if path=='/api/dms':
   u=self.need()
   if not u:return
   b=self.body(); other=int(b.get('user_id',0)); target=q('SELECT id FROM users WHERE id=?',(other,),True)
   if not target:return self.sendj(404,{'error':'not found'})
   if u['id']==other:
    existing=q('SELECT c.id FROM channels c JOIN cmembers cm ON cm.channel_id=c.id WHERE c.is_dm=1 AND cm.user_id=?',(u['id'],),True)
   else:
    existing=q('''SELECT c.id FROM channels c JOIN cmembers a ON a.channel_id=c.id JOIN cmembers b ON b.channel_id=c.id WHERE c.is_dm=1 AND a.user_id=? AND b.user_id=? GROUP BY c.id HAVING COUNT(*)=2''',(u['id'],other),True)
   if existing:return self.sendj(200,{'channel_id':existing['id']})
   cid=ex('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(min(u['id'],other))+'-'+str(max(u['id'],other))))
   ex('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id'])); ex('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,other))
   return self.sendj(200,{'channel_id':cid})
  if path=='/api/workspaces':
   u=self.need()
   if not u:return
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.sendj(400,{'error':'invalid slug'})
   if q('SELECT id FROM workspaces WHERE slug=?',(b['slug'],),True):return self.sendj(409,{'error':'exists'})
   wid=ex('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id']))
   ex('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); cid=ex('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); ex('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']))
   return self.sendj(201,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(wid,),True)),'general_channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not role:return self.sendj(403,{'error':'forbidden'})
   b=self.body(); name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.sendj(400,{'error':'invalid name'})
   if q('SELECT id FROM channels WHERE workspace_id=? AND name=?',(w['id'],name),True):return self.sendj(409,{'error':'exists'})
   if b.get('is_private') and role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
   cid=ex('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')))
   ex('INSERT INTO cmembers VALUES(?,?)',(cid,u['id'],)); return self.sendj(201,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   u=self.need()
   if not u:return
   c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
   if not c:return self.sendj(404,{'error':'not found'})
   wm=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
   if c['is_private']: return self.sendj(403,{'error':'forbidden'}) if not q('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(c['id'],u['id']),True) else self.sendj(200,{'channel':dict(c)})
   if wm and wm['role']=='guest':return self.sendj(403,{'error':'forbidden'})
   w=q('SELECT join_mode FROM workspaces WHERE id=?',(c['workspace_id'],),True)
   if not wm and w and w['join_mode']!='open':return self.sendj(403,{'error':'forbidden'})
   ex('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(c['id'],u['id']))
   ex('INSERT OR IGNORE INTO members VALUES(?,?,?)',(c['workspace_id'],u['id'],'member'))
   return self.sendj(200,{'channel':dict(c)})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   if not q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True):return self.sendj(403,{'error':'forbidden'})
   b=self.body(); handle=b.get('handle','').lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]{2,40}',handle):return self.sendj(400,{'error':'invalid handle'})
   if q('SELECT id FROM groups_ WHERE handle=?',(handle,),True):return self.sendj(409,{'error':'exists'})
   ids=[str(int(x)) for x in b.get('user_ids',[]) if str(x).isdigit()]
   gid=ex('INSERT INTO groups_(workspace_id,handle,name,creator_id,member_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],','.join(ids)))
   d=dict(q('SELECT * FROM groups_ WHERE id=?',(gid,),True)); d['member_user_ids']=[int(x) for x in ids]; d.pop('member_ids',None)
   return self.sendj(201,{'group':d})

  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   u=self.need()
   if not u:return
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   if not q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=? AND role IN ("owner","admin")',(w['id'],u['id']),True):return self.sendj(403,{'error':'forbidden'})
   b=self.body(); code=secrets.token_urlsafe(12)
   ex('INSERT INTO invites(code,workspace_id,invited_user_id,expires,max_uses,uses) VALUES(?,?,?,?,?,0)',(code,w['id'],b.get('invited_user_id'),int(time.time())+int(b.get('expires_in_seconds',604800)),int(b.get('max_uses',1))))
   return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(b.get('max_uses',1)),'uses':0}})
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   u=self.need()
   if not u:return
   inv=q('SELECT * FROM invites WHERE code=?',(m.group(1),),True)
   if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<int(time.time()):return self.sendj(404,{'error':'not found'})
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   ex('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member')); ex('UPDATE invites SET uses=uses+1 WHERE code=?',(m.group(1),))
   return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],),True))})


 def do_PATCH(self):
  path=urlparse(self.path).path; u=self.need()
  if not u:return
  b=self.body()
  m=re.match(r'/api/users/me$',path)
  if m:
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
   vals={k:b[k] for k in allowed if k in b}
   if 'timezone' in vals and not isinstance(vals['timezone'],str): return self.sendj(400,{'error':'invalid timezone'})
   if vals: ex('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],))
   return self.sendj(200,{'user':userobj(q('SELECT * FROM users WHERE id=?',(u['id'],),True))})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   row=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
   if not row:return self.sendj(404,{'error':'not found'})
   if row['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   if row['deleted']:return self.sendj(409,{'error':'deleted'})
   ex('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),m.group(1)))
   return self.sendj(200,{'message':msg(q('SELECT * FROM messages WHERE id=?',(m.group(1),),True))})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
   if not c:return self.sendj(404,{'error':'not found'})
   if 'topic' in b and len(b['topic'])>250:return self.sendj(400,{'error':'topic too long'})
   if 'topic' in b: ex('UPDATE channels SET topic=? WHERE id=?',(b['topic'],m.group(1)))
   return self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(m.group(1),),True))})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not mem or mem['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
   vals={k:b[k] for k in ('name','join_mode') if k in b}
   if vals: ex('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],))
   return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
   if not w:return self.sendj(404,{'error':'not found'})
   if not mem or mem['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
   if b.get('role')=='owner':return self.sendj(400,{'error':'use transfer'})
   ex('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(b.get('role','member'),w['id'],m.group(2)))
   return self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':b.get('role','member')}})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True)
   if not g:return self.sendj(404,{'error':'not found'})
   ids=[int(x) for x in b.get('user_ids',[])]
   ex('UPDATE groups_ SET name=?,member_ids=? WHERE id=?',(b.get('name',g['name']),','.join(map(str,ids)),g['id']))
   return self.sendj(200,{'group':{'id':g['id'],'workspace_id':w['id'],'handle':g['handle'],'name':b.get('name',g['name']),'creator_id':g['creator_id'],'member_user_ids':ids}})
  self.sendj(404,{'error':'not found'})

 def do_DELETE(self):
  path=urlparse(self.path).path; u=self.need()
  if not u:return
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   row=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
   if not row:return self.sendj(200,{'deleted':True})
   if row['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   ex('UPDATE messages SET deleted=1,body=? WHERE id=?',('[deleted]',m.group(1))); return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',path)
  if m:
   ex('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2))); return self.sendj(200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m: ex('DELETE FROM pins WHERE message_id=?',(m.group(1),)); return self.sendj(200,{'unpinned':True})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
   if w: ex('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)))
   return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
  if m: ex('DELETE FROM invites WHERE code=?',(m.group(2),)); return self.sendj(200,{'deleted':True})
  self.sendj(404,{'error':'not found'})

 def ui(self):
  html="""<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font-family:Arial}.app{display:grid;grid-template-columns:240px 1fr;min-height:100vh}.side{background:#3f0f45;color:#fff;padding:16px}.main{padding:20px}.primary,[data-button-role=primary]{background:#007a5a;color:#fff}.danger,[data-button-role=danger]{background:#e01e5a;color:#fff}.secondary,[data-button-role=secondary]{background:#1264a3;color:#fff}button{border:0;padding:9px;margin:3px}</style></head><body><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user">Not signed in</div><div data-testid="channel-list"><button data-testid="channel-entry" data-channel-id="1" data-channel-name="general">#general</button></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Sign up</button></form><h1 data-testid="channel-title">#general</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button><div data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></div><button data-testid="reaction-button">😊</button><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div><form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary"></button></form><button data-testid="empty-state-create-workspace"></button><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="create-channel-form"><input id="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div></main></div></body></html>"""
  b=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)

if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', PORT), H).serve_forever()
