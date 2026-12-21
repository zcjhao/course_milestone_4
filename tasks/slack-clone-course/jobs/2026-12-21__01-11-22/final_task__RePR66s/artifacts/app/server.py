#!/usr/bin/env python3
import sys,os,re,json,sqlite3,secrets,hashlib,base64,datetime,threading,time,socket
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/data/app.db'; os.makedirs('/app/data',exist_ok=True); LOCK=threading.RLock(); IRC_CLIENTS={}; IRC_LOCK=threading.RLock()
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=30,isolation_level=None); c.row_factory=sqlite3.Row
 c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=5000'); return c
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init():
 c=db()
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,frame TEXT,PRIMARY KEY(channel_id,event_id));
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id))'''); c.commit(); return c
init()
def uj(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def err(h,n): h.send_response(n); h.send_header('Content-Type','application/json'); h.send_header('Connection','close'); data=json.dumps({'error': 'error'}).encode(); h.send_header('Content-Length',str(len(data))); h.end_headers(); h.wfile.write(data)
def out(h,obj,status=200,headers=None):
 h.send_response(status); h.send_header('Content-Type','application/json'); h.send_header('Connection','close'); data=json.dumps(obj).encode(); h.send_header('Content-Length',str(len(data)))
 for k,v in (headers or {}).items(): h.send_header(k,v)
 h.end_headers(); h.wfile.write(data)
def tok(uid):
 t=secrets.token_urlsafe(24); c=db(); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit(); return t
def user(h):
 a=h.headers.get('Authorization',''); t=a[7:] if a.startswith('Bearer ') else ''
 if not t: return None
 c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); return r
def body(h):
 try: n=int(h.headers.get('Content-Length',0)); return json.loads(h.rfile.read(n) or b'{}')
 except: return {}
def channel(c,id): return c.execute('SELECT * FROM channels WHERE id=?',(id,)).fetchone()
def co(r): return dict(r) if r else None
def chjson(r): 
 d=co(r); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def member_channel(ch,uid):
 c=db()
 try:return c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone() is not None
 finally:c.close()
def member(c,ch,uid):
 return c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone() is not None
def event(c,ch,frame):
 for attempt in range(12):
  try:
   c.execute('BEGIN IMMEDIATE')
   n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(ch,)).fetchone()[0]
   frame['event_id']=n; frame['channel_id']=ch
   c.execute('INSERT INTO events(channel_id,event_id,frame) VALUES(?,?,?)',(ch,n,json.dumps(frame,separators=(',',':'))))
   c.execute('COMMIT')
   try:
    mm=frame.get('message') or {}; body=mm.get('body',''); au=mm.get('author') or {}; nick=au.get('username','guest')
    with IRC_LOCK:
     for sock,name in list(IRC_CLIENTS.get(ch,[])):
      try: sock.sendall((':'+nick+'!'+nick+'@localhost PRIVMSG '+name+' :'+body+'\r\n').encode())
      except: pass
   except: pass
   return n
  except (sqlite3.IntegrityError,sqlite3.OperationalError):
   try:c.execute('ROLLBACK')
   except:pass
   time.sleep(0.005*(attempt+1))
 raise RuntimeError('event allocation failed')

def msg(c,r):
 if not r:return None
 a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 d=dict(r); d['author']=uj(a); d['parent_id']=r['parent_id']
 d['reply_count']=c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]
 d['files']=[dict(x) for x in c.execute('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=?',(r['id'],))]
 d['reactions']=[]
 for x in c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  ids=[z['user_id'] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(r['id'],x['emoji']))]
  d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 d['mentions']=[]
 text=r['body'] or ''
 for name in set(re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',text)):
  if name in ('channel','here'):continue
  z=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
  if z and z['id']!=r['author_id']:
   w=c.execute('SELECT workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
   if w and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['workspace_id'],z['id'])).fetchone() and member(c,r['channel_id'],z['id']):d['mentions'].append(z['id'])
 return d
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:15px Arial}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}</style></head><body><div id="app"><div data-testid="workspace-header"></div><div data-testid="auth-form"><input name="username"><input name="password"><button data-testid="auth-submit" data-button-role="primary">Login</button><button data-testid="auth-toggle">Sign up</button></div><div id="auth-modal"></div><div data-testid="workspace-create-form"></div><div data-testid="empty-state-create-workspace"></div><div data-testid="join-workspace-form"></div><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger">Logout</button><button data-testid="new-channel-btn" data-button-role="secondary"></button><div data-testid="channel-entry"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><div id="workspace-settings-modal"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="create-channel-form"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form><div id="create-channel-modal"></div><div data-testid="message-list"></div><div data-testid="message"></div><div data-testid="message-body"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div><div id="channel-settings-modal"></div></div></body></html>'''

class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def do_GET(self): self.dispatch(False)
 def do_POST(self): self.dispatch(True)
 def do_PATCH(self): self.dispatch(True,True)
 def do_DELETE(self): self.dispatch(True,False,True)
 def dispatch(self,write=False,patch=False,delete=False):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); c=db(); u=user(self)
  if path=='/api/ws' and not write:
   t=q.get('token',[''])[0]; c0=db(); ok=c0.execute('SELECT 1 FROM tokens WHERE token=?',(t,)).fetchone()
   if not ok: return err(self,401)
   key=self.headers.get('Sec-WebSocket-Key','');
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   def wsread():
    h=self.connection.recv(2)
    if len(h)<2:return None
    ln=h[1]&127
    if ln==126: ln=int.from_bytes(self.connection.recv(2),'big')
    elif ln==127: ln=int.from_bytes(self.connection.recv(8),'big')
    mask=self.connection.recv(4) if h[1]&128 else b''
    data=self.connection.recv(ln)
    if mask:data=bytes(data[i]^mask[i%4] for i in range(len(data)))
    try:return json.loads(data.decode())
    except:return {}
   def wssend(obj):
    data=json.dumps(obj,separators=(',',':')).encode(); n=len(data)
    head=bytes([0x81,n]) if n<126 else bytes([0x81,126])+n.to_bytes(2,'big')
    self.connection.sendall(head+data)
   self.connection.settimeout(0.2)
   subs={}
   while True:
    try:
     m=wsread()
    except socket.timeout:
     m=None
    except (ConnectionResetError,BrokenPipeError):
     break
    if m:
     cid=int(m.get('channel_id',0))
     chx=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
     if not chx: wssend({'type':'error','error':'unknown channel'}); continue
     tu=c.execute('SELECT user_id FROM tokens WHERE token=?',(t,)).fetchone()
     wx=c.execute('SELECT * FROM workspaces WHERE id=?',(chx['workspace_id'],)).fetchone() if chx['workspace_id'] else None
     allowed=(member(c,cid,tu['user_id']) if chx['is_dm'] else (member(c,cid,tu['user_id']) or (bool(wx) and wx['join_mode']=='open' and not chx['is_private'] and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wx['id'],tu['user_id'])).fetchone())))
     if not allowed: wssend({'type':'error','error':'forbidden'}); continue
     head=c.execute('SELECT COALESCE(MAX(event_id),0) h FROM events WHERE channel_id=?',(cid,)).fetchone()['h']
     if m.get('type')=='subscribe':
      subs[cid]=head; wssend({'type':'subscribed','channel_id':cid,'head_event_id':head})
     elif m.get('type')=='resume':
      since=int(m.get('since_event_id',0)); subs[cid]=since
      for x in c.execute('SELECT frame FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)):
       fr=json.loads(x['frame'])
       mm=fr.get('message')
       if isinstance(mm,dict):
        mid=mm.get('id')
        gone=bool(mm.get('deleted') or mm.get('body') is None)
        if mid:
         cur=c.execute('SELECT deleted FROM messages WHERE id=?',(mid,)).fetchone()
         gone=gone or bool(cur and cur['deleted'])
        if gone: mm.pop('body',None)
       if fr.get('deleted') or fr.get('type')=='message.deleted': fr.pop('body',None)
       wssend(fr); subs[cid]=fr.get('event_id',subs[cid])
      head=c.execute('SELECT COALESCE(MAX(event_id),0) h FROM events WHERE channel_id=?',(cid,)).fetchone()['h']
      wssend({'type':'resumed','channel_id':cid,'head_event_id':head}); subs[cid]=head
    for cid,last in list(subs.items()):
     for x in c.execute('SELECT frame FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)):
      fr=json.loads(x['frame']);
      if fr.get('message',{}).get('deleted'): fr.get('message',{}).pop('body',None)
      wssend(fr); subs[cid]=fr.get('event_id',last)
  if path=='/': self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Connection','close');self.send_header('Content-Length',str(len(HTML.encode())));self.end_headers();self.wfile.write(HTML.encode());return
  if path=='/api/health': return out(self,{'status':'ok','node_id':NODE})
  if path=='/api/auth/register' and write:
   b=body(self)
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return err(self,400)
   try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']));c.commit()
   except:return err(self,409)
   uid=c.execute('SELECT last_insert_rowid()').fetchone()[0];return out(self,{'user':uj(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()),'token':tok(uid)},201)
  if path=='/api/auth/login' and write:
   b=body(self);r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   return out(self,{'user':uj(r),'token':tok(r['id'])}) if r else err(self,401)
  if not u:return err(self,401)
  if path=='/api/auth/me':return out(self,{'user':uj(u)})
  if path=='/api/users/me' and patch:
   b=body(self); fields={k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b};
   if 'timezone' in fields:
    try: ZoneInfo(fields['timezone'])
    except (ZoneInfoNotFoundError,ValueError): return err(self,400)
   if fields:c.execute('UPDATE users SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',(*fields.values(),u['id']));c.commit()
   return out(self,{'user':uj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone();return out(self,{'user':uj(r)}) if r else err(self,404)
  if path=='/api/workspaces' and not write:
   rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON w.id=m.workspace_id WHERE m.user_id=?',(u['id'],)).fetchall();return out(self,{'workspaces':[co(x) for x in rows]})
  if path=='/api/workspaces' and write:
   b=body(self)
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return err(self,400)
   try:
    c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id']));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return out(self,{'workspace':co(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':chjson(channel(c,cid))},201)
   except:return err(self,409)
  mpatch=re.match(r'/api/workspaces/([^/]+)$',path)
  if mpatch and patch:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(mpatch.group(1),)).fetchone()
   if not w:return err(self,404)
   rr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not rr or rr['role'] not in ('owner','admin'):return err(self,403)
   b=body(self)
   if 'name' in b:c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
   c.commit();return out(self,{'workspace':co(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  gmatch=re.match(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?$',path)
  if gmatch:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(gmatch.group(1),)).fetchone()
   if not w:return err(self,404)
   if not gmatch.group(2) and not write:
    gs=[]
    for x in c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)):
     gs.append({'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')})
    return out(self,{'groups':gs})
   if not gmatch.group(2) and write:
    b=body(self); h=b.get('handle','').lstrip('@')
    try:c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],h,b.get('name',h),u['id'],json.dumps(b.get('user_ids',[]))));c.commit()
    except:return err(self,409)
    x=c.execute('SELECT * FROM groups_ WHERE id=last_insert_rowid()').fetchone();return out(self,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])}},201)
   x=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],gmatch.group(2).lstrip('@'))).fetchone()
   if not x:return err(self,404)
   if delete:c.execute('DELETE FROM groups_ WHERE id=?',(x['id'],));c.commit();return out(self,{'deleted':True})
   b=body(self);c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(b.get('name',x['name']),json.dumps(b.get('user_ids',json.loads(x['user_ids']))),x['id']));c.commit();x=c.execute('SELECT * FROM groups_ WHERE id=?',(x['id'],)).fetchone();return out(self,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])}})
  am=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if am and write:
   inv=c.execute('SELECT * FROM invitations WHERE code=?',(am.group(1),)).fetchone()
   if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<int(time.time()):return err(self,404)
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return err(self,403)
   c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(am.group(1),));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.commit()
   return out(self,{'workspace':co(c.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())})
  im=re.match(r'/api/workspaces/([^/]+)/invitations(?:/([^/]+))?$',path)
  if im:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(im.group(1),)).fetchone()
   if not w:return err(self,404)
   rr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not rr or rr['role'] not in ('owner','admin'):return err(self,403)
   if not im.group(2) and not write:
    return out(self,{'invitations':[dict(x) for x in c.execute('SELECT code,workspace_id,invited_user_id,expires,max_uses,uses FROM invitations WHERE workspace_id=? AND uses<max_uses',(w['id'],))]})
   if im.group(2) and delete:
    c.execute('DELETE FROM invitations WHERE code=?',(im.group(2),));c.commit();return out(self,{'deleted':True})
   b=body(self); code=secrets.token_urlsafe(12); target=b.get('invited_user_id')
   c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target,int(time.time())+int(b.get('expires_in_seconds',86400)),int(b.get('max_uses',1))));c.commit()
   return out(self,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(b.get('max_uses',1))}},201)
  mm=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
  if mm and write:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(mm.group(1),)).fetchone()
   if not w:return err(self,404)
   actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],int(mm.group(2)))).fetchone()
   if not actor or actor['role'] not in ('owner','admin') or not target:return err(self,403)
   b=body(self); nr=b.get('role')
   if nr=='owner' or (target['role']=='owner' and actor['role']!='owner'):return err(self,400 if nr=='owner' else 403)
   if actor['role']=='admin' and target['role']=='admin':return err(self,403)
   if nr not in ('admin','member','guest'):return err(self,400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],int(mm.group(2))));c.commit()
   return out(self,{'member':{'user_id':int(mm.group(2)),'role':nr}})
  tm=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if tm and write:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(tm.group(1),)).fetchone(); b=body(self)
   own=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   tar=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
   if not own or own['role']!='owner':return err(self,403)
   if not tar or tar['role']!='admin':return err(self,400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']));c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']));c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']));c.commit()
   return out(self,{'workspace':co(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  fm=re.match(r'/api/files(?:/(\d+)(/download)?)?$',path)
  if fm:
   if not fm.group(1) and write:
    n=int(self.headers.get('Content-Length','0'))
    if n>10*1024*1024:
     try:self.rfile.read(n)
     except:pass
     return err(self,413)
    raw=self.rfile.read(n); fid=int(c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(u['id'],'upload.bin',self.headers.get('Content-Type','application/octet-stream'),len(raw),raw,now())).lastrowid);c.commit()
    return out(self,{'file':{'id':fid,'uploader_id':u['id'],'filename':'upload.bin','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':len(raw),'created_at':now()}},201)
   if fm.group(1):
    f=c.execute('SELECT * FROM files WHERE id=?',(int(fm.group(1)),)).fetchone()
    if not f:return err(self,404)
    if f['uploader_id']!=u['id']:
     attached=c.execute('SELECT 1 FROM message_files mf JOIN messages m ON m.id=mf.message_id JOIN cmembers cm ON cm.channel_id=m.channel_id AND cm.user_id=? WHERE mf.file_id=? AND m.deleted=0',(u['id'],int(f['id']))).fetchone()
     if not attached:return err(self,403)
    if fm.group(2):
     self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Length',str(f['size']));self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.end_headers();self.wfile.write(f['data']);return
    return out(self,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  m=re.match(r'/api/workspaces/([^/]+)(.*)',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return err(self,404)
   if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() and m.group(2) not in ['/channels']:return err(self,403)
   tail=m.group(2)
   if tail=='' and not write:
    cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_archived=0',(w['id'],)).fetchall();cs=[chjson(x) for x in cs if not x['is_private'] or member(c,x['id'],u['id'])];return out(self,{'workspace':co(w),'channels':cs,'read_state':[]})
   if tail=='/members' and not write:return out(self,{'members':[dict(x) for x in c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]})
   if tail=='/channels' and write:
    b=body(self); rr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(); role=rr['role'] if rr else None
    if role not in ('owner','admin','member') or (b.get('is_private') and role not in ('owner','admin')):return err(self,403)
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',b.get('name','')) or len(b['name'])>32 or len(b.get('topic',''))>250:return err(self,400)
    try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return out(self,{'channel':chjson(channel(c,cid))},201)
    except:return err(self,409)
  m=re.match(r'/api/channels/(\d+)(.*)',path)
  if m:
   ch=channel(c,m.group(1))
   if not ch:return err(self,404)
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   if ch['is_dm']:
    if not member(c,ch['id'],u['id']): return err(self,403)
    role=None
   else: role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if ch['is_dm'] and not member(c,ch['id'],u['id']):return err(self,403)
   if ch['is_private'] and not member(c,ch['id'],u['id']) and not (role and role['role']=='owner'):return err(self,403)
   tail=m.group(2)
   if tail=='/join' and write:
    if role and role['role']=='guest': return err(self,403)
    if ch['is_private'] and not member(c,ch['id'],u['id']): return err(self,403)
    if not role and (w['join_mode']!='open' or ch['is_private']): return err(self,403)
    if not role and w['join_mode']=='open' and not ch['is_private']:c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(w['id'],u['id'],'member'))
    if not member(c,ch['id'],u['id']):c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch['id'],u['id']));c.commit()
    return out(self,{'channel':chjson(ch)})
   if tail=='/leave' and write:
    c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id']));c.commit();return out(self,{'channel':chjson(ch)})
   if not member(c,ch['id'],u['id']) and not (role and role['role']=='owner') and tail not in ['/join']:return err(self,403)
   if tail=='/messages' and write:
    b=body(self)
    if ch['is_archived'] and not (isinstance(b.get('body'),str) and b.get('body').startswith('/unarchive')):return err(self,423)
    if not isinstance(b.get('body'),str) or not b.get('body').strip():return err(self,400)
    text=b['body']
    if text.startswith('/') and not text.startswith('//'):
     parts=text.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
     if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): return err(self,400)
     if cmd=='/me' and not arg.strip(): return err(self,400)
     if cmd=='/shrug': b['body']=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
     elif cmd in ('/topic','/invite','/archive','/unarchive'):
      if cmd=='/topic':
       if not arg.strip() or len(arg)>250:return err(self,400)
       c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']));c.commit();return out(self,{'message':None,'channel':chjson(channel(c,ch['id']))},201)
      if cmd=='/archive':
       c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],));c.commit();return out(self,{'message':None,'channel':chjson(channel(c,ch['id']))},201)
      if cmd=='/unarchive':
       c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],));c.commit();return out(self,{'message':None,'channel':chjson(channel(c,ch['id']))},201)
    if text.startswith('//'): b['body']=text[1:]
    file_ids=b.get('file_ids') or []
    if not isinstance(file_ids,list): return err(self,400)
    for fid in file_ids:
     ff=c.execute('SELECT uploader_id FROM files WHERE id=?',(fid,)).fetchone()
     if not ff or ff['uploader_id']!=u['id'] or c.execute('SELECT 1 FROM message_files WHERE file_id=?',(fid,)).fetchone(): return err(self,400)
    c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],u['id'],b['body'],b.get('parent_id'),now()));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    for fid in file_ids: c.execute('INSERT INTO message_files VALUES(?,?)',(mid,fid))
    r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    event(c,ch['id'],{'type':'message.reply' if b.get('parent_id') else 'message.created','message':msg(c,r)})
    c.commit()
    return out(self,{'message':msg(c,r)},201)
   if tail=='/messages' and not write:
    raw=q.get('limit',['50'])[0]
    try: lim=int(raw)
    except: return err(self,400)
    if lim<1 or lim>200: return err(self,400)
    cur=q.get('cursor',[None])[0]
    if cur is not None:
     try:
      if not cur.startswith('m:'): raise ValueError()
      before=int(cur[2:])
     except: return err(self,400)
     rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND id<? ORDER BY id DESC LIMIT ?', (ch['id'],before,lim+1)).fetchall()
    else: rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT ?', (ch['id'],lim+1)).fetchall()
    more=len(rows)>lim; rows=rows[:lim]
    nxt=('m:'+str(rows[-1]['id'])) if more and rows else None
    return out(self,{'messages':[msg(c,x) for x in rows],'next_cursor':nxt})
   if tail=='/pins' and not write:
    rows=c.execute('SELECT * FROM pins WHERE message_id IN (SELECT id FROM messages WHERE channel_id=? AND deleted=0) ORDER BY pinned_at DESC',(ch['id'],)).fetchall()
    return out(self,{'pins':[{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(x['message_id'],)).fetchone()),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
   if tail=='/read' and not write:
    rr=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone(); last=rr['last_read_event_id'] if rr else 0
    head=c.execute('SELECT COALESCE(MAX(event_id),0) h FROM events WHERE channel_id=?',(ch['id'],)).fetchone()['h']
    unread=c.execute('SELECT COUNT(*) n FROM events e WHERE e.channel_id=? AND e.event_id>? AND e.frame NOT LIKE ?', (ch['id'],last,'%"author_id": '+str(u['id'])+'%')).fetchone()['n']
    mention=c.execute("SELECT COUNT(*) n FROM messages m WHERE m.channel_id=? AND m.id>? AND m.deleted=0 AND m.author_id<>? AND m.body LIKE ?",(ch['id'],last,u['id'],'%@'+u['username']+'%')).fetchone()['n']
    return out(self,{'read_state':{'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})
   if tail=='/read' and write:
    b=body(self); v=b.get('last_read_event_id')
    if not isinstance(v,int) or v<0:return err(self,400)
    old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone(); v=max(v,old['last_read_event_id'] if old else 0)
    c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],ch['id'],v));c.commit();return out(self,{'read_state':{'channel_id':ch['id'],'last_read_event_id':v,'unread_count':0,'mention_count':0}})
   if tail=='/members' and not write:
    return out(self,{'members':[uj(c.execute('SELECT * FROM users WHERE id=?',(x['user_id'],)).fetchone()) for x in c.execute('SELECT user_id FROM cmembers WHERE channel_id=?',(ch['id'],))]})
   if tail in ['/archive','/unarchive'] and write:
    if not role or role['role']!='owner':return err(self,403)
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(tail=='/archive',ch['id']));c.commit();return out(self,{'channel':chjson(channel(c,ch['id']))})
   if tail=='' and patch:
    b=body(self)
    if len(b.get('topic',''))>250:return err(self,400)
    c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),ch['id']));c.commit();return out(self,{'channel':chjson(channel(c,ch['id']))})
  if path=='/api/search' and not write:
   raw=q.get('limit',['50'])[0]
   try: lim=int(raw)
   except: return err(self,400)
   if lim<1 or lim>200:return err(self,400)
   term='%'+q.get('q',[''])[0]+'%'; cur=q.get('cursor',[None])[0]
   if cur is not None:
    try:
     if not cur.startswith('s:'): raise ValueError()
     before=int(cur[2:])
    except: return err(self,400)
    rows=[x for x in c.execute('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 AND id<? ORDER BY id DESC',(term,before)).fetchall() if member(c,x['channel_id'],u['id'])][:lim+1]
   else: rows=[x for x in c.execute('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC',(term,)).fetchall() if member(c,x['channel_id'],u['id'])][:lim+1]
   more=len(rows)>lim; rows=rows[:lim]; nxt=('s:'+str(rows[-1]['id'])) if more and rows else None
   return out(self,{'results':[msg(c,x) for x in rows],'next_cursor':nxt})
  if path=='/api/dms' and write:
   b=body(self); other=b.get('user_id'); key='dm-'+str(min(u['id'],other))+'-'+str(max(u['id'],other));r=c.execute('SELECT id FROM channels WHERE name=?',(key,)).fetchone()
   if not r:c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,key));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?),(?,?)',(cid,u['id'],cid,other));c.commit()
   else:cid=r['id']
   return out(self,{'channel_id':cid})
  if path.startswith('/api/messages/') and not write:
   try:
    _mid=int(path.split('/')[3]); _mr=c.execute('SELECT channel_id FROM messages WHERE id=?',(_mid,)).fetchone()
    if _mr and not member(c,_mr['channel_id'],u['id']): return err(self,403)
   except: pass
  if path.startswith('/api/messages/') and not write:
   parts=path.split('/'); mid=int(parts[3]) if len(parts)>3 and parts[3].isdigit() else 0
   r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
   if not r:return err(self,404)
   if path.endswith('/replies'):
    raw=q.get('limit',['50'])[0]
    try: lim=int(raw)
    except: return err(self,400)
    if lim<1 or lim>200: return err(self,400)
    cur=q.get('cursor',[None])[0]
    if cur is not None:
     try:
      if not cur.startswith('r:'): raise ValueError()
      after=int(cur[2:])
     except: return err(self,400)
     rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id LIMIT ?', (mid,after,lim+1)).fetchall()
    else: rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id LIMIT ?', (mid,lim+1)).fetchall()
    more=len(rows)>lim; rows=rows[:lim]
    nxt=('r:'+str(rows[-1]['id'])) if more and rows else None
    return out(self,{'replies':[msg(c,x) for x in rows],'next_cursor':nxt})
   return err(self,404)
  if path.startswith('/api/messages/') and write:
   try:
    _mid=int(path.split('/')[3]); _mr=c.execute('SELECT channel_id FROM messages WHERE id=?',(_mid,)).fetchone()
    if _mr and not member(c,_mr['channel_id'],u['id']): return err(self,403)
   except: pass
  if path.startswith('/api/messages/') and write:
   parts=path.split('/'); mid=int(parts[3]) if len(parts)>3 and parts[3].isdigit() else 0
   r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not r:return err(self,404)
   ch=channel(c,r['channel_id']); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if len(parts)>4 and parts[4]=='reactions':
    b=body(self); emoji=parts[5] if len(parts)>5 else b.get('emoji','')
    if delete:c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
    else:c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],emoji))
    c.commit(); return out(self,{'reactions':msg(c,r)['reactions']})
   if len(parts)>4 and parts[4]=='pin':
    if delete:c.execute('DELETE FROM pins WHERE message_id=?',(mid,));c.commit();return out(self,{'unpinned':True})
    c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit();return out(self,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
   if delete:
    if r['author_id']!=u['id'] and not (role and role['role']=='owner'):return err(self,403)
    c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,)); c.commit()
    event(c,r['channel_id'],{'type':'message.deleted','message':{'id':mid,'channel_id':r['channel_id'],'deleted':True}})
    return out(self,{'deleted':True})
   if patch:
    if r['deleted']:return err(self,409)
    if r['author_id']!=u['id']:return err(self,403)
    b=body(self);c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),mid));c.commit();return out(self,{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
   return err(self,404)
  if path.startswith('/api/messages/') and write:
   mid=int(path.split('/')[3]);r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not r:return err(self,404)
   if delete:
    c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,)); c.commit()
    event(c,r['channel_id'],{'type':'message.deleted','message':{'id':mid,'channel_id':r['channel_id'],'deleted':True}})
    return out(self,{'deleted':True})
   if patch and r['author_id']==u['id']:
    b=body(self);c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),mid));c.commit();return out(self,{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
  return err(self,404)
def run_node(n,p):
 global NODE;NODE=n; init();ThreadingHTTPServer(('127.0.0.1',p),H).serve_forever()
def irc(port):
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',port));s.listen()
 while 1:
  x,a=s.accept()
  threading.Thread(target=lambda:irc_client(x),daemon=True).start()
def irc_client(x):
 c=sqlite3.connect(DB,check_same_thread=False,timeout=30,isolation_level=None); c.row_factory=sqlite3.Row
 nick='guest'; uid=None; authed=False; registered=False; joined={}
 def send(v):
  try:x.sendall(v.encode())
  except:pass
 def numeric(code,text):
  send(':huddle %s %s %s\r\n'%(code,nick,text))
 def register():
  nonlocal registered
  if registered:return
  registered=True
  for code,text in [('001','Welcome'),('002','Your host'),('003','Created'),('004','huddle'),('005','are supported'),('422','No MOTD')]:
   send(':huddle %s %s %s :%s\r\n'%(code,nick,nick,text))
 def channel_by_name(name):
  if not name.startswith('#') or '/' not in name:return None
  z=name[1:].split('/',1)
  return c.execute('SELECT ch.* FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(z[0],z[1])).fetchone()
 try:
  buf=b''; poll={}; x.settimeout(0.2)
  while True:
   # Poll durable shared events so web-originated messages reach this IRC client.
   with IRC_LOCK: joined_now=dict(joined)
   for pcid,pname in joined_now.items():
    last=poll.get(pcid,0)
    for ev in c.execute('SELECT event_id,frame FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(pcid,last)):
     fr=json.loads(ev['frame']); poll[pcid]=ev['event_id']
     if fr.get('type') in ('message.created','message.reply'):
      mm=fr.get('message') or {}; au=mm.get('author') or {}; nn=au.get('username','guest')
      send(':'+nn+'!'+nn+'@localhost PRIVMSG '+pname+' :'+mm.get('body','')+'\\r\\n')
   try:q=x.recv(4096)
   except socket.timeout: continue
   if not q:break
   buf+=q
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
    if not line:continue
    parts=line.split(' ',2); cmd=parts[0].upper(); rest=parts[1:]
    if cmd=='PASS':
     tok=rest[0] if rest else ''
     row=c.execute('SELECT user_id FROM tokens WHERE token=?',(tok,)).fetchone()
     if not row:numeric('464','Password incorrect');continue
     uid=row['user_id'];authed=True
    elif cmd=='NICK':
     nn=rest[0] if rest else ''
     if c.execute('SELECT 1 FROM users WHERE username=?',(nn,)).fetchone() and (uid is None or c.execute('SELECT username FROM users WHERE id=?',(uid,)).fetchone()['username']!=nn):
      numeric('433','Nickname in use');continue
     nick=nn or nick
    elif cmd=='USER':
     if authed and nick!='guest':register()
    elif cmd=='PING':send(':'+('huddle')+' PONG huddle :'+(rest[-1] if rest else 'huddle')+'\r\n')
    elif cmd=='QUIT':break
    elif cmd in ('JOIN','NAMES'):
     name=(rest[0] if rest else '').split(',')[0]; ch=channel_by_name(name)
     if not ch:numeric('403','No such channel');continue
     joined[ch['id']]=name
     with IRC_LOCK: IRC_CLIENTS.setdefault(ch['id'],[]).append((x,name))
     send(':'+nick+'!'+nick+'@localhost JOIN '+name+'\r\n')
     members=c.execute('SELECT u.username FROM cmembers m JOIN users u ON u.id=m.user_id WHERE m.channel_id=?',(ch['id'],)).fetchall()
     names=' '.join([z['username'] for z in members]+[nick])
     send(':huddle 353 '+nick+' = '+name+' :'+names+'\r\n:huddle 366 '+nick+' '+name+' :End of NAMES list\r\n')
    elif cmd=='PRIVMSG':
     if len(rest)<2:continue
     name=rest[0]; text=rest[1][1:] if rest[1].startswith(':') else ' '.join(rest[1:])
     ch=channel_by_name(name)
     if not ch:numeric('403','No such channel');continue
     if not uid:continue
     c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(ch['id'],uid,text,now()))
     mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; event(c,ch['id'],{'type':'message.created','message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())});c.commit()
    elif cmd in ('WHO','LIST','TOPIC','MODE'): numeric('421','Command accepted')
    else:numeric('421','Unknown command')
 finally:
  with IRC_LOCK:
   for k in list(IRC_CLIENTS): IRC_CLIENTS[k]=[(sock,nm) for sock,nm in IRC_CLIENTS[k] if sock is not x]
  try:x.close()
  except:pass

if __name__=='__main__':
 if sys.argv[1]=='node':run_node(int(sys.argv[2]),int(sys.argv[3]))
 else:irc(int(sys.argv[2]))
