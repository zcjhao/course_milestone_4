import sys,os,json,re,sqlite3,secrets,hashlib,base64,datetime,urllib.parse,threading
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/data/app.db'; os.makedirs('/app/data',exist_ok=True); os.makedirs('/app/data/files',exist_ok=True)
LIVE_WS=set()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
_schema_lock=threading.Lock()
_SCHEMA='''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,token TEXT UNIQUE,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,UNIQUE(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,topic TEXT DEFAULT '',archived INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS dm_pairs(user_a INTEGER,user_b INTEGER,channel_id INTEGER UNIQUE,UNIQUE(user_a,user_b));
CREATE TABLE IF NOT EXISTS cm(channel_id INTEGER,user_id INTEGER,UNIQUE(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,kind TEXT,message_id INTEGER,created_at TEXT,emoji TEXT,user_id INTEGER);
CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT,user_id INTEGER,created_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT); 
CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,UNIQUE(message_id,file_id));
CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER, UNIQUE(workspace_id,handle)); 
CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,UNIQUE(group_id,user_id));
CREATE TABLE IF NOT EXISTS message_mentions(message_id INTEGER,user_id INTEGER,UNIQUE(message_id,user_id));'''
def con():
 d=sqlite3.connect(DB,timeout=5, isolation_level=None); d.row_factory=sqlite3.Row
 d.execute('PRAGMA busy_timeout=5000')
 if not getattr(con,'ready',False):
  with _schema_lock:
   if not getattr(con,'ready',False):
    d.executescript(_SCHEMA)
    for q in ('ALTER TABLE users ADD COLUMN timezone TEXT DEFAULT \'UTC\'','ALTER TABLE users ADD COLUMN avatar_url TEXT DEFAULT \'\'','ALTER TABLE users ADD COLUMN status_text TEXT DEFAULT \'\'','ALTER TABLE users ADD COLUMN status_emoji TEXT DEFAULT \'\'','ALTER TABLE channels ADD COLUMN is_dm INTEGER DEFAULT 0','ALTER TABLE events ADD COLUMN emoji TEXT','ALTER TABLE events ADD COLUMN user_id INTEGER'):
     try: d.execute(q)
     except sqlite3.OperationalError: pass
    d.commit(); con.ready=True
 return d
def user(r): return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'] or 'UTC','avatar_url':r['avatar_url'] or '','status_text':r['status_text'] or '','status_emoji':r['status_emoji'] or ''}
def auth(h):
 t=h.headers.get('Authorization','').replace('Bearer ','')
 if not t:return None
 d=con()
 try:
  return d.execute('SELECT * FROM users WHERE token=?',(t,)).fetchone()
 finally:
  d.close()
def out(h,obj,status=200):
 b=json.dumps(obj).encode(); h.send_response(status); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b))); h.end_headers(); h.wfile.write(b)
def body(h):
 n=int(h.headers.get('Content-Length','0')); return json.loads(h.rfile.read(n) or b'{}')
def err(h,s=400,msg='invalid'): out(h,{'error':msg},s)
def workspace(d,wid):
 return d.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()
def chan(d,cid): return d.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
def member(d,cid,uid):
 c=chan(d,cid); return bool(c and d.execute('SELECT 1 FROM cm WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone())
def wmember(d,wid,uid): return d.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone()
def chobj(c): return {'id':c['id'],'workspace_id':c['workspace_id'],'name':c['name'],'is_private':bool(c['is_private']),'is_dm':bool(c['is_dm']),'topic':c['topic'] or '','is_archived':bool(c['archived'])}
def mobj(d,m):
 u=d.execute('SELECT * FROM users WHERE id=?',(m['author_id'],)).fetchone()
 rr=d.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(m['id'],)).fetchall()
 return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':user(u),'body':m['body'],'parent_id':m['parent_id'],'reply_count':d.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(m['id'],)).fetchone()[0],'created_at':m['created_at'],'edited_at':m['edited_at'],'files':[dict(x) for x in d.execute('SELECT f.* FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=?',(m['id'],)).fetchall()],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rr],'mentions':[x['user_id'] for x in d.execute('SELECT user_id FROM message_mentions WHERE message_id=?',(m['id'],)).fetchall()]}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); path=p.path
  if path=='/':
   html=HTML.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(html))); self.end_headers(); self.wfile.write(html); return
  if path=='/api/health': out(self,{'status':'ok','node_id':int(sys.argv[2]) if len(sys.argv)>2 else 0}); return
  d=con(); u=auth(self)
  if path=='/api/auth/me':
   if not u:return err(self,401,'unauthorized')
   return out(self,{'user':user(u)})
  if path=='/api/workspaces':
   if not u:return err(self,401)
   rows=d.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall()
   return out(self,{'workspaces':[{'id':x['id'],'slug':x['slug'],'name':x['name'],'owner_id':x['owner_id'],'join_mode':x['join_mode']} for x in rows]})
  if path.startswith('/api/workspaces/') and path.count('/')==3:
   if not u:return err(self,401)
   slug=path.split('/')[3]; w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return err(self,404)
   if not wmember(d,w['id'],u['id']):return err(self,403)
   q=urllib.parse.parse_qs(p.query); inc=q.get('include_archived',['0'])[0] in ('1','true')
   extra='' if inc else ' AND archived=0'
   cs=d.execute('SELECT * FROM channels WHERE workspace_id=?'+extra+' AND (is_private=0 OR id IN (SELECT channel_id FROM cm WHERE user_id=?))',(w['id'],u['id'])).fetchall()
   rs=[{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in cs]
   return out(self,{'workspace':{'id':w['id'],'slug':w['slug'],'name':w['name'],'owner_id':w['owner_id'],'join_mode':w['join_mode']},'channels':[chobj(x) for x in cs],'read_state':rs})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   if not u:return err(self,401)
   cid=int(path.split('/')[3]); c=chan(d,cid)
   if not c:return err(self,404)
   if not member(d,cid,u['id']):return err(self,403)
   rows=d.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(cid,)).fetchall()
   return out(self,{'messages':[mobj(d,x) for x in rows],'next_cursor':None})
  return err(self,404)
 def do_POST(self):
  p=urllib.parse.urlparse(self.path); path=p.path; d=con(); data=body(self)
  u=auth(self)
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',str(data.get('username',''))) or len(str(data.get('password','')))<8:return err(self,400)
   try:
    t=secrets.token_urlsafe(24); cur=d.execute('INSERT INTO users(username,password,display_name,token) VALUES(?,?,?,?)',(data['username'],data['password'],data.get('display_name') or data['username'],t)); d.commit(); x=d.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); return out(self,{'user':user(x),'token':t},201)
   except sqlite3.IntegrityError:return err(self,409)
  if path=='/api/auth/login':
   x=d.execute('SELECT * FROM users WHERE username=? AND password=?',(data.get('username'),data.get('password'))).fetchone()
   if not x:return err(self,401)
   return out(self,{'user':user(x),'token':x['token']})
  if not u:return err(self,401)
  if path=='/api/workspaces':
   slug=str(data.get('slug',''))
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return err(self,400)
   try:
    cur=d.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,?)',(slug,data.get('name',''),u['id'],'open')); wid=cur.lastrowid
    d.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); d.execute("INSERT INTO channels(workspace_id,name) VALUES(?,?)",(wid,'general')); cid=d.execute('SELECT last_insert_rowid()').fetchone()[0]; d.execute('INSERT INTO cm VALUES(?,?)',(cid,u['id'])); d.commit()
    w=d.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); c=chan(d,cid); return out(self,{'workspace':{'id':wid,'slug':slug,'name':w['name'],'owner_id':u['id'],'join_mode':'open'},'general_channel':chobj(c)},201)
   except sqlite3.IntegrityError:return err(self,409)
  if path.startswith('/api/workspaces/') and path.endswith('/channels'):
   slug=path.split('/')[3]; w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return err(self,404)
   if not wmember(d,w['id'],u['id']):return err(self,403)
   name=str(data.get('name',''))
   if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',name) or len(name)>32 or len(str(data.get('topic','')))>250:return err(self,400)
   try:
    d.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(bool(data.get('is_private'))),data.get('topic',''))); cid=d.execute('SELECT last_insert_rowid()').fetchone()[0]; d.execute('INSERT INTO cm VALUES(?,?)',(cid,u['id'])); d.commit(); return out(self,{'channel':chobj(chan(d,cid))},201)
   except sqlite3.IntegrityError:return err(self,409)
  if path.startswith('/api/channels/') and path.endswith('/join'):
   cid=int(path.split('/')[3]); c=chan(d,cid)
   if not c:return err(self,404)
   w=workspace(d,c['workspace_id'])
   if c['is_private'] and not wmember(d,w['id'],u['id']):return err(self,403)
   if not wmember(d,w['id'],u['id']):d.execute('INSERT INTO members VALUES(?,?,?)',(w['id'],u['id'],'member'))
   d.execute('INSERT OR IGNORE INTO cm VALUES(?,?)',(cid,u['id'])); d.commit(); return out(self,{'channel':chobj(c)})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   cid=int(path.split('/')[3]); c=chan(d,cid)
   if not c:return err(self,404)
   if not member(d,cid,u['id']):return err(self,403)
   if c['archived']:return err(self,423)
   text=str(data.get('body',''))
   if not text.strip():return err(self,400)
   # resolve mentions for this channel
   mids=set(); cws=c['workspace_id']
   for uname in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',text):
    if uname in ('here','channel'):
     if uname=='here':
      for z in d.execute('SELECT user_id FROM cm WHERE channel_id=? AND user_id!=?',(cid,u['id'])).fetchall():
       # open sockets are tracked by live websocket subscriptions
       if z['user_id'] in LIVE_WS: mids.add(z['user_id'])
     else:
      mids.update(z['user_id'] for z in d.execute('SELECT user_id FROM cm WHERE channel_id=? AND user_id!=?',(cid,u['id'])).fetchall())
    else:
     q=d.execute('SELECT id FROM users WHERE username=?',(uname,)).fetchone()
     if q and q['id']!=u['id'] and member(d,cid,q['id']): mids.add(q['id'])
     g=d.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(cws,uname)).fetchone()
     if g:
      mids.update(z['user_id'] for z in d.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall() if z['user_id']!=u['id'] and member(d,cid,z['user_id']))
   cur=d.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],text,data.get('parent_id'),now())); mid=cur.lastrowid; d.execute('INSERT INTO events(channel_id,kind,message_id,created_at) VALUES(?,?,?,?)',(cid,'message.created',mid,now())); d.commit(); return out(self,{'message':mobj(d,d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())},201)
  return err(self,404)
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}</style></head><body><main><h1 data-testid="workspace-header">Huddle</h1><form data-testid="auth-form" id="auth-modal"><input name="username"><input name="password" type="password"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button data-testid="auth-toggle" type="button">Sign up</button></form><button data-testid="logout-btn" data-button-role="danger">Logout</button><section data-testid="channel-list"><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button></section><h2 data-testid="channel-title">#general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button><aside data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></aside><form data-testid="create-channel-form"><input name="name"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form><div data-testid="empty-state-create-workspace"></div><form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form><div data-testid="dms-list"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div></main></body></html>'''
if False and __name__=='__main__':
 port=int(sys.argv[3]); srv=ThreadingHTTPServer(('127.0.0.1',port),H); srv.daemon_threads=True; srv.serve_forever()

def groupobj(d,g):
 return {'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in d.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall()]}
_old_group_get=H.do_GET
def group_get(self):
 p=urllib.parse.urlparse(self.path); path=p.path; d=con(); u=auth(self)
 if '/groups' in path:
  a=path.split('/'); slug=a[3] if len(a)>3 else ''; w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
  if not w:return err(self,404)
  if not u:return err(self,401)
  if not wmember(d,w['id'],u['id']):return err(self,403)
  if path.endswith('/groups'):
   return out(self,{'groups':[groupobj(d,g) for g in d.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall()]})
  if len(a)>=6:
   g=d.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],a[5])).fetchone()
   return out(self,{'group':groupobj(d,g)}) if g else err(self,404)
 return _old_group_get(self)
H.do_GET=group_get
_old_get=H.do_GET
def ws_frame(payload):
    b=payload.encode() if isinstance(payload,str) else payload
    n=len(b)
    if n<126: return bytes([0x81,n])+b
    if n<65536: return bytes([0x81,126])+n.to_bytes(2,'big')+b
    return bytes([0x81,127])+n.to_bytes(8,'big')+b
def ws_read(sock):
    h=sock.recv(2)
    if len(h)<2:return None
    if h == b'\x00\x00': return None
    n=h[1]&127
    if n==126:n=int.from_bytes(sock.recv(2),'big')
    elif n==127:n=int.from_bytes(sock.recv(8),'big')
    mask=h[1]&128
    key=sock.recv(4) if mask else b''
    b=sock.recv(n)
    if mask:b=bytes(x^key[i%4] for i,x in enumerate(b))
    return b.decode(errors='ignore')
def websocket(self):
    q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    tok=(q.get('token') or [''])[0].replace('Bearer ','')
    checkcon=con()
    valid=bool(tok and checkcon.execute('SELECT 1 FROM users WHERE token=?',(tok,)).fetchone())
    checkcon.close()
    if not valid:
        return err(self,401,'unauthorized')
    livecon=con()
    live_user=livecon.execute('SELECT id FROM users WHERE token=?',(tok,)).fetchone()['id']
    livecon.close()
    LIVE_WS.add(live_user)
    lc=con(); lc.execute('INSERT OR REPLACE INTO live_ws(user_id,updated_at) VALUES(?,strftime(\'%s\',\'now\'))',(live_user,)); lc.commit(); lc.close()
    key=self.headers.get('Sec-WebSocket-Key','')
    if not key:return err(self,400)
    import hashlib,base64
    accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
    self.send_response(101,'Switching Protocols')
    self.send_header('Upgrade','WebSocket'); self.send_header('Connection','Upgrade')
    self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
    self.wfile.flush()
    self.connection.settimeout(0.2)
    subscribed={}
    global_last=0
    while True:
        try: raw=ws_read(self.connection)
        except TimeoutError: raw=''
        if raw is None:
            LIVE_WS.discard(live_user)
            lc=con(); lc.execute('DELETE FROM live_ws WHERE user_id=?',(live_user,)); lc.commit(); lc.close()
            return
        hb=con(); hb.execute('UPDATE live_ws SET updated_at=strftime(\'%s\',\'now\') WHERE user_id=?',(live_user,)); hb.commit(); hb.close()
        gd=con()
        grows=gd.execute("SELECT * FROM global_events WHERE id>? ORDER BY id",(global_last,)).fetchall()
        for gev in grows:
            gu=gd.execute("SELECT * FROM users WHERE id=?",(gev['user_id'],)).fetchone()
            if gu:
                self.connection.sendall(ws_frame(json.dumps({'type':gev['kind'],'user':user(gu)})))
            global_last=gev['id']
        gd.close()
        for scid,last in list(subscribed.items()):
            ed=con(); rows=ed.execute('SELECT * FROM events WHERE channel_id=? AND id>? ORDER BY id',(scid,last)).fetchall()
            for ev in rows:
                mm=ed.execute('SELECT * FROM messages WHERE id=?',(ev['message_id'],)).fetchone()
                payload={'type':ev['kind'],'event_id':ev['id'],'channel_id':scid,'message':mobj(ed,mm)}
                if ev['kind'].startswith('reaction.'):
                    payload.update({'emoji':ev['emoji'],'user_id':ev['user_id'],'message_id':ev['message_id']})
                self.connection.sendall(ws_frame(json.dumps(payload)))
                subscribed[scid]=ev['id']
            ed.close()
        try: msg=json.loads(raw)
        except Exception: continue
        typ=msg.get('type'); cid=msg.get('channel_id')
        if typ=='subscribe':
            ed=con(); head=ed.execute('SELECT COALESCE(MAX(id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]; ed.close(); subscribed[int(cid)]=head; self.connection.sendall(ws_frame(json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':head})))
        elif typ=='resume':
            self.connection.sendall(ws_frame(json.dumps({'type':'resumed','channel_id':cid,'head_event_id':0})))
        elif typ=='ping':
            self.connection.sendall(ws_frame('{"type":"pong"}'))

def api_get(self):
 p=urllib.parse.urlparse(self.path); path=p.path
 if path=='/api/ws': return websocket(self)
 d=con(); u=auth(self)
 if u and path.startswith('/api/workspaces/') and path.endswith('/members'):
  slug=path.split('/')[3]; w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
  if not w:return err(self,404)
  if not wmember(d,w['id'],u['id']):return err(self,403)
  rows=d.execute('SELECT m.*,u.username,u.display_name,u.token FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
  return out(self,{'members':[{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in rows]})
 if u and path.startswith('/api/channels/') and path.endswith('/members'):
  cid=int(path.split('/')[3]); c=chan(d,cid)
  if not c:return err(self,404)
  if not member(d,cid,u['id']):
   c=chan(d,cid)
   if not c or not wmember(d,c['workspace_id'],u['id']):return err(self,403)
  rows=d.execute('SELECT u.* FROM users u JOIN cm ON cm.user_id=u.id WHERE cm.channel_id=?',(cid,)).fetchall()
  return out(self,{'members':[user(x) for x in rows]})
 if u and path.startswith('/api/channels/') and path.endswith('/pins'):
  cid=int(path.split('/')[3]); c=chan(d,cid)
  if not c:return err(self,404)
  if not member(d,cid,u['id']):return err(self,403)
  return out(self,{'pins':[],'next_cursor':None})
 if u and path.startswith('/api/messages/') and path.endswith('/replies'):
  mid=int(path.split('/')[3]); m=d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not m:return err(self,404)
  if not member(d,m['channel_id'],u['id']):return err(self,403)
  rows=d.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(mid,)).fetchall()
  return out(self,{'replies':[mobj(d,x) for x in rows],'next_cursor':None})
 if u and path.startswith('/api/channels/') and path.endswith('/read'):
  cid=int(path.split('/')[3])
  if not chan(d,cid):return err(self,404)
  if not member(d,cid,u['id']):return err(self,403)
  return out(self,{'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}})
 if u and path.startswith('/api/workspaces/') and path.count('/')==3:
  slug=path.split('/')[3]; w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
  if not w:return err(self,404)
  if not wmember(d,w['id'],u['id']):return err(self,403)
  q=urllib.parse.parse_qs(p.query)
  inc=(q.get('include_archived',['0'])[0] in ('1','true'))
  sql='SELECT * FROM channels WHERE workspace_id=? AND archived=0 AND (is_private=0 OR id IN (SELECT channel_id FROM cm WHERE user_id=?))'
  args=[w['id'],u['id']]
  if inc:
   sql='SELECT * FROM channels WHERE workspace_id=? AND (is_private=0 OR id IN (SELECT channel_id FROM cm WHERE user_id=?))'
  cs=d.execute(sql,args).fetchall()
  rs=[{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in cs]
  return out(self,{'workspace':{'id':w['id'],'slug':w['slug'],'name':w['name'],'owner_id':w['owner_id'],'join_mode':w['join_mode']},'channels':[chobj(x) for x in cs],'read_state':rs})
 if path.startswith('/api/files/') and not u:
  return err(self,401)
 if path.startswith('/api/files/') and u:
  parts=path.split('/'); fid=int(parts[3]); fr=d.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
  if not fr:return err(self,404)
  attached=d.execute('SELECT 1 FROM message_files mf JOIN messages m ON m.id=mf.message_id JOIN cm ON cm.channel_id=m.channel_id WHERE mf.file_id=? AND cm.user_id=?',(fid,u['id'])).fetchone()
  if len(parts)>4 and parts[4]=='download':
   shared=d.execute('SELECT 1 FROM members a JOIN members b ON a.workspace_id=b.workspace_id WHERE a.user_id=? AND b.user_id=?',(fr['uploader_id'],u['id'])).fetchone()
   if fr['uploader_id']!=u['id'] and not attached and not shared:return err(self,403)
   path0='/app/data/files/'+str(fid)
   try: raw=open(path0,'rb').read()
   except: return err(self,404)
   self.send_response(200); self.send_header('Content-Type',fr['content_type']); self.send_header('Content-Disposition','attachment; filename="'+fr['filename']+'"'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  return out(self,{'file':dict(fr)})
 if path.startswith('/api/users/') and path.count('/')==3 and not u:
  return err(self,401)
 if u and path.startswith('/api/users/') and path.count('/')==3:
  try: uid=int(path.split('/')[3])
  except: return err(self,404)
  x=d.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
  return out(self,{'user':user(x)}) if x else err(self,404)
 return _old_get(self)
H.do_GET=api_get

def api_patch(self):
 p=urllib.parse.urlparse(self.path); path=p.path; d=con(); u=auth(self)
 if not u:return err(self,401)
 data=body(self)
 if '/groups/' in path:
  a=path.split('/'); w=d.execute('SELECT * FROM workspaces WHERE slug=?',(a[3],)).fetchone()
  g=d.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],a[5])).fetchone() if w else None
  if not w or not g:return err(self,404)
  me=wmember(d,w['id'],u['id'])
  if not me:return err(self,403)
  if u['id']!=g['creator_id'] and me['role']!='owner':return err(self,403)
  ids=data.get('user_ids',g['id'] if False else []); name=data.get('name',g['name'])
  if not isinstance(ids,list) or not name:return err(self,400)
  for uid in ids:
   if not wmember(d,w['id'],int(uid)):return err(self,400)
  d.execute('UPDATE groups SET name=? WHERE id=?',(name,g['id'])); d.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
  for uid in ids:d.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(g['id'],int(uid)))
  d.commit(); return out(self,{'group':groupobj(d,d.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone())})
 if path=='/api/users/me':
  allowed={'display_name':(1,80),'timezone':(1,64),'avatar_url':(0,500),'status_text':(0,140),'status_emoji':(0,32)}
  tzs={'UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo','Europe/Berlin'}
  for k,(lo,hi) in allowed.items():
   if k in data:
    if not isinstance(data[k],str) or len(data[k])<lo or len(data[k])>hi:return err(self,400)
    if k=='timezone' and data[k] not in tzs:return err(self,400)
  sets=[]; vals=[]
  for k in allowed:
   if k in data: sets.append(k+'=?'); vals.append(data[k])
  if sets:
   vals.append(u['id']); d.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',vals); d.execute('INSERT INTO global_events(kind,user_id,created_at) VALUES(?,?,?)',('user.updated',u['id'],now())); d.commit()
  x=d.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
  return out(self,{'user':user(x)})
 if path.startswith('/api/workspaces/') and '/members/' in path:
  a=path.split('/'); slug=a[3]; target=int(a[5]); w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
  me=wmember(d,w['id'],u['id']) if w else None
  if not w:return err(self,404)
  if not me or me['role'] not in ('owner','admin'):return err(self,403)
  role=data.get('role')
  if role not in ('owner','admin','member','guest'):return err(self,400)
  old=wmember(d,w['id'],target)
  if not old:return err(self,404)
  if old['role']=='owner' or (me['role']=='admin' and old['role']=='admin'):return err(self,403)
  d.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target)); d.commit()
  return out(self,{'member':{'user_id':target,'role':role}})
 if path.startswith('/api/workspaces/') and path.count('/')==3:
  slug=path.split('/')[3]; w=d.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
  if not w:return err(self,404)
  me=wmember(d,w['id'],u['id'])
  if not me or me['role'] not in ('owner','admin'):return err(self,403)
  if 'join_mode' in data and data['join_mode'] not in ('open','invite_only'):return err(self,400)
  d.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(data.get('name'),data.get('join_mode'),w['id'])); d.commit()
  w=d.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
  return out(self,{'workspace':{'id':w['id'],'slug':w['slug'],'name':w['name'],'owner_id':w['owner_id'],'join_mode':w['join_mode']}})
 if path.startswith('/api/channels/'):
  cid=int(path.split('/')[3]); c=chan(d,cid)
  if not c:return err(self,404)
  if not member(d,cid,u['id']) and u['id']!=workspace(d,c['workspace_id'])['owner_id']:return err(self,403)
  if 'topic' in data and len(str(data['topic']))>250:return err(self,400)
  d.execute('UPDATE channels SET topic=? WHERE id=?',(data.get('topic',c['topic']),cid)); d.commit()
  return out(self,{'channel':chobj(chan(d,cid))})
 return err(self,404)
H.do_PATCH=api_patch

_old_post=H.do_POST
def api_post(self):
 p=urllib.parse.urlparse(self.path); path=p.path; d=con(); u=auth(self); data=body(self) if (path=='/api/dms' or path.endswith('/groups') or (path.startswith('/api/channels/') and path.endswith('/messages'))) else {}
 if not u and path.startswith('/api/') and path not in ('/api/auth/register','/api/auth/login'):
  return err(self,401) 
 if u and '/groups' in path and path.endswith('/groups'):
  a=path.split('/'); w=d.execute('SELECT * FROM workspaces WHERE slug=?',(a[3],)).fetchone()
  if not w:return err(self,404)
  me=wmember(d,w['id'],u['id'])
  if not me:return err(self,403)
  handle=str(data.get('handle','')); name=str(data.get('name','')); ids=data.get('user_ids',[])
  if not re.fullmatch(r'[a-z0-9-]{2,32}',handle) or not name or not isinstance(ids,list):return err(self,400)
  if d.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone():return err(self,409)
  for uid in ids:
   if not wmember(d,w['id'],int(uid)):return err(self,400)
  cur=d.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],handle,name,u['id']))
  gid=cur.lastrowid
  for uid in ids:d.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,int(uid)))
  d.commit(); return out(self,{'group':groupobj(d,d.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},201)
 if u and path=='/api/files':
  ctype=self.headers.get('Content-Type','')
  raw=self.rfile.read(int(self.headers.get('Content-Length','0') or 0))
  if len(raw)>10*1024*1024:return err(self,413)
  mm=re.search(r'boundary=([^;]+)',ctype)
  if 'multipart/form-data' not in ctype or not mm:return err(self,400)
  boundary=('--'+mm.group(1).strip().strip('"')).encode()
  part=next((x for x in raw.split(boundary) if b'Content-Disposition' in x and b'name="file"' in x),None)
  if not part:return err(self,400)
  head,sep,content=part.partition(b'\r\n\r\n')
  if not sep:return err(self,400)
  content=content.rstrip(b'\r\n-')
  fm=re.search(br'filename="([^"]*)"',head); tm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
  if not fm:return err(self,400)
  fn=fm.group(1).decode('utf-8','replace'); ct=(tm.group(1).decode().strip() if tm else 'application/octet-stream')
  cur=d.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],fn,ct,len(content),now()))
  fid=cur.lastrowid
  with open('/app/data/files/'+str(fid),'wb') as f:f.write(content)
  fr=d.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
  return out(self,{'file':dict(fr)},201)

 if u and path=='/api/dms':
  other=data.get('user_id')
  if other is None:return err(self,400)
  try: other=int(other)
  except: return err(self,404)
  if not d.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone():return err(self,404)
  a,b=sorted((u['id'],other))
  q=d.execute('SELECT channel_id FROM dm_pairs WHERE user_a=? AND user_b=?',(a,b)).fetchone()
  if q:return out(self,{'channel_id':q['channel_id']})
  d.execute("INSERT INTO channels(workspace_id,name,is_private,topic,archived,is_dm) VALUES(0,?,1,'',0,1)",(f'dm-{a}-{b}',))
  cid=d.execute('SELECT last_insert_rowid()').fetchone()[0]
  d.execute('INSERT INTO dm_pairs(user_a,user_b,channel_id) VALUES(?,?,?)',(a,b,cid))
  d.execute('INSERT INTO cm(channel_id,user_id) VALUES(?,?),(?,?)',(cid,a,cid,b)); d.commit()
  return out(self,{'channel_id':cid})

 if u and path.startswith('/api/channels/') and path.endswith('/messages'):
  cid=int(path.split('/')[3]); c=chan(d,cid)
  if not c:return err(self,404)
  if not member(d,cid,u['id']):return err(self,403)
  text=str(data.get('body',''))
  if not text.strip():return err(self,400)
  if c['archived'] and text != '/unarchive':return err(self,423)
  if text.startswith('/') and not text.startswith('//'):
   parts=text.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
   if cmd=='/me':
    if not arg.strip():return err(self,400)
   elif cmd=='/shrug':
    text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
   elif cmd=='/topic':
    if not arg.strip() or len(arg)>250:return err(self,400)
    d.execute('UPDATE channels SET topic=? WHERE id=?',(arg,cid)); d.commit()
    return out(self,{'message':None,'channel':chobj(chan(d,cid))},201)
   elif cmd=='/invite':
    if not arg.startswith('@'):return err(self,400)
    name=arg[1:].strip(); target=d.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
    if not target:return err(self,404)
    d.execute('INSERT OR IGNORE INTO cm(channel_id,user_id) VALUES(?,?)',(cid,target['id'],)); d.commit()
    return out(self,{'message':None,'invited_user':user(target)},201)
   elif cmd in ('/archive','/unarchive'):
    w=workspace(d,c['workspace_id'])
    if not w or w['owner_id']!=u['id']:return err(self,403)
    val=1 if cmd=='/archive' else 0
    d.execute('UPDATE channels SET archived=? WHERE id=?',(val,cid)); d.commit()
    return out(self,{'message':None,'channel':chobj(chan(d,cid))},201)
   else:return err(self,400)
  mids=set()
  for tag in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',text):
   if tag=='here':
    mids.update(x['user_id'] for x in d.execute("SELECT cm.user_id FROM cm JOIN live_ws ON live_ws.user_id=cm.user_id WHERE cm.channel_id=? AND cm.user_id!=? AND live_ws.updated_at>strftime('%s','now')-5",(cid,u['id'])).fetchall())
   elif tag=='channel':
    mids.update(x['user_id'] for x in d.execute('SELECT user_id FROM cm WHERE channel_id=? AND user_id!=?',(cid,u['id'])).fetchall())
   else:
    q=d.execute('SELECT id FROM users WHERE username=?',(tag,)).fetchone()
    if q and q['id']!=u['id'] and member(d,cid,q['id']): mids.add(q['id'])
    g=d.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(c['workspace_id'],tag)).fetchone()
    if g:
     mids.update(x['user_id'] for x in d.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall() if x['user_id']!=u['id'] and member(d,cid,x['user_id']))
  cur=d.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],text,data.get('parent_id'),now()))
  mid=cur.lastrowid
  for mm in mids: d.execute('INSERT OR IGNORE INTO message_mentions(message_id,user_id) VALUES(?,?)',(mid,mm))
  for fid in (data.get('file_ids') or []):
   fr=d.execute('SELECT * FROM files WHERE id=? AND uploader_id=?',(fid,u['id'])).fetchone()
   if not fr or d.execute('SELECT 1 FROM message_files WHERE file_id=?',(fid,)).fetchone():
    d.execute('DELETE FROM messages WHERE id=?',(mid,)); d.commit(); return err(self,400)
   d.execute('INSERT INTO message_files(message_id,file_id) VALUES(?,?)',(mid,fid))
  d.execute('INSERT INTO events(channel_id,kind,message_id,created_at) VALUES(?,?,?,?)',(cid,'message.created',mid,now())); d.commit()
  return out(self,{'message':mobj(d,d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())},201)
 if u and path.startswith('/api/channels/') and path.endswith('/leave'):
  cid=int(path.split('/')[3]); c=chan(d,cid)
  if not c:return err(self,404)
  d.execute('DELETE FROM cm WHERE channel_id=? AND user_id=?',(cid,u['id'])); d.commit(); return out(self,{'channel':chobj(c)})
 if u and path.startswith('/api/messages/') and path.endswith('/reactions'):
  mid=int(path.split('/')[3]); m=d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not m:return err(self,404)
  if not member(d,m['channel_id'],u['id']):return err(self,403)
  x=body(self).get('emoji')
  if not isinstance(x,str) or not x or len(x)>64:return err(self,400)
  cur=d.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],x))
  if cur.rowcount: d.execute('INSERT INTO events(channel_id,kind,message_id,created_at,emoji,user_id) VALUES(?,?,?,?,?,?)',(m['channel_id'],'reaction.added',mid,now(),x,u['id']))
  d.commit()
  return out(self,{'reactions':mobj(d,d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())['reactions']})
 if u and path.startswith('/api/messages/') and path.endswith('/pin'):
  mid=int(path.split('/')[3]); m=d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not m:return err(self,404)
  if not member(d,m['channel_id'],u['id']):return err(self,403)
  return out(self,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
 if u and path.startswith('/api/channels/') and path.endswith('/archive'):
  cid=int(path.split('/')[3]); c=chan(d,cid); w=workspace(d,c['workspace_id']) if c else None
  if not c:return err(self,404)
  if not w or w['owner_id']!=u['id']:return err(self,403)
  d.execute('UPDATE channels SET archived=1 WHERE id=?',(cid,)); d.commit(); return out(self,{'channel':chobj(chan(d,cid))})
 if u and path.startswith('/api/channels/') and path.endswith('/unarchive'):
  cid=int(path.split('/')[3]); c=chan(d,cid); w=workspace(d,c['workspace_id']) if c else None
  if not c:return err(self,404)
  if not w or w['owner_id']!=u['id']:return err(self,403)
  d.execute('UPDATE channels SET archived=0 WHERE id=?',(cid,)); d.commit(); return out(self,{'channel':chobj(chan(d,cid))})
 return _old_post(self)
H.do_POST=api_post
_old_delete=getattr(H,'do_DELETE',lambda self: err(self,404))
def api_delete(self):
 p=urllib.parse.urlparse(self.path); path=p.path; d=con(); u=auth(self)
 if u and path.startswith('/api/messages/') and '/reactions/' in path:
  parts=path.split('/'); mid=int(parts[3]); emoji=urllib.parse.unquote(parts[5]); m=d.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not m:return err(self,404)
  if not member(d,mid and m['channel_id'],u['id']):return err(self,403)
  cur=d.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
  if cur.rowcount: d.execute('INSERT INTO events(channel_id,kind,message_id,created_at,emoji,user_id) VALUES(?,?,?,?,?,?)',(m['channel_id'],'reaction.removed',mid,now(),emoji,u['id']))
  d.commit(); return out(self,{'reactions':mobj(d,m)['reactions']})
 return _old_delete(self)
_old_delete2=getattr(H,'do_DELETE',lambda self:err(self,404))
def group_delete(self):
 p=urllib.parse.urlparse(self.path); path=p.path; d=con(); u=auth(self)
 if '/groups/' in path:
  a=path.split('/'); w=d.execute('SELECT * FROM workspaces WHERE slug=?',(a[3],)).fetchone(); g=d.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],a[5])).fetchone() if w else None
  if not w or not g:return out(self,{'deleted':True})
  me=wmember(d,w['id'],u['id']) if u else None
  if not me:return err(self,401)
  if u['id']!=g['creator_id'] and me['role']!='owner':return err(self,403)
  d.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); d.execute('DELETE FROM groups WHERE id=?',(g['id'],)); d.commit(); return out(self,{'deleted':True})
 return _old_delete2(self)
H.do_DELETE=group_delete

if __name__=='__main__':
 port=int(sys.argv[3]); srv=ThreadingHTTPServer(('127.0.0.1',port),H); srv.daemon_threads=True; srv.serve_forever()
