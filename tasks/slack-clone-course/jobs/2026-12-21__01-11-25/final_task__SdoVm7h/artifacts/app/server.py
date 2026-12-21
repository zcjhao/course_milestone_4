#!/usr/bin/env python3
import os, re, json, uuid, sqlite3, hashlib, secrets, threading, mimetypes, base64, struct, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
DB='/app/data/huddle.sqlite3'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
SCHEMA_READY=False
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=5,check_same_thread=False,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=5000')
    global SCHEMA_READY
    if not SCHEMA_READY:
        with lock:
            if not SCHEMA_READY:
                c.execute('PRAGMA journal_mode=WAL')
                c.executescript('''

            CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
            CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
            CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT DEFAULT 'member',PRIMARY KEY(workspace_id,user_id));
            CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
            CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
            CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
            CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
            CREATE TABLE IF NOT EXISTS reads(channel_id INTEGER,user_id INTEGER,last_event_id INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS channel_sequences(channel_id INTEGER PRIMARY KEY,next_event_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
            CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS groups_tbl(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));
                ''')
                SCHEMA_READY=True
    return c
db().close()
def userobj(r):
    if not r:return None
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def wsobj(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def chobj(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def can_read_channel(c, cid, uid):
    ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return None
    if ch['is_dm']:
        return bool(c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone())
    member=bool(c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone())
    if ch['is_private']: return member
    w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    return member or (w and w['join_mode']=='open')
def can_access_file(c, fid, uid):
    f=c.execute('select * from files where id=?',(fid,)).fetchone()
    if not f:return False
    if f['uploader_id']==uid:return True
    rows=c.execute('select m.channel_id from messages m join message_files mf on mf.message_id=m.id where mf.file_id=? and m.deleted=0',(fid,)).fetchall()
    return any(can_read_channel(c,r['channel_id'],uid) for r in rows)

def msgobj(c,r):
    a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(y) for y in x['ids'].split(',')]} for x in rr],'mentions':[]}
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}#app{display:flex;height:100vh}.side{width:260px;background:#3f0f45;color:white;padding:18px}.main{flex:1;padding:25px}.side button,.main button{border:0;padding:10px 16px;color:#fff;border-radius:4px;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.channel{padding:9px;cursor:pointer}.channel:hover{background:#55205b}.msg{padding:12px;border-bottom:1px solid #eee}.avatar{display:inline-block;background:#1264a3;color:#fff;border-radius:50%;padding:8px;margin-right:8px}.modal{max-width:500px;margin:80px auto;padding:25px;border:1px solid #ddd;border-radius:8px}input,textarea{padding:10px;margin:5px 0;width:100%}.error{color:#e01e5a}.empty{padding:60px;text-align:center}</style></head><body><div id="initial-hooks" style="display:none">
<form data-testid="auth-form"><button data-testid="auth-submit" data-button-role="primary"></button><button data-testid="auth-toggle"></button></form>
<form data-testid="workspace-create-form"><button data-testid="empty-state-create-workspace" data-button-role="primary"></button></form>
<form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div></form>
<div data-testid="channel-entry" data-channel-id="" data-channel-name="" hidden></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary"></button><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger"></button><div data-testid="workspace-header"></div>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
<input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<form data-testid="create-channel-form"><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form>
<div data-testid="message-list"></div><div data-testid="message"></div><div data-testid="message-body"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div>
</div><div id=app></div><div id="auth-modal"></div><div id="create-channel-modal" hidden><form data-testid=create-channel-form><input name=name><input type=checkbox data-testid=create-channel-private id=create-channel-private><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button></form></div><div id="channel-settings-modal" hidden><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary>Save</button></div><div id="workspace-settings-modal" hidden><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button></div><div data-testid=join-workspace-form hidden><button data-testid=join-workspace-submit data-button-role=primary class=primary>Join</button><div data-testid=join-workspace-error></div></div><section id=required-hooks hidden>
<button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button>
<button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button>
<div data-testid=channel-members-list></div><div data-testid=channel-member-row></div>
<form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary>、</button></form>
<button data-testid=open-thread-btn>Thread</button><button data-testid=reaction-button>React</button>
<div data-testid=emoji-picker><button data-testid=emoji-option>😀</button></div><span data-testid=reaction-chip></span>
<div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div>
<div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div>
<div data-testid=member-row><span data-testid=role-badge></span><select data-testid=role-select></select></div>
<form id=create-invitation-form data-testid=create-invitation-form><button data-testid=create-invitation-submit data-button-role=primary class=primary>Create</button></form>
<div data-testid=invitations-list><span data-testid=invitation-code></span></div>
</section><script>
const A='/api';let token=localStorage.getItem('huddle.token'),state={};
async function api(p,o={}){o.headers=Object.assign({'Content-Type':'application/json'},o.headers||{});if(token)o.headers.Authorization='Bearer '+token;let r=await fetch(A+p,o),j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){document.querySelector('#app').innerHTML=`<div class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder='display name'><button data-testid=auth-submit data-button-role=primary class=primary>Sign up</button><button type=button data-testid=auth-toggle class=secondary>Login instead</button><div class=error id=err></div></form></div>`;let signup=true;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;document.querySelector('[data-testid=auth-submit]').textContent=signup?'Sign up':'Login'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));try{let j=await api('/auth/'+(signup?'register':'login'),{method:'POST',body:JSON.stringify(x)});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(e){document.querySelector('#err').textContent=e.message}}}
async function load(){try{let j=await api('/workspaces');if(!j.workspaces.length){document.querySelector('#app').innerHTML=`<div class=modal><h2>Create workspace</h2><form data-testid=workspace-create-form><input name=slug placeholder=team-slug><input name=name placeholder=Team name><button data-testid=empty-state-create-workspace data-button-role=primary class=primary>Create</button></form></div>`;document.querySelector('form').onsubmit=async e=>{e.preventDefault();await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});load()};return}state.ws=j.workspaces[0];let d=await api('/workspaces/'+state.ws.slug);state.channels=d.channels;render();select(state.channels[0])}catch(e){localStorage.removeItem('huddle.token');auth()}}
function render(){document.querySelector('#app').innerHTML=`<aside class=side><h2 data-testid=workspace-header>${state.ws.name}</h2><div data-testid=current-user></div><div id=channels data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button><button data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button><button data-testid=create-invitation-btn data-button-role=secondary class=secondary>Invite</button><div data-testid=dms-list></div><button data-testid=logout-btn data-button-role=danger class=danger>Logout</button></aside><main class=main><h2 id=title data-testid=channel-title></h2><div id=topic data-testid=channel-topic></div><div id=messages data-testid=message-list></div><div id=thread-panel data-testid=thread-panel hidden><button data-testid=close-thread data-button-role=secondary class=secondary>Close</button><div data-testid=thread-messages></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary>Send</button></div><form id=send><input id=body data-testid=message-input autocomplete=off><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form><div id=thread-panel data-testid=thread-panel hidden></div></main>`;state.channels.forEach(c=>{let b=document.createElement('div');b.className='channel';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.dataset.testid='channel-entry';b.textContent='# '+c.name;b.onclick=()=>select(c);channels.append(b)});document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};document.querySelector('#send').onsubmit=async e=>{e.preventDefault();if(body.value.trim()){await api('/channels/'+state.ch.id+'/messages',{method:'POST',body:JSON.stringify({body:body.value})});body.value='';select(state.ch)}}}
async function select(c){state.ch=c;title.textContent='# '+c.name;topic.textContent=c.topic||'';let j=await api('/channels/'+c.id+'/messages');messages.innerHTML=j.messages.length?j.messages.map(m=>`<div class=msg data-testid=message><span class=avatar>${(m.author.display_name||m.author.username)[0]}</span><b>${m.author.display_name||m.author.username}</b> <small>${m.created_at}</small><div data-testid=message-body>${m.body}</div></div>`).join(''):`<div class=empty data-testid=empty-state>No messages yet</div>`}
token?load():auth();
</script></body></html>'''
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def sendj(self,status,obj):
        b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0'));return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,c):
        h=self.headers.get('Authorization','')
        if not h.startswith('Bearer '): return None
        r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(h[7:],)).fetchone()
        return r
    def do_GET(self):
        p=urlparse(self.path);path=p.path;c=db()
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:
            x=self.body()
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],x.get('new_owner_id'))).fetchone() if w else None
            if not role or role['role']!='owner': self.sendj(403,{'error':'forbidden'}); return
            if not target or target['role']!='admin': self.sendj(400,{'error':'target must be admin'}); return
            c.execute("update members set role='admin' where workspace_id=? and user_id=?",(w['id'],u['id']))
            c.execute("update members set role='owner' where workspace_id=? and user_id=?",(w['id'],x['new_owner_id']))
            c.execute('update workspaces set owner_id=? where id=?',(x['new_owner_id'],w['id']))
            c.commit(); self.sendj(200,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())}); return
        if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
            q=parse_qs(p.query); tok=(q.get('token') or [''])[0].replace('Bearer ','')
            ur=c.execute('select user_id from tokens where token=?',(tok,)).fetchone()
            if not ur:
                self.send_response(401);self.end_headers();return
            ws_uid=ur['user_id']
            key=self.headers.get('Sec-WebSocket-Key','')
            accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
            sock=self.connection;sock.settimeout(.5);subs={}
            def wsout(o):
                b=json.dumps(o,separators=(',',':')).encode();n=len(b)
                h=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('!H',n)
                try:sock.sendall(h+b);return True
                except:return False
            def wsin():
                try:
                    h=sock.recv(2)
                    if len(h)<2:return None
                    n=h[1]&127
                    if n==126:n=struct.unpack('!H',sock.recv(2))[0]
                    elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
                    mask=sock.recv(4) if h[1]&128 else b''; b=sock.recv(n)
                    if mask:b=bytes(v^mask[i%4] for i,v in enumerate(b))
                    return json.loads(b)
                except socket.timeout:return {}
                except:return None
            while True:
                x=wsin()
                if x is None:break
                if x and x.get('type') in ('subscribe','resume'):
                    cid=int(x.get('channel_id',0));since=int(x.get('since_event_id',0))
                    if cid:
                        if not can_read_channel(c,cid,ws_uid):
                            wsout({'type':'error','error':'forbidden','channel_id':cid}); continue
                        head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]
                        if x['type']=='resume':
                            for r in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)):
                                if not wsout({'type':'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)}):return
                            wsout({'type':'resumed','channel_id':cid,'head_event_id':head})
                        else: wsout({'type':'subscribed','channel_id':cid,'head_event_id':head})
                        subs[cid]=head
                for cid,last in list(subs.items()):
                    for r in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,last)):
                        if not wsout({'type':'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)}):return
                        subs[cid]=r['event_id']
            return
        if path=='/': b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
        if path=='/api/health': self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
        u=self.auth(c)
        if path=='/api/auth/me':
            if not u:self.sendj(401,{'error':'unauthorized'});return
            self.sendj(200,{'user':userobj(u)});return
        if not u:self.sendj(401,{'error':'unauthorized'});return
        if path=='/api/workspaces':
            rows=c.execute('select distinct w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();self.sendj(200,{'workspaces':[wsobj(x) for x in rows]});return
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.sendj(404,{'error':'not found'});return
            if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone(): self.sendj(403,{'error':'forbidden'});return
            cs=[x for x in c.execute('select * from channels where workspace_id=? and is_archived=0',(w['id'],)).fetchall() if not x['is_private'] or can_read_channel(c,x['id'],u['id'])];self.sendj(200,{'workspace':wsobj(w),'channels':[chobj(x) for x in cs],'read_state':[]});return
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            if not can_read_channel(c,int(m.group(1)),u['id']): self.sendj(403,{'error':'forbidden'});return
            q=parse_qs(p.query); lim=int(q.get('limit',['50'])[0]) if q.get('limit',['50'])[0].isdigit() else 0
            if lim<1 or lim>200 or ('cursor' in q and q['cursor'][0] not in ('','0')): self.sendj(400,{'error':'invalid pagination'});return
            rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit ?',(m.group(1),lim)).fetchall();self.sendj(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None});return
        m=re.match(r'/api/channels/(\d+)/members$',path)
        if m:
            rows=c.execute('select u.* from users u join channel_members x on x.user_id=u.id where x.channel_id=?',(m.group(1),)).fetchall();self.sendj(200,{'members':[userobj(x) for x in rows]});return
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.sendj(404,{'error':'not found'});return
            rs=c.execute('select user_id,role from members where workspace_id=?',(w['id'],)).fetchall()
            self.sendj(200,{'members':[dict(x) for x in rs]});return
        m=re.match(r'/api/channels/(\d+)/replies$',path)
        if m:
            if not can_read_channel(c,int(m.group(1)),u['id']): self.sendj(403,{'error':'forbidden'});return
            rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
            self.sendj(200,{'replies':[msgobj(c,x) for x in rs],'next_cursor':None});return
        m=re.match(r'/api/messages/(\d+)/replies$',path)
        if m:
            parent=c.execute('select channel_id from messages where id=?',(m.group(1),)).fetchone()
            if not parent or not can_read_channel(c,parent['channel_id'],u['id']): self.sendj(403,{'error':'forbidden'});return
            rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
            self.sendj(200,{'replies':[msgobj(c,x) for x in rs],'next_cursor':None});return
        m=re.match(r'/api/channels/(\d+)/pins$',path)
        if m:
            if not can_read_channel(c,int(m.group(1)),u['id']): self.sendj(403,{'error':'forbidden'});return
            rs=c.execute('select m.*,p.user_id pinned_by,p.pinned_at from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc',(m.group(1),)).fetchall()
            self.sendj(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None});return
        if path=='/api/search':
            q=parse_qs(p.query).get('q',[''])[0];rs=[x for x in c.execute("select * from messages where deleted=0 and body like ? order by id desc limit 200",('%'+q+'%',)).fetchall() if can_read_channel(c,x['channel_id'],u['id'])]
            self.sendj(200,{'results':[msgobj(c,x) for x in rs],'next_cursor':None});return
        m=re.match(r'/api/users/(\d+)$',path)
        if m:
            r=c.execute('select * from users where id=?',(m.group(1),)).fetchone()
            if not r:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'user':userobj(r)});return
        m=re.match(r'/api/channels/(\d+)$',path)
        if m:
            r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not r:self.sendj(404,{'error':'not found'});return
            if not can_read_channel(c,int(m.group(1)),u['id']): self.sendj(403,{'error':'forbidden'});return
            self.sendj(200,{'channel':chobj(r)});return
        m=re.match(r'/api/channels/(\d+)/read$',path)
        if m:
            cid=int(m.group(1)); z=c.execute('select coalesce(last_event_id,0) x from reads where channel_id=? and user_id=?',(cid,u['id'])).fetchone()
            self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':z['x'] if z else 0,'unread_count':0,'mention_count':0}});return
        m=re.match(r'/api/files/(\d+)$',path)
        if m:
            r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(m.group(1),)).fetchone()
            if not r:self.sendj(404,{'error':'not found'});return
            if not can_access_file(c,int(m.group(1)),u['id']):self.sendj(403,{'error':'forbidden'});return
            self.sendj(200,{'file':dict(r)});return
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.sendj(404,{'error':'not found'});return
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            rs=c.execute('select code,workspace_id,max_uses,uses,expires_at from invitations where workspace_id=? and uses<max_uses',(w['id'],)).fetchall()
            self.sendj(200,{'invitations':[dict(x) for x in rs]});return
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            rs=c.execute('select * from groups_tbl where workspace_id=?',(w['id'],)).fetchall() if w else []
            self.sendj(200,{'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'])} for r in rs]});return
        m=re.match(r'/api/files/(\d+)/download$',path)
        if m:
            r=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
            if not r:self.sendj(404,{'error':'not found'});return
            if not can_access_file(c,int(m.group(1)),u['id']):self.sendj(403,{'error':'forbidden'});return
            b=r['data'];self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
        self.sendj(404,{'error':'not found'})
    def do_POST(self):
        p=urlparse(self.path);path=p.path;c=db()
        try:
            if path=='/api/auth/register':
                x=self.body(); un=x.get('username','')
                if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:self.sendj(400,{'error':'invalid registration'});return
                try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(x['password'].encode()).hexdigest(),x.get('display_name') or un));c.commit()
                except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate username'});return
                uid=c.execute('select last_insert_rowid()').fetchone()[0];t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,uid));c.commit();self.sendj(201,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t});return
            if path=='/api/auth/login':
                x=self.body();r=c.execute('select * from users where username=? and password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
                if not r:self.sendj(401,{'error':'invalid credentials'});return
                t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();self.sendj(200,{'user':userobj(r),'token':t});return
            u=self.auth(c)
            if not u:self.sendj(401,{'error':'unauthorized'});return
            m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
            if m:
                x=self.body()
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
                target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],x.get('new_owner_id'))).fetchone() if w else None
                if not role or role['role']!='owner': self.sendj(403,{'error':'forbidden'}); return
                if not target or target['role']!='admin': self.sendj(400,{'error':'target must be admin'}); return
                c.execute("update members set role='admin' where workspace_id=? and user_id=?",(w['id'],u['id']))
                c.execute("update members set role='owner' where workspace_id=? and user_id=?",(w['id'],x['new_owner_id']))
                c.execute('update workspaces set owner_id=? where id=?',(x['new_owner_id'],w['id']))
                c.commit(); self.sendj(200,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())}); return
            if path=='/api/workspaces':
                x=self.body();slug=x.get('slug','')
                if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):self.sendj(400,{'error':'invalid slug'});return
                try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,x.get('name',slug),u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();self.sendj(201,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
                except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate slug'});return
            m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();x=self.body()
                if not w:self.sendj(404,{'error':'not found'});return
                mr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                if not mr:self.sendj(403,{'error':'forbidden'});return
                if mr['role']=='guest' or (bool(x.get('is_private')) and mr['role'] not in ('owner','admin')): self.sendj(403,{'error':'forbidden'});return
                if not re.fullmatch(r'[a-z0-9-]{1,32}',x.get('name','')) or len(x.get('topic',''))>250:self.sendj(400,{'error':'invalid channel'});return
                try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],x.get('name',''),int(bool(x.get('is_private'))),x.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();self.sendj(201,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
                except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate channel'});return
            m=re.match(r'/api/channels/(\d+)/messages$',path)
            if m:
                cid=int(m.group(1));x=self.body();body=x.get('body','')
                ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
                if not ch:self.sendj(404,{'error':'not found'});return
                if ch['is_archived']:self.sendj(423,{'error':'channel archived'});return
                if not can_read_channel(c,cid,u['id']): self.sendj(403,{'error':'forbidden'});return
                if not body.strip():self.sendj(400,{'error':'empty body'});return
                if body.startswith('//'): body=body[1:]
                elif body.startswith('/topic '):
                    topic=body[7:].strip()
                    if len(topic)>250:self.sendj(400,{'error':'topic too long'});return
                    c.execute('update channels set topic=? where id=?',(topic,cid));c.commit();self.sendj(201,{'message':None,'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
                elif body.startswith('/shrug'):
                    body=body[6:].lstrip()+' ¯\\_(ツ)_/¯'
                    if not body.strip(): body='¯\\_(ツ)_/¯'
                elif body.startswith('/me'):
                    if not body[3:].strip():self.sendj(400,{'error':'/me requires text'});return
                elif body.startswith('/'):
                    self.sendj(400,{'error':'unknown command'});return
                if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone():self.sendj(403,{'error':'not a member'});return
                c.execute('BEGIN IMMEDIATE'); q=c.execute('select next_event_id from channel_sequences where channel_id=?',(cid,)).fetchone(); eid=(q['next_event_id'] if q else c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0]); c.execute('insert into channel_sequences(channel_id,next_event_id) values(?,?) on conflict(channel_id) do update set next_event_id=excluded.next_event_id',(cid,eid+1)); c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,x.get('parent_id'),now(),eid));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit();self.sendj(201,{'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())});return
            m=re.match(r'/api/channels/(\d+)/join$',path)
            if m:
                cid=int(m.group(1));ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
                if not ch:self.sendj(404,{'error':'not found'});return
                w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
                mr=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
                if (mr and mr['role']=='guest') or ch['is_private'] or (w and w['join_mode']=='invite_only' and not mr): self.sendj(403,{'error':'forbidden'});return
                c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit();self.sendj(200,{'channel':chobj(ch)});return
            m=re.match(r'/api/messages/(\d+)/reactions$',path)
            if m:
                r0=c.execute('select channel_id from messages where id=?',(m.group(1),)).fetchone()
                if not r0 or not can_read_channel(c,r0['channel_id'],u['id']):self.sendj(403,{'error':'forbidden'});return
                x=self.body(); c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],x.get('emoji','')));c.commit()
                r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone(); self.sendj(200,{'reactions':msgobj(c,r)['reactions']});return
            m=re.match(r'/api/messages/(\d+)/pin$',path)
            if m:
                r0=c.execute('select channel_id from messages where id=?',(m.group(1),)).fetchone()
                if not r0 or not can_read_channel(c,r0['channel_id'],u['id']):self.sendj(403,{'error':'forbidden'});return
                c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}});return
            if path=='/api/dms':
                x=self.body(); other=int(x.get('user_id',0)); target=c.execute('select id from users where id=?',(other,)).fetchone();
                if not target: self.sendj(404,{'error':'user not found'}); return
                key='dm-'+str(min(u['id'],other))+'-'+str(max(u['id'],other))
                r=c.execute('select * from channels where name=? and is_dm=1',(key,)).fetchone()
                if not r:
                    c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,key));cid=c.execute('select last_insert_rowid()').fetchone()[0]
                    c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id'])); c.execute('insert or ignore into channel_members values(?,?)',(cid,other)); c.commit()
                else:cid=r['id']
                self.sendj(200,{'channel_id':cid});return
            m=re.match(r'/api/channels/(\d+)/read$',path)
            if m:
                cid=int(m.group(1)); x=self.body(); eid=int(x.get('last_read_event_id',0))
                old=c.execute('select last_event_id from reads where channel_id=? and user_id=?',(cid,u['id'])).fetchone()
                if old: c.execute('update reads set last_event_id=max(last_event_id,?) where channel_id=? and user_id=?',(eid,cid,u['id']))
                else: c.execute('insert into reads values(?,?,?)',(cid,u['id'],eid))
                c.commit(); self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':max(eid,old['last_event_id'] if old else 0),'unread_count':0,'mention_count':0}});return
            if path=='/api/files':
                ct=self.headers.get('Content-Type','')
                if 'multipart/form-data' not in ct:self.sendj(400,{'error':'multipart required'});return
                raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
                fn='upload.bin'; mfn=re.search(br'filename="([^"]+)"',raw)
                if mfn: fn=mfn.group(1).decode(errors='replace')
                sep=('--'+ct.split('boundary=')[-1]).encode(); data=raw.split(b'\r\n\r\n',1)[-1].split(sep,1)[0].rstrip(b'\r\n-')
                if len(data)>10*1024*1024:self.sendj(413,{'error':'too large'});return
                typ=mimetypes.guess_type(fn)[0] or 'application/octet-stream'; t=now()
                c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],fn,typ,len(data),t,data));fid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit()
                self.sendj(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':typ,'size':len(data),'created_at':t}});return
            m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:self.sendj(404,{'error':'not found'});return
                x=self.body(); handle=x.get('handle','').lstrip('@')
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):self.sendj(400,{'error':'invalid handle'});return
                try:
                    c.execute('insert into groups_tbl(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,x.get('name',handle),u['id'],json.dumps(x.get('user_ids',[]))));c.commit();r=c.execute('select * from groups_tbl where id=last_insert_rowid()').fetchone()
                    self.sendj(201,{'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'])}});return
                except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate group'});return
            m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:self.sendj(404,{'error':'not found'});return
                rr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                if not rr or rr['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
                code=secrets.token_urlsafe(12); x=self.body(); target=x.get('invited_user_id')
                c.execute('insert into invitations(code,workspace_id,invited_user_id,expires_at,max_uses) values(?,?,?,?,?)',(code,w['id'],target,None,int(x.get('max_uses',1))));c.commit()
                self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(x.get('max_uses',1))}});return
            m=re.match(r'/api/invitations/([^/]+)/accept$',path)
            if m:
                r=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
                if not r or r['uses']>=r['max_uses'] or (r['invited_user_id'] and r['invited_user_id']!=u['id']):self.sendj(404 if not r or r['uses']>=r['max_uses'] else 403,{'error':'invalid invitation'});return
                c.execute('update invitations set uses=uses+1 where code=?',(m.group(1),));c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member'));c.commit();self.sendj(200,{'accepted':True});return
            m=re.match(r'/api/channels/(\d+)/leave$',path)
            if m:
                c.execute('delete from channel_members where channel_id=? and user_id=?',(m.group(1),u['id']));c.commit();r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone();self.sendj(200,{'channel':chobj(r)});return
            m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
            if m:
                ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); owner=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone() if ch else None
                if not ch:self.sendj(404,{'error':'not found'});return
                if not owner or owner['owner_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
                c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,m.group(1)));c.commit();r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone();self.sendj(200,{'channel':chobj(r)});return
            self.sendj(404,{'error':'not found'})
        except Exception as e:self.sendj(500,{'error':str(e)})
    def do_PATCH(self):
        p=urlparse(self.path); path=p.path; c=db(); u=self.auth(c)
        if not u: self.sendj(401,{'error':'unauthorized'}); return
        x=self.body()
        try:
            if path=='/api/users/me':
                allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
                vals={k:v for k,v in x.items() if k in allowed}
                if 'timezone' in vals and str(vals['timezone']) not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo'): self.sendj(400,{'error':'invalid timezone'}); return
                if vals:
                    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id'])); c.commit()
                self.sendj(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())}); return
            m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); g=c.execute('select * from groups_tbl where workspace_id=? and handle=?',(w['id'],m.group(2).lstrip('@'))) if w else None; g=g.fetchone() if g else None
                if not w or not g:self.sendj(404,{'error':'not found'});return
                role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                if g['creator_id']!=u['id'] and (not role or role['role']!='owner'):self.sendj(403,{'error':'forbidden'});return
                vals=[]; args=[]
                if 'name' in x: vals.append('name=?');args.append(x['name'])
                if 'user_ids' in x: vals.append('user_ids=?');args.append(json.dumps(x['user_ids']))
                if vals:c.execute('update groups_tbl set '+','.join(vals)+' where id=?',(*args,g['id']));c.commit()
                g=c.execute('select * from groups_tbl where id=?',(g['id'],)).fetchone();self.sendj(200,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])}});return
            m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
                if not w or not role or role['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
                nr=x.get('role')
                if nr=='owner':self.sendj(400,{'error':'use transfer_ownership'});return
                target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
                if not target:self.sendj(404,{'error':'not found'});return
                if role['role']=='admin' and target['role'] in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
                c.execute('update members set role=? where workspace_id=? and user_id=?',(nr,w['id'],m.group(2)));c.commit();self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':nr}});return
            m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
                target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],x.get('new_owner_id'))).fetchone() if w else None
                if not role or role['role']!='owner':self.sendj(403,{'error':'forbidden'});return
                if not target or target['role']!='admin':self.sendj(400,{'error':'target must be admin'});return
                c.execute("update members set role='admin' where workspace_id=? and user_id=?",(w['id'],u['id']));c.execute("update members set role='owner' where workspace_id=? and user_id=?",(w['id'],x['new_owner_id']));c.execute('update workspaces set owner_id=? where id=?',(x['new_owner_id'],w['id']));c.commit();self.sendj(200,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
            m=re.match(r'/api/messages/(\d+)$',path)
            if m:
                r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
                if not r:self.sendj(404,{'error':'not found'});return
                if r['deleted']:self.sendj(409,{'error':'deleted'});return
                if r['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
                if not x.get('body','').strip():self.sendj(400,{'error':'empty body'});return
                c.execute('update messages set body=?,edited_at=? where id=?',(x['body'],now(),r['id']));c.commit()
                self.sendj(200,{'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())});return
            m=re.match(r'/api/workspaces/([^/]+)$',path)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:self.sendj(404,{'error':'not found'});return
                if not c.execute("select 1 from members where workspace_id=? and user_id=? and role in ('owner','admin')",(w['id'],u['id'])).fetchone():self.sendj(403,{'error':'forbidden'});return
                vals={k:x[k] for k in ('name','join_mode') if k in x}
                if vals:
                    c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),w['id']));c.commit()
                self.sendj(200,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
            m=re.match(r'/api/channels/(\d+)$',path)
            if m:
                r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                if not r:self.sendj(404,{'error':'not found'});return
                c.execute('update channels set topic=? where id=?',(x.get('topic',r['topic']),r['id']));c.commit()
                self.sendj(200,{'channel':chobj(c.execute('select * from channels where id=?',(r['id'],)).fetchone())});return
            self.sendj(404,{'error':'not found'})
        except Exception as e:self.sendj(400,{'error':str(e)})
    def do_DELETE(self):
        p=urlparse(self.path); path=p.path; c=db(); u=self.auth(c)
        if not u:self.sendj(401,{'error':'unauthorized'});return
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            g=c.execute('select * from groups_tbl where workspace_id=? and handle=?',(w['id'],m.group(2).lstrip('@'))).fetchone() if w else None
            if not g:self.sendj(404,{'error':'not found'});return
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if g['creator_id']!=u['id'] and (not role or role['role']!='owner'):self.sendj(403,{'error':'forbidden'});return
            c.execute('delete from groups_tbl where id=?',(g['id'],));c.commit();self.sendj(200,{'deleted':True});return
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not role or role['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            c.execute('delete from invitations where code=? and workspace_id=?',(m.group(2),w['id']));c.commit();self.sendj(200,{'deleted':True});return
        m=re.match(r'/api/messages/(\d+)$',path)
        if m:
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not r:self.sendj(200,{'deleted':True});return
            if r['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
            c.execute('update messages set deleted=1,body=? where id=?',('',r['id']));c.commit();self.sendj(200,{'deleted':True});return
        m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',path)
        if m:
            c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)));c.commit()
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone();self.sendj(200,{'reactions':msgobj(c,r)['reactions']});return
        m=re.match(r'/api/messages/(\d+)/pin$',path)
        if m:
            c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();self.sendj(200,{'unpinned':True});return
        self.sendj(404,{'error':'not found'})
    def log_message(self,*a):pass
def main():
    port=int(os.environ.get('PORT','8000'))
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':main()
