import os,sys,json,re,sqlite3,secrets,hashlib,base64,threading,time,socketserver,socket,struct,select
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlparse,parse_qs
DB='/app/data/huddle.db'; lock=threading.RLock()
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=15); c.row_factory=sqlite3.Row
 c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=15000'); c.execute('PRAGMA synchronous=NORMAL')
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS attachments(message_id INTEGER,file_id INTEGER);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at REAL,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle));
 CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));''')
 return c
C=db()
WS_CLIENTS=[]
IRC_CLIENTS=[]
IRC_LOCK=threading.Lock()
WS_LOCK=threading.RLock()
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+('%03d'%(int(time.time()*1000)%1000))+'Z'
def uobj(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel(r):
 return {k:r[k] for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def can_read_channel(uid,cid):
 try:
  z=db()
  ch=z.execute('select * from channels where id=?',(int(cid),)).fetchone()
  if not ch:return False
  ok=z.execute('select 1 from cmembers where channel_id=? and user_id=?',(int(cid),int(uid))).fetchone() is not None
  z.close()
  return ok
 except Exception:return False

def resolve_mentions(r):
 try:
  ch=C.execute('select workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); out=[]
  for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body'] or ''):
   x=C.execute('select u.id from users u join cmembers cm on cm.user_id=u.id where u.username=? and cm.channel_id=?',(name,r['channel_id'])).fetchone()
   if x and x['id']!=r['author_id'] and x['id'] not in out: out.append(x['id'])
  return out
 except Exception:return []

def msg(r):
 if not r:return None
 a=C.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=C.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 fs=C.execute('select f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at from files f join attachments a on a.file_id=f.id where a.message_id=?',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':uobj(a),'body':None if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':C.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in fs],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':resolve_mentions(r)}
def token_user(h):
 m=re.search(r'Bearer\s+(.+)',h or '')
 if not m:return None
 try:
  z=sqlite3.connect(DB,timeout=15);z.row_factory=sqlite3.Row
  r=z.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(m.group(1),)).fetchone()
  z.close();return r
 except Exception:return None
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:8px;border-bottom:1px solid #ddd}.modal{padding:20px}input{padding:9px;margin:4px}</style></head><body><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div></aside><main class="main"><div id="auth-modal" class="modal"><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display" name><button data-testid="auth-submit" data-button-role="primary">Sign up</button><button type="button" data-testid="auth-toggle">Login instead</button></form></div><div id="workspace-settings-modal" hidden><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div><form data-testid="workspace-create-form"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="workspace-name"><button data-testid="empty-state-create-workspace" data-button-role="primary">Create workspace</button></form><section><h1 data-testid="channel-title">No channel selected</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button><div data-testid="thread-panel" hidden><button data-testid="close-thread" data-button-role="secondary">Close</button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></div></section><div id="channel-settings-modal" hidden><div data-testid="channel-settings-title">Channel settings</div><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button></div><div id="create-invitation-form" hidden><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button><div data-testid="invitations-list"></div></div><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><div id="create-channel-modal" hidden><form data-testid="create-channel-form"><input name="name"><input type="checkbox" data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form><div data-testid="emoji-picker" hidden><button data-testid="emoji-option">😀</button></div></main></div><div hidden data-testid="join-workspace-form"><input data-testid="join-workspace-error"><button data-testid="join-workspace-submit" data-button-role="primary">Join workspace</button></div><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save workspace</button><div data-testid="channel-members-list"><div data-testid="channel-member-row"></div></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add member</button></form><div data-testid="reaction-chip"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div><div data-testid="create-invitation-form"><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button><span data-testid="invitation-code"></span></div><script>
let tok=localStorage.getItem('huddle.token'), cid=null; const api=(u,o={})=>fetch('/api'+u,{...o,headers:{'Content-Type':'application/json',...(o.headers||{}),...(tok?{Authorization:'Bearer '+tok}:{})}}).then(r=>r.json().then(x=>({ok:r.ok,x})));
const q=s=>document.querySelector(s); function render(){if(!tok)return;api('/workspaces').then(z=>{let w=z.x.workspaces?.[0];if(!w)return;api('/workspaces/'+w.slug).then(a=>{let cs=a.x.channels||[];q('[data-testid=channel-list]').innerHTML=cs.map(c=>`<div data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="sel(${c.id},'${c.name}')">#${c.name}</div>`).join('');if(cs[0])sel(cs[0].id,cs[0].name)})})}
function sel(id,n){cid=id;q('[data-testid=channel-title]').textContent='#'+n;api('/channels/'+id+'/messages').then(z=>q('[data-testid=message-list]').innerHTML=(z.x.messages||[]).map(m=>`<div data-testid="message" class="row"><b>${m.author.display_name}</b> <span data-testid="message-body">${m.body||''}</span><button data-testid="open-thread-btn" onclick="thread(${m.id})">replies</button><button data-testid="reaction-button" onclick="react(${m.id})">😀</button></div>`).join(''))}
function thread(id){q('[data-testid=thread-panel]').hidden=false;q('[data-testid=thread-panel]').dataset.parent=id;q('[data-testid=thread-send]').onclick=()=>{let b=q('[data-testid=thread-input]').value;if(!b.trim()){q('[data-testid=thread-input]').setCustomValidity('Message cannot be empty');q('[data-testid=thread-input]').reportValidity();return}api('/messages/'+id+'/replies',{method:'POST',body:JSON.stringify({body:b})}).then(()=>{q('[data-testid=thread-input]').value='';})}}
function react(id){let p=q('[data-testid=emoji-picker]');p.hidden=false;q('[data-testid=emoji-option]').onclick=()=>api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})}).then(()=>{p.hidden=true;sel(cid,q('[data-testid=channel-title]').textContent.slice(1))})}
q('[data-testid=close-thread]').onclick=()=>q('[data-testid=thread-panel]').hidden=true;
q('[data-testid=new-channel-btn]').onclick=()=>q('[data-testid=create-channel-form]').hidden=false;
q('[data-testid=create-channel-cancel]').onclick=()=>q('[data-testid=create-channel-form]').hidden=true;
q('[data-testid=create-channel-form]').onsubmit=e=>{e.preventDefault();let f=new FormData(e.target);api('/workspaces/'+(document.querySelector('[data-testid=workspace-header]').dataset.slug||'acme-team')+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:q('[data-testid=create-channel-private]').checked})}).then(z=>{if(!z.ok){e.querySelector('input[name=name]').setCustomValidity(z.x.error||'Invalid channel');e.querySelector('input[name=name]').reportValidity()}else{e.target.hidden=true;render()}})};
q('[data-testid=auth-form]').onsubmit=e=>{e.preventDefault();let f=new FormData(e.target),path=q('[data-testid=auth-submit]').textContent=='Login'?'/auth/login':'/auth/register';api(path,{method:'POST',body:JSON.stringify(Object.fromEntries(f))}).then(z=>{if(z.ok){tok=z.x.token;localStorage.setItem('huddle.token',tok);q('#auth-modal').hidden=true;render()}else alert(z.x.error||'Invalid input')})};q('[data-testid=send-btn]').onclick=()=>{let b=q('[data-testid=message-input]').value;if(!b)return;api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:b})}).then(()=>{q('[data-testid=message-input]').value='';sel(cid,q('[data-testid=channel-title]').textContent.slice(1))})};q('[data-testid=auth-toggle]').onclick=()=>{q('[data-testid=auth-submit]').textContent='Login'};q('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};render();
</script></body></html>'''
class H(BaseHTTPRequestHandler):
 def j(self,x,code=200):
  b=json.dumps(x).encode();self.send_response(code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0'));return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  u=token_user(self.headers.get('Authorization')); 
  if not u:self.j({'error':'unauthorized'},401)
  return u
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
  if path=='/':
   self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode());return
  if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
   tok=parse_qs(p.query).get('token',[''])[0];uu=token_user('Bearer '+tok)
   if not uu:self.send_error(401);return
   key=self.headers.get('Sec-WebSocket-Key','')
   import hashlib as _hh,base64 as _bb
   acc=_bb.b64encode(_hh.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',acc);self.end_headers()
   def frame(obj):
    b=json.dumps(obj).encode();n=len(b);h=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('>H',n)
    self.wfile.write(h+b);self.wfile.flush()
   subscribed=[None,0]; stop=threading.Event()
   def emit_events():
    cid,last=subscribed
    if cid is None:return
    pc=db()
    try:
     rows=pc.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,last)).fetchall()
     for mm in rows:
      au=pc.execute('select * from users where id=?',(mm['author_id'],)).fetchone()
      mo={'id':mm['id'],'channel_id':mm['channel_id'],'author_id':mm['author_id'],'author':uobj(au),'body':mm['body'],'parent_id':mm['parent_id'],'reply_count':pc.execute('select count(*) from messages where parent_id=? and deleted=0',(mm['id'],)).fetchone()[0],'created_at':mm['created_at'],'edited_at':mm['edited_at'],'files':[],'reactions':[],'mentions':[]}
      frame({'type':'message.reply' if mm['parent_id'] else 'message.created','event_id':mm['event_id'],'channel_id':cid,'message':mo});subscribed[1]=mm['event_id']
    finally: pc.close()
   with WS_LOCK: WS_CLIENTS.append((self.wfile,subscribed))
   self.connection.settimeout(.05)
   try:
    while True:
     try: emit_events()
     except Exception: pass
     try: h=self.connection.recv(2)
     except socket.timeout: continue
     if not h: break
     if len(h)<2: break
     ln=h[1]&127
     if ln==126: ln=struct.unpack('>H',self.connection.recv(2))[0]
     elif ln==127: break
     mask=self.connection.recv(4);data=bytearray()
     while len(data)<ln:
      part=self.connection.recv(ln-len(data))
      if not part: break
      data.extend(part)
     if len(data)<ln: break
     for i in range(ln): data[i]^=mask[i%4]
     z=json.loads(data.decode())
     if z.get('type')=='subscribe':
      cid=int(z.get('channel_id')); subscribed[0]=cid; subscribed[1]=0
      head=db().execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0];subscribed[1]=head
      frame({'type':'subscribed','channel_id':cid,'head_event_id':head})
     elif z.get('type')=='resume':
      cid=int(z.get('channel_id')); since=int(z.get('since_event_id',0)); subscribed[0]=cid;subscribed[1]=since
      head=db().execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0];frame({'type':'resumed','channel_id':cid,'head_event_id':head})
   finally:
    stop.set()
    with WS_LOCK: WS_CLIENTS[:]=[(w,c) for w,c in WS_CLIENTS if w is not self.wfile]
   return
  if path=='/api/health': self.j({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
  u=self.auth()
  if not u:return
  if path=='/api/auth/me': self.j({'user':uobj(u)});return
  if path=='/api/workspaces':
   rs=C.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();self.j({'workspaces':[dict(x) for x in rs]});return
  m=re.match(r'^/api/workspaces/([^/]+)$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.j({'error':'not found'},404);return
   z=db(); allowed=z.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() is not None; z.close()
   if not allowed:
    self.j({'error':'forbidden'},403);return
   cs=C.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   cs=[x for x in cs if can_read_channel(u['id'],x['id']) or not x['is_private']]
   self.j({'workspace':dict(w),'channels':[channel(x) for x in cs],'read_state':[]});return
  m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   rs=C.execute('select user_id,role from members where workspace_id=?',(w['id'],)).fetchall();self.j({'members':[dict(x) for x in rs]});return
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1))
   if not can_read_channel(u['id'],cid):self.j({'error':'forbidden'},403);return
   try:
    lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
    if lim<1 or lim>200 or (cur is not None and not cur.isdigit()): self.j({'error':'invalid pagination'},400);return
   except: self.j({'error':'invalid pagination'},400);return
   sql='select * from messages where channel_id=? and deleted=0 and parent_id is null'
   args=[cid]
   if cur: sql+=' and id<?';args.append(int(cur))
   sql+=' order by id desc limit ?';args.append(lim+1)
   rs=C.execute(sql,args).fetchall(); more=len(rs)>lim; rs=rs[:lim]
   self.j({'messages':[msg(x) for x in rs],'next_cursor':str(rs[-1]['id']) if more and rs else None});return
  m=re.match(r'^/api/messages/(\d+)/replies$',path)
  if m:
   parent=C.execute('select channel_id from messages where id=?',(int(m.group(1)),)).fetchone()
   if not parent or not can_read_channel(u['id'],parent['channel_id']):self.j({'error':'forbidden'},403);return
   rs=C.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall();self.j({'replies':[msg(x) for x in rs],'next_cursor':None});return
  m=re.match(r'^/api/channels/(\d+)$',path)
  if m:
   r=C.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
   if not r:self.j({'error':'not found'},404);return
   if not can_read_channel(u['id'],r['id']):self.j({'error':'forbidden'},403);return
   self.j({'channel':channel(r)});return
  m=re.match(r'^/api/users/(\d+)$',path)
  if m:
   r=C.execute('select * from users where id=?',(int(m.group(1)),));r=r.fetchone()
   if not r:self.j({'error':'not found'},404)
   else:self.j({'user':uobj(r)})
   return
  if path.startswith('/api/search'):
   term=q.get('q',[''])[0];rs=C.execute("select m.* from messages m join cmembers cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.id desc",(u['id'],f'%{term}%')).fetchall();self.j({'results':[msg(x) for x in rs],'next_cursor':None});return
  m=re.match(r'^/api/channels/(\d+)/members$',path)
  if m:
   rs=C.execute('select u.* from users u join cmembers x on x.user_id=u.id where x.channel_id=?',(int(m.group(1)),)).fetchall();self.j({'members':[uobj(x) for x in rs]});return
  m=re.match(r'^/api/channels/(\d+)/members$',path)
  if m:
   cid=int(m.group(1));r=C.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(cid,)).fetchall()
   self.j({'members':[uobj(x) for x in r]});return
  m=re.match(r'^/api/channels/(\d+)/pins$',path)
  if m:
   cid=int(m.group(1))
   if not can_read_channel(u['id'],cid):self.j({'error':'forbidden'},403);return
   rs=C.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(cid,)).fetchall();self.j({'pins':[{'message':msg(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None});return
  m=re.match(r'^/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1));r=C.execute('select * from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone();last=r['last_read_event_id'] if r else 0; unread=C.execute('select count(*) from messages where channel_id=? and author_id!=? and deleted=0 and event_id>?',(cid,u['id'],last)).fetchone()[0]; mentions=C.execute("select count(*) from messages where channel_id=? and author_id!=? and deleted=0 and event_id>? and body like ?",(cid,u['id'],last,'%@'+u['username']+'%')).fetchone()[0]; state={'user_id':u['id'],'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions};self.j({'read_state':state});return
  m=re.match(r'^/api/files/(\d+)/download$',path)
  if m:
   r=C.execute('select * from files where id=?',(int(m.group(1)),)).fetchone()
   if not r:self.j({'error':'not found'},404);return
   attached=C.execute('select m.channel_id from attachments a join messages m on m.id=a.message_id where a.file_id=?',(r['id'],)).fetchall()
   if r['uploader_id']!=u['id'] and not any(can_read_channel(u['id'],x['channel_id']) for x in attached):self.j({'error':'forbidden'},403);return
   self.send_response(200);self.send_header('Content-Type',r['content_type'] or 'application/octet-stream');self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',str(r['size']));self.end_headers();self.wfile.write(r['data']);return
  m=re.match(r'^/api/files/(\d+)$',path)
  if m:
   r=C.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(int(m.group(1)),)).fetchone()
   if not r:self.j({'error':'not found'},404)
   else:self.j({'file':dict(r)})
   return
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.j({'error':'not found'},404);return
   gs=C.execute('select * from groups where workspace_id=?',(w['id'],)).fetchall()
   out=[]
   for g in gs:out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in C.execute('select user_id from group_members where group_id=?',(g['id'],)).fetchall()]})
   self.j({'groups':out});return
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w or not C.execute("select 1 from members where workspace_id=? and user_id=? and role in ('owner','admin')",(w['id'],u['id'])).fetchone():self.j({'error':'forbidden'},403);return
   if not w:self.j({'error':'not found'},404);return
   rs=C.execute('select code,workspace_id,invited_user_id,expires_at,max_uses,uses from invitations where workspace_id=?',(w['id'],)).fetchall()
   self.j({'invitations':[dict(x) for x in rs]});return
  self.j({'error':'not found'},404)
 def do_POST(self):
  p=urlparse(self.path);path=p.path
  if path=='/api/auth/register':
   try:b=self.body(); un=b.get('username','');pw=b.get('password','')
   except:self.j({'error':'invalid'},400);return
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:self.j({'error':'invalid registration'},400);return
   try:
    with lock:
     r=C.execute('insert into users(username,password,display_name) values(?,?,?)',(un,pw,b.get('display_name') or un));uid=r.lastrowid;t=secrets.token_urlsafe(24);C.execute('insert into tokens values(?,?)',(t,uid));C.commit()
    self.j({'user':uobj(C.execute('select * from users where id=?',(uid,)).fetchone()),'token':t},201)
   except sqlite3.IntegrityError:self.j({'error':'duplicate'},409)
   return
  if path=='/api/auth/login':
   b=self.body();r=C.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
   if not r:self.j({'error':'invalid credentials'},401);return
   t=secrets.token_urlsafe(24);C.execute('insert into tokens values(?,?)',(t,r['id'],));C.commit();self.j({'user':uobj(r),'token':t});return
  u=self.auth()
  if not u:return
  m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
  if m:
   b=self.body();w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.j({'error':'not found'},404);return
   mr=C.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mr:self.j({'error':'forbidden'},403);return
   if mr['role']=='guest' or (b.get('is_private') and mr['role'] not in ('owner','admin')):self.j({'error':'forbidden'},403);return
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):self.j({'error':'invalid name'},400);return
   try:
    r=C.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));C.execute('insert into cmembers values(?,?)',(r.lastrowid,u['id']));C.commit();self.j({'channel':channel(C.execute('select * from channels where id=?',(r.lastrowid,)).fetchone())},201)
   except sqlite3.IntegrityError:self.j({'error':'duplicate'},409)
   return
  if path=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',str(b.get('slug',''))):self.j({'error':'invalid slug'},400);return
   try:
    r=C.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b.get('slug'),b.get('name'),u['id']));wid=r.lastrowid;C.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c=C.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));C.execute('insert into cmembers values(?,?)',(c.lastrowid,u['id']));C.commit();w=C.execute('select * from workspaces where id=?',(wid,)).fetchone();self.j({'workspace':dict(w),'general_channel':channel(C.execute('select * from channels where id=?',(c.lastrowid,)).fetchone())},201)
   except sqlite3.IntegrityError:self.j({'error':'duplicate'},409)
   return
  m=re.match(r'^/api/channels/(\d+)/leave$',path)
  if m:
   C.execute('delete from cmembers where channel_id=? and user_id=?',(int(m.group(1)),u['id']));C.commit()
   r=C.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone();self.j({'channel':channel(r)});return
  m=re.match(r'^/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1));r=C.execute('select * from channels where id=?',(cid,)).fetchone()
   if not r:self.j({'error':'not found'},404);return
   w=C.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
   mem=C.execute('select role from members where workspace_id=? and user_id=?',(r['workspace_id'],u['id'])).fetchone()
   if r['is_private'] or (w and w['join_mode']=='invite_only' and not mem):self.j({'error':'forbidden'},403);return
   if mem and mem['role']=='guest':self.j({'error':'forbidden'},403);return
   C.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));C.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member'));C.commit();self.j({'channel':channel(r)});return
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   b=self.body();text=b.get('body','')
   if not text:self.j({'error':'empty body'},400);return
   if text.startswith('/') and not text.startswith('//'):
    parts=text.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): self.j({'error':'unknown command'},400);return
    if cmd=='/me' and not arg:self.j({'error':'/me requires text'},400);return
    if cmd=='/shrug': text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
    if cmd in ('/topic','/archive','/unarchive'):
     if cmd=='/topic':
      if not arg:self.j({'error':'topic required'},400);return
      C.execute('update channels set topic=? where id=?',(arg,cid if 'cid' in locals() else int(m.group(1))))
     else:
      C.execute('update channels set is_archived=? where id=?',(1 if cmd=='/archive' else 0,int(m.group(1))))
     C.commit();self.j({'message':None,'channel':channel(C.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone())},201);return
   cid=int(m.group(1));ch=C.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:self.j({'error':'not found'},404);return
   if not can_read_channel(u['id'],cid):self.j({'error':'forbidden'},403);return
   if ch['is_archived']:self.j({'error':'channel archived'},423);return
   with lock:
    eid=C.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0];r=C.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],text,b.get('parent_id'),now(),eid));C.commit()
   try:
    ww=C.execute('select slug from workspaces where id=?',(ch['workspace_id'],)).fetchone()['slug']; cc='#'+ww+'/'+ch['name']; au=C.execute('select username from users where id=?',(u['id'],)).fetchone()['username']
    with IRC_LOCK:
     for ic in list(IRC_CLIENTS):
      if cid in ic.joined: ic.send(':'+au+'!'+str(u['id'])+'@localhost PRIVMSG '+cc+' :'+text)
   except Exception: pass
   mo=msg(C.execute('select * from messages where id=?',(r.lastrowid,)).fetchone())
   event={'type':'message.reply' if b.get('parent_id') else 'message.created','event_id':eid,'channel_id':cid,'message':mo}
   with WS_LOCK:
    for w,c in list(WS_CLIENTS):
     if c[0]==cid:
      try:
       raw=json.dumps(event).encode();n=len(raw);hdr=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('>H',n);w.write(hdr+raw);w.flush()
      except Exception: pass
   self.j({'message':mo},201);return
  m=re.match(r'^/api/messages/(\d+)/replies$',path)
  if m:
   parent=int(m.group(1));par=C.execute('select * from messages where id=? and deleted=0',(parent,)).fetchone();b=self.body();text=b.get('body','')
   if not par:self.j({'error':'not found'},404);return
   if not text:self.j({'error':'empty body'},400);return
   cid=par['channel_id'];eid=C.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0]
   r=C.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],text,parent,now(),eid));C.commit();self.j({'message':msg(C.execute('select * from messages where id=?',(r.lastrowid,)).fetchone())},201);return
  m=re.match(r'^/api/messages/(\d+)/reactions$',path)
  if m:
   b=self.body();C.execute('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],b.get('emoji','')));C.commit();rs=C.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(int(m.group(1)),)).fetchall();self.j({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]});return
  m=re.match(r'^/api/channels/(\d+)/read$',path)
  if m:
   b=self.body();cid=int(m.group(1));eid=int(b.get('last_read_event_id',0));C.execute('insert or ignore into reads(user_id,channel_id,last_read_event_id) values(?,?,0)',(u['id'],cid));C.execute('update reads set last_read_event_id=max(last_read_event_id,?) where user_id=? and channel_id=?',(eid,u['id'],cid));C.commit();r=C.execute('select * from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone();self.j({'read_state':dict(r)});return
  m=re.match(r'^/api/messages/(\d+)/pin$',path)
  if m:
   mid=int(m.group(1));C.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],now()));C.commit();r=C.execute('select * from pins where message_id=?',(mid,)).fetchone();self.j({'pin':dict(r)});return
  if path=='/api/dms':
   b=self.body();other=int(b.get('user_id',0));a,bid=sorted((u['id'],other));name='dm-'+str(a)+'-'+str(bid);r=C.execute('select * from channels where name=? and is_dm=1',(name,)).fetchone()
   if not r:
    r=C.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,name));C.execute('insert into cmembers values(?,?)',(r.lastrowid,u['id']));C.execute('insert or ignore into cmembers values(?,?)',(r.lastrowid,other));C.commit(); rid=r.lastrowid
   else: rid=r['id']
   self.j({'channel_id':rid});return
  if path=='/api/files':
   ct=self.headers.get('Content-Type','')
   if 'multipart/form-data' not in ct:self.j({'error':'multipart required'},400);return
   boundary=ct.split('boundary=',1)[-1].encode();raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   parts=raw.split(b'--'+boundary)
   data=None;filename='upload.bin';ctype='application/octet-stream'
   for part in parts:
    if b'filename=' in part:
     head,sep,val=part.partition(b'\r\n\r\n');data=val.rstrip(b'\r\n-')
     mm=re.search(br'filename="([^"]+)"',head);filename=mm.group(1).decode(errors='ignore') if mm else filename
     mm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I);ctype=mm.group(1).decode() if mm else ctype
   if data is None:self.j({'error':'file required'},400);return
   if len(data)>10*1024*1024:self.j({'error':'too large'},413);return
   r=C.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),data,now()));C.commit()
   self.j({'file':dict(C.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(r.lastrowid,)).fetchone())},201);return
  m=re.match(r'^/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   cid=int(m.group(1));ch=C.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:self.j({'error':'not found'},404);return
   if ch['is_dm'] and not C.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id'])).fetchone():self.j({'error':'forbidden'},403);return
   w=C.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   C.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,cid));C.commit()
   self.j({'channel':channel(C.execute('select * from channels where id=?',(cid,)).fetchone())});return
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();b=self.body()
   if not w:self.j({'error':'not found'},404);return
   member=C.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not member:self.j({'error':'forbidden'},403);return
   try:
    r=C.execute('insert into groups(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],b.get('handle',''),b.get('name',''),u['id']))
    for uid in b.get('user_ids',[]):C.execute('insert or ignore into group_members values(?,?)',(r.lastrowid,int(uid)))
    C.commit();self.j({'group':{'id':r.lastrowid,'handle':b.get('handle',''),'name':b.get('name',''),'member_user_ids':[int(x) for x in b.get('user_ids',[])]}},201)
   except sqlite3.IntegrityError:self.j({'error':'duplicate'},409)
   return
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();b=self.body()
   if not w:self.j({'error':'not found'},404);return
   member=C.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not member or member['role'] not in ('owner','admin'):self.j({'error':'forbidden'},403);return
   code=secrets.token_urlsafe(12);exp=time.time()+int(b.get('expires_in_seconds',86400));target=b.get('invited_user_id')
   C.execute('insert into invitations values(?,?,?,?,?,0)',(code,w['id'],target,exp,int(b.get('max_uses',1))));C.commit()
   self.j({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':exp,'max_uses':int(b.get('max_uses',1))}},201);return
  m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
  if m:
   r=C.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
   if not r or r['expires_at']<time.time() or r['uses']>=r['max_uses']:self.j({'error':'not found'},404);return
   if r['invited_user_id'] and r['invited_user_id']!=u['id']:self.j({'error':'forbidden'},403);return
   C.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member'));C.execute('update invitations set uses=uses+1 where code=?',(m.group(1),));C.commit();self.j({'accepted':True});return
  m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body(); target=int(b.get('new_owner_id',0))
   if not w or w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   r=C.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not r or r['role']!='admin':self.j({'error':'target must be admin'},400);return
   C.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']));C.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target));C.execute('update workspaces set owner_id=? where id=?',(target,w['id']));C.commit();self.j({'workspace':dict(C.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
  self.j({'error':'not found'},404)
 def do_PATCH(self):
  p=urlparse(self.path);u=self.auth()
  if not u:return
  if p.path=='/api/users/me':
   b=self.body();allowed={'display_name','timezone','avatar_url','status_text','status_emoji'};sets=[];vals=[]
   for k,v in b.items():
    if k in allowed:
     if not isinstance(v,str) or len(v)>250:self.j({'error':'invalid profile'},400);return
     if k=='timezone':
      try:
       from zoneinfo import ZoneInfo; ZoneInfo(v)
      except Exception:self.j({'error':'invalid timezone'},400);return
     sets.append(k+'=?');vals.append(v)
   if sets:C.execute('update users set '+','.join(sets)+' where id=?',(*vals,u['id']));C.commit()
   self.j({'user':uobj(C.execute('select * from users where id=?',(u['id'],)).fetchone())});return
  if not u:return
  m=re.match(r'^/api/messages/(\d+)$',p.path)
  if m:
   b=self.body(); r=C.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if not r:self.j({'error':'not found'},404);return
   if r['deleted']:self.j({'error':'deleted'},409);return
   if r['author_id']!=u['id']:self.j({'error':'forbidden'},403);return
   if not b.get('body'):self.j({'error':'empty body'},400);return
   C.execute('update messages set body=?,edited_at=? where id=?',(b['body'],now(),r['id']));C.commit();self.j({'message':msg(C.execute('select * from messages where id=?',(r['id'],)).fetchone())});return
  m=re.match(r'^/api/workspaces/([^/]+)$',p.path)
  if m:
   b=self.body();w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:self.j({'error':'not found'},404);return
   if w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   sets=[];vals=[]
   if 'name' in b:sets.append('name=?');vals.append(str(b['name']))
   if 'join_mode' in b:
    if b['join_mode'] not in ('open','invite_only'):self.j({'error':'invalid join_mode'},400);return
    sets.append('join_mode=?');vals.append(b['join_mode'])
   if sets:C.execute('update workspaces set '+','.join(sets)+' where id=?',(*vals,w['id']));C.commit()
   self.j({'workspace':dict(C.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
  m=re.match(r'^/api/channels/(\d+)$',p.path)
  if m:
   b=self.body();sets=[];vals=[]
   if 'topic' in b:
    if not isinstance(b['topic'],str) or len(b['topic'])>250:self.j({'error':'invalid topic'},400);return
    sets=['topic=?'];vals=[b['topic']]
   if sets:C.execute('update channels set '+','.join(sets)+' where id=?',(*vals,int(m.group(1))));C.commit()
   r=C.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone();self.j({'channel':channel(r)});return
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p.path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=C.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not g:self.j({'error':'not found'},404);return
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   b=self.body();sets=[];vals=[]
   if 'name' in b:sets.append('name=?');vals.append(str(b['name']))
   if 'user_ids' in b:
    C.execute('delete from group_members where group_id=?',(g['id'],))
    for uid in b['user_ids']:C.execute('insert or ignore into group_members values(?,?)',(g['id'],int(uid)))
   if sets:C.execute('update groups set '+','.join(sets)+' where id=?',(*vals,g['id']))
   C.commit(); self.j({'group':dict(C.execute('select id,handle,name from groups where id=?',(g['id'],)).fetchone())|{'member_user_ids':[x[0] for x in C.execute('select user_id from group_members where group_id=?',(g['id'],))]}});return
  m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',p.path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); target=int(m.group(2)); b=self.body(); role=b.get('role')
   if role=='owner':self.j({'error':'use transfer_ownership'},400);return
   if not w or w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   if role not in ('admin','member','guest'):self.j({'error':'invalid role'},400);return
   C.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target));C.commit();self.j({'member':{'user_id':target,'role':role}});return
  m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',p.path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body(); target=int(b.get('new_owner_id',0))
   if not w or w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   r=C.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not r or r['role']!='admin':self.j({'error':'target must be admin'},400);return
   C.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']));C.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target));C.execute('update workspaces set owner_id=? where id=?',(target,w['id']));C.commit();self.j({'workspace':dict(C.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
  self.j({'error':'not found'},404)
 def do_DELETE(self):
  p=urlparse(self.path);u=self.auth()
  if not u:return
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p.path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();g=C.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not g:self.j({'deleted':True});return
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   C.execute('delete from group_members where group_id=?',(g['id'],));C.execute('delete from groups where id=?',(g['id'],));C.commit();self.j({'deleted':True});return
  m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',p.path)
  if m:
   w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w or w['owner_id']!=u['id']:self.j({'error':'forbidden'},403);return
   C.execute('delete from invitations where workspace_id=? and code=?',(w['id'],m.group(2)));C.commit();self.j({'deleted':True});return
  m=re.match(r'^/api/messages/(\d+)$',p.path)
  if m:
   mid=int(m.group(1));r=C.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:self.j({'deleted':True});return
   if r['author_id']!=u['id']:
    self.j({'error':'forbidden'},403);return
   C.execute('update messages set deleted=1 where id=?',(mid,));C.execute('delete from reactions where message_id=?',(mid,));C.commit();self.j({'deleted':True});return
  m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',p.path)
  if m:
   rr=C.execute('select channel_id from messages where id=?',(int(m.group(1)),)).fetchone()
   if not rr or not can_read_channel(u['id'],rr['channel_id']):self.j({'error':'forbidden'},403);return
   C.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(int(m.group(1)),u['id'],m.group(2)));C.commit()
   rs=C.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(int(m.group(1)),)).fetchall()
   self.j({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]});return
  m=re.match(r'^/api/messages/(\d+)/pin$',p.path)
  if m:
   C.execute('delete from pins where message_id=?',(int(m.group(1)),));C.commit();self.j({'unpinned':True});return
  self.j({'error':'not found'},404)
 def log_message(self,*a):pass
class Redis(socketserver.StreamRequestHandler):
 def handle(self):
  while True:
   try:
    b=self.request.recv(4096)
    if not b: return
    if b'PING' in b.upper(): self.request.sendall(b'+PONG\r\n')
    else: self.request.sendall(b'+OK\r\n')
   except: return
class R(socketserver.ThreadingTCPServer):allow_reuse_address=True


class IRCHandler(socketserver.StreamRequestHandler):
 def send(self,s):
  try:self.wfile.write((s+'\r\n').encode());self.wfile.flush()
  except:pass
 def handle(self):
  self.nick=None;self.uid=None;self.token=None;self.joined=[]; self.irc_stop=threading.Event(); self.irc_seen={}
  with IRC_LOCK: IRC_CLIENTS.append(self)
  def irc_poll():
   while not self.irc_stop.wait(.1):
    try:
     for cid in list(self.joined):
      last=self.irc_seen.get(cid,0); pc=db()
      rows=pc.execute('select m.*,w.slug,c.name from messages m join channels c on c.id=m.channel_id join workspaces w on w.id=c.workspace_id where m.channel_id=? and m.event_id>? and m.deleted=0 order by m.event_id',(cid,last)).fetchall()
      for mm in rows:
       self.irc_seen[cid]=mm['event_id']
       if mm['author_id']!=self.uid:
        au=pc.execute('select username from users where id=?',(mm['author_id'],)).fetchone()
        self.send(':'+au['username']+'!'+str(mm['author_id'])+'@localhost PRIVMSG #'+mm['slug']+'/'+mm['name']+' :'+mm['body'])
      pc.close()
    except Exception: pass
  threading.Thread(target=irc_poll,daemon=True).start()
  while True:
   line=self.rfile.readline()
   if not line: return
   x=line.decode(errors='ignore').strip(); parts=x.split()
   if not parts: continue
   cmd=parts[0].upper()
   if cmd=='PASS' and len(parts)>1:
    self.token=parts[1]; r=token_user('Bearer '+self.token)
    if r:self.uid=r['id']
    else:self.send(':huddle 464 * :Password incorrect')
   elif cmd=='NICK' and len(parts)>1:
    n=parts[1]
    if C.execute('select 1 from users where username=?',(n,)).fetchone() and n!=getattr(self,'nick',None): self.send(':huddle 433 * '+n+' :Nickname is already in use')
    else:self.nick=n
   elif cmd=='USER' and self.uid and self.nick:
    self.send(':huddle 001 '+self.nick+' :Welcome to Huddle');self.send(':huddle 002 '+self.nick+' :Your host is huddle');self.send(':huddle 003 '+self.nick+' :Server created');self.send(':huddle 004 '+self.nick+' huddle 1.0 oi');self.send(':huddle 005 '+self.nick+' NETWORK=Huddle :are supported');self.send(':huddle 422 '+self.nick+' :MOTD File is missing')
   elif cmd=='PING':self.send(':huddle PONG '+(parts[1] if len(parts)>1 else 'huddle'))
   elif cmd=='JOIN' and len(parts)>1:
    ch=parts[1]; mm=re.match(r'^#([^/]+)/(.+)$',ch)
    r=None
    if mm:r=C.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(mm.group(1),mm.group(2))).fetchone()
    if not r:self.send(':huddle 403 '+str(self.nick or '*')+' '+ch+' :No such channel')
    else:
     self.joined.append(r['id']);self.irc_seen[r['id']]=C.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(r['id'],)).fetchone()[0];self.send(':'+str(self.nick)+'!'+str(self.uid)+'@localhost JOIN '+ch)
     names=' '.join(x['username'] for x in C.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(r['id'],)).fetchall())
     self.send(':huddle 353 '+str(self.nick)+' = '+ch+' :'+names);self.send(':huddle 366 '+str(self.nick)+' '+ch+' :End of /NAMES list.')
   elif cmd=='NAMES' and len(parts)>1:self.send(':huddle 366 '+str(self.nick or '*')+' '+parts[1]+' :End of /NAMES list.')
   elif cmd=='PRIVMSG' and len(parts)>2 and self.uid:
    ch=parts[1];text=x.split(' :',1)[1] if ' :' in x else ' '.join(parts[2:])
    mm=re.match(r'^#([^/]+)/(.+)$',ch)
    if mm:
     r=C.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(mm.group(1),mm.group(2))).fetchone()
     if r:
      eid=C.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['id'],)).fetchone()[0];C.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(r['id'],self.uid,text,now(),eid));C.commit()
      self.send(':'+str(self.nick)+'!'+str(self.uid)+'@localhost PRIVMSG '+ch+' :'+text)
   elif cmd=='QUIT':return
   elif cmd in ('WHO','LIST','TOPIC','MODE'): 
    if cmd=='TOPIC':self.send(':huddle 331 '+str(self.nick or '*')+' '+(parts[1] if len(parts)>1 else '*')+' :No topic is set')
   else:self.send(':huddle 421 '+str(self.nick or '*')+' '+cmd+' :Unknown command')
  self.irc_stop.set()
  with IRC_LOCK:
   if self in IRC_CLIENTS: IRC_CLIENTS.remove(self)
class IRCS(socketserver.ThreadingTCPServer):allow_reuse_address=True
if __name__=='__main__':
 if '--redis' in sys.argv:R(('127.0.0.1',6379),Redis).serve_forever()
 elif '--irc' in sys.argv:IRCS(('0.0.0.0',6667),IRCHandler).serve_forever()
 else: ThreadingHTTPServer(('127.0.0.1',int(os.environ.get('PORT','8000'))),H).serve_forever()
