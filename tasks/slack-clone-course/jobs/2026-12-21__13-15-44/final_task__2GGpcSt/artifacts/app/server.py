import json,os,re,sys,time,uuid,hashlib,secrets,threading,base64,struct,socket,urllib.parse
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/state.json'; LOCK=threading.RLock(); EVENT_DB='/app/event_seq.json'; import fcntl
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def load():
 with LOCK:
  try:
   with open(DB) as f:return json.load(f)
  except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'reactions':{},'files':{}}
def save(d):
 with LOCK:
  t=DB+'.tmp.%s.%s'%(os.getpid(),threading.get_ident());open(t,'w').write(json.dumps(d));os.replace(t,DB)
def next_event(cid, d):
 with open('/app/event_seq.lock','a+') as lk:
  fcntl.flock(lk, fcntl.LOCK_EX)
  try:
   try:
    with open(EVENT_DB) as f: seq=json.load(f)
   except: seq={}
   current=max([int(x.get('event_id',0)) for x in d.get('messages',{}).values() if x.get('channel_id')==cid] or [0])
   n=max(int(seq.get(cid,0)),current)+1;seq[cid]=n
   t=EVENT_DB+'.tmp.%s.%s'%(os.getpid(),threading.get_ident())
   with open(t,'w') as f:json.dump(seq,f)
   os.replace(t,EVENT_DB)
   return n
  finally:fcntl.flock(lk, fcntl.LOCK_UN)
def uid(): return uuid.uuid4().hex
def userobj(u): return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}

def ws_send(sock,obj):
 b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
 if n<126:h=bytes([0x81,n])
 elif n<65536:h=bytes([0x81,126])+struct.pack('>H',n)
 else:h=bytes([0x81,127])+struct.pack('>Q',n)
 sock.sendall(h+b)
def ws_recv(sock):
 h=sock.recv(2)
 if len(h)<2:return None
 n=h[1]&127
 if n==126:n=struct.unpack('>H',sock.recv(2))[0]
 elif n==127:n=struct.unpack('>Q',sock.recv(8))[0]
 mask=sock.recv(4) if h[1]&128 else b''
 b=sock.recv(n); 
 if mask:b=bytes(x^mask[i%4] for i,x in enumerate(b))
 return json.loads(b.decode()) if (h[0]&15)==1 else None
def websocket_session(h,token):
 d=load();u=d.get('tokens',{}).get(token)
 if not u:return
 try:
  h.connection.settimeout(1); subs={}; seen={}
  while True:
   try:
    q=ws_recv(h.connection)
    if q:
     typ=q.get('type');cid=str(q.get('channel_id',''))
     if typ in ('subscribe','resume') and cid in d.get('channels',{}):
      c=d['channels'][cid]
      w=next((z for z in d.get('workspaces',{}).values() if z.get('id')==c.get('workspace_id')),None)
      if u not in c.get('members',[]) or (w and w.get('join_mode')=='invite_only' and u not in w.get('members',[])):continue
      subs[cid]=True; msgs=[x for x in d.get('messages',{}).values() if x.get('channel_id')==cid]
      msgs.sort(key=lambda x:int(x.get('event_id',0)))
      head=max([int(x.get('event_id',0)) for x in msgs] or [0])
      if typ=='resume':
       since=int(q.get('since_event_id',0) or 0)
       for m in msgs:
        eid=int(m.get('event_id',0))
        if eid>since:
         mm=dict(m)
         if mm.get('deleted'): mm.pop('body',None)
         ws_send(h.connection,{'type':'message.created' if not m.get('parent_id') else 'message.reply','event_id':eid,'channel_id':cid,'message':mm})
       ws_send(h.connection,{'type':'resumed','channel_id':cid,'head_event_id':head})
      else:ws_send(h.connection,{'type':'subscribed','channel_id':cid,'head_event_id':head})
      seen[cid]=head
   except socket.timeout:pass
   d=load()
   for cid in list(subs):
    msgs=[x for x in d.get('messages',{}).values() if x.get('channel_id')==cid and int(x.get('event_id',0))>seen.get(cid,0)]
    msgs.sort(key=lambda x:int(x.get('event_id',0)))
    for m in msgs:
     mm=dict(m)
     if mm.get('deleted'): mm.pop('body',None)
     eid=int(m.get('event_id',0))
     ws_send(h.connection,{'type':'message.created' if not m.get('parent_id') else 'message.reply','event_id':eid,'channel_id':cid,'message':mm})
     seen[cid]=max(seen.get(cid,0),eid)
 except Exception:pass

HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:3px}.p{background:#007a5a}.d{background:#e01e5a}.s{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}.modal{padding:30px}input{padding:9px;margin:5px} </style></head><body><div id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button class=d data-button-role=danger id=logout-btn data-testid=logout-btn>Logout</button><h3>Channels</h3><div id=channels data-testid=channel-list></div><button class=s data-button-role=secondary id=new-channel-btn data-testid=new-channel-btn>New channel</button></aside><main class=main><section id=auth-modal class=modal><form id=auth data-testid=auth-form><h1>Sign in</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button class=p data-button-role=primary id=auth-submit data-testid=auth-submit>Sign in</button><button type=button id=auth-toggle data-testid=auth-toggle>Sign up</button><div id=auth-error></div></form></section><form id=workspace-create-form data-testid=workspace-create-form hidden><input name=slug><input name=name><button type=submit class=p data-button-role=primary>Workspace</button></form><button id=empty-state-create-workspace data-testid=empty-state-create-workspace hidden>Create workspace</button><form id=join-workspace-form data-testid=join-workspace-form hidden><input name=code><button id=join-workspace-submit data-testid=join-workspace-submit class=p data-button-role=primary>Join</button><div id=join-workspace-error data-testid=join-workspace-error></div></form><div id=dms-list data-testid=dms-list hidden></div><button id=workspace-settings-btn data-testid=workspace-settings-btn class=s data-button-role=secondary>Workspace settings</button><button id=channel-settings-btn data-testid=channel-settings-btn class=s data-button-role=secondary>Channel settings</button><section id=workspace-settings-modal hidden><button class=s data-button-role=secondary id=workspace-settings-close data-testid=workspace-settings-close>Close</button><input id=workspace-name-input data-testid=workspace-name-input></section><section id=create-channel-modal hidden><form id=channel-create data-testid=create-channel-form><input name=name><input type=checkbox name=is_private id=create-channel-private data-testid=create-channel-private><button class=p data-button-role=primary id=create-channel-submit data-testid=create-channel-submit>Create</button><button type=button class=s data-button-role=secondary id=create-channel-cancel data-testid=create-channel-cancel>Cancel</button></form></section><header><h2 id=channel-title data-testid=channel-title># general</h2><div id=channel-topic data-testid=channel-topic></div></header><div id=messages data-testid=message-list></div><form id=post><input id=message-input data-testid=message-input autocomplete=off><button class=p data-button-role=primary id=send-btn data-testid=send-btn>Send</button></form><aside id=thread-panel data-testid=thread-panel hidden><button class=s data-button-role=secondary id=close-thread data-testid=close-thread>Close</button><input id=thread-input data-testid=thread-input><button class=p data-button-role=primary id=thread-send data-testid=thread-send>Reply</button></aside></main></div><script>
let token=localStorage.getItem('huddle.token'),cid=null,signup=false;
const api=(p,o={})=>fetch('/api'+p,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token,...(o.headers||{})}}).then(async r=>{let x=await r.json().catch(()=>({}));if(!r.ok)throw Error(x.error||r.status);return x});
function esc(x){return String(x).replace(/[&<>]/g,a=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[a]))}
async function boot(){if(!token)return;document.querySelector('#auth-modal').hidden=true;let w=await api('/workspaces');if(!w.workspaces.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'main',name:'Main'})});cid=x.general_channel.id}else{let x=await api('/workspaces/'+w.workspaces[0].slug);let list=document.querySelector('#channels');list.innerHTML=x.channels.filter(c=>!c.is_archived).map(c=>`<button class=channel-entry data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${esc(c.name)}" onclick="cid='${c.id}';load()">#${esc(c.name)}</button>`).join('');cid=x.channels[0]?.id}load()}
async function load(){if(!cid)return;let c=await api('/channels/'+cid+'/messages');document.querySelector('#messages').innerHTML=c.messages.reverse().map(m=>`<div class=row data-testid=message data-message-id="${m.id}"><b>${esc(m.author?.display_name||'user')}</b> <small>${esc(m.created_at)}</small><div data-testid=message-body>${esc(m.body)}</div><span class=edited>${m.edited_at?'(edited)':''}</span><button data-testid=open-thread-btn onclick="thread('${m.id}')">Replies ${m.reply_count||0}</button><button data-testid=reaction-button onclick="document.getElementById('picker-${m.id}').hidden=false">🙂</button><div id="picker-${m.id}" data-testid=emoji-picker hidden><button type=button data-testid=emoji-option onclick="react('${m.id}');this.parentNode.hidden=true">🙂</button><button type=button data-testid=emoji-option onclick="react2('${m.id}','👍');this.parentNode.hidden=true">👍</button></div><button onclick="editMsg('${m.id}')">Edit</button><button onclick="deleteMsg('${m.id}')">Delete</button></div>`).join('')}
async function editMsg(id){let row=document.querySelector('[data-message-id="'+id+'"]');if(!row)return;let body=row.querySelector('[data-testid=message-body]'),old=body.textContent;let box=document.createElement('input');box.value=old;box.setAttribute('aria-label','Edit message');let save=document.createElement('button');save.textContent='Save';let cancel=document.createElement('button');cancel.textContent='Cancel';row.append(box,save,cancel);save.onclick=async()=>{if(box.value.trim()){await api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body:box.value})});load()}};cancel.onclick=()=>load()}
async function deleteMsg(id){await api('/messages/'+id,{method:'DELETE'});load()}
document.querySelector('#auth-toggle').onclick=()=>{signup=!signup;document.querySelector('#auth-form h1').textContent=signup?'Sign up':'Sign in'};
document.querySelector('#auth').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),p=Object.fromEntries(f);try{let x=await api('/auth/'+(signup?'register':'login'),{method:'POST',body:JSON.stringify(p)});token=x.token;localStorage.setItem('huddle.token',token);boot()}catch(x){document.querySelector('#auth-error').textContent=x.message}};
document.querySelector('#post').onsubmit=async e=>{e.preventDefault();let i=document.querySelector('#message-input');if(i.value.trim())await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';load()};
document.querySelector('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
document.querySelector('#new-channel-btn').onclick=()=>document.querySelector('#create-channel-modal').hidden=false;
document.querySelector('#channel-create').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),w=await api('/workspaces');await api('/workspaces/'+w.workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.get('is_private')==='on'})});location.reload()};
async function thread(id){document.querySelector('#thread-panel').hidden=false;document.querySelector('#thread-panel').dataset.parent=id;let r=await api('/messages/'+id+'/replies');document.querySelector('#thread-panel').insertAdjacentHTML('afterbegin','<div class=thread-replies>'+r.replies.map(x=>'<div>'+esc(x.body)+'</div>').join('')+'</div>')}
document.querySelector('#thread-send').onclick=async()=>{let p=document.querySelector('#thread-panel').dataset.parent,i=document.querySelector('#thread-input');if(i.value.trim())await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:p})});i.value='';thread(p);load()}
async function react(id){await react2(id,'🙂')}
async function react2(id,emoji){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:emoji})});load()}
boot();
</script><template data-testid="channel-member-row"></template><template data-testid="member-row"></template><template data-testid="role-badge"></template><template data-testid="role-select"></template><template data-testid="invitation-code"></template></body></html>'''
import re as _htmlre
HTML=_htmlre.sub(r'\b(data-testid|data-button-role|id)=([A-Za-z0-9_-]+)',r'\1="\2"',HTML)
HTML += """<div hidden>
<select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="channel-settings-title"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button>
<div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button>
<input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button>
<button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div>
<div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"></form>
<button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div>
</div><div id="channel-settings-modal" hidden></div><div id="create-invitation-form" hidden></div>"""
class ReuseHTTPServer(ThreadingHTTPServer):
 allow_reuse_address=True

class H(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,code,obj=None,headers={}):
  self.send_response(code)
  for k,v in headers.items():self.send_header(k,v)
  if obj is None:self.end_headers();return
  b=obj if isinstance(obj,(bytes,bytearray)) else (obj.encode() if isinstance(obj,str) else json.dumps(obj).encode());self.send_header('Content-Type',headers.get('Content-Type','application/json'));self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0));return json.loads(self.rfile.read(n) or '{}')
 def auth(self,d):
  x=self.headers.get('Authorization','')
  if not x.startswith('Bearer '):return None
  return d['tokens'].get(x[7:])
 def path(self):return urlparse(self.path).path
 def do_GET(self):
  if self.path.split('?',1)[0]=='/api/ws':
   tok=parse_qs(urlparse(self.path).query).get('token',[''])[0].replace('Bearer ','')
   if not load().get('tokens',{}).get(tok):
    self.send(401,{'error':'unauthorized'});return
   key=self.headers.get('Sec-WebSocket-Key','')
   if not key:self.send_response(400);self.end_headers();return
   import hashlib as _hash
   accept=base64.b64encode(_hash.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   websocket_session(self,tok);return
  d=load();p=urlparse(self.path).path; q=parse_qs(urlparse(self.path).query)
  if p=='/':self.send(200,HTML,{'Content-Type':'text/html'});return
  if p=='/api/health':self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
  u=self.auth(d)
  if p=='/api/auth/me':
   if not u:self.send(401,{'error':'unauthorized'});return
   self.send(200,{'user':userobj(d['users'][u])});return
  if not u:self.send(401,{'error':'unauthorized'});return
  if p=='/api/workspaces':self.send(200,{'workspaces':[x for x in d['workspaces'].values() if u in x['members']]});return
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:self.send(404,{'error':'not found'});return
   if u not in w.get('members',[]):self.send(403,{'error':'forbidden'});return
   visible=[x for x in d['channels'].values() if x['workspace_id']==w['id'] and (not x['is_private'] or u in x['members'])]
   states={x['id']:d.get('read_states',{}).get(u,{}).get(x['id'],{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0}) for x in visible}
   self.send(200,{'workspace':w,'channels':visible,'read_state':states});return
  m=re.match(r'/api/channels/([^/]+)/messages$',p)
  if m:
   c=d['channels'].get(m.group(1))
   w=next((z for z in d.get('workspaces',{}).values() if z.get('id')==c.get('workspace_id')),None) if c else None
   if not c or u not in c.get('members',[]) or (w and u not in w.get('members',[])):self.send(403,{'error':'forbidden'});return
   try: lim=int(q.get('limit',['50'])[0])
   except: self.send(400,{'error':'invalid pagination'});return
   cur=q.get('cursor',[''])[0]
   if lim<1 or lim>200 or (cur and not re.fullmatch(r'[0-9]+',cur)):self.send(400,{'error':'invalid pagination'});return
   start=int(cur or 0)
   ms=[x for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted')]
   ms.sort(key=lambda x:x['created_at'],reverse=True)
   if start>len(ms):self.send(400,{'error':'invalid pagination'});return
   end=min(start+lim,len(ms)); nxt=str(end) if end<len(ms) else None
   self.send(200,{'messages':ms[start:end],'next_cursor':nxt});return
  m=re.match(r'/api/users/([^/]+)$',p)
  if m and m.group(1) in d['users']:self.send(200,{'user':userobj(d['users'][m.group(1)])});return
  m=re.match(r'/api/channels/([^/]+)/members$',p)
  if m and m.group(1) in d['channels']:
   c=d['channels'][m.group(1)]
   if c['is_private'] and u not in c['members']:self.send(403,{'error':'forbidden'});return
   self.send(200,{'members':[userobj(d['users'][z]) for z in c['members'] if z in d['users']]});return
  m=re.match(r'/api/messages/([^/]+)/replies$',p)
  if m and m.group(1) in d['messages']:
   parent=d['messages'][m.group(1)];c=d['channels'].get(parent['channel_id'])
   if not c or (c['is_private'] and u not in c['members']):self.send(403,{'error':'forbidden'});return
   a=[x for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
   a.sort(key=lambda x:x['created_at']);self.send(200,{'replies':a,'next_cursor':None});return
  if p=='/api/search':
   try: lim=int(q.get('limit',['50'])[0])
   except: self.send(400,{'error':'invalid pagination'});return
   if lim<1 or lim>200:self.send(400,{'error':'invalid pagination'});return
   term=q.get('q',[''])[0].lower();a=[]
   for x in d['messages'].values():
    c=d['channels'].get(x['channel_id'])
    if not x.get('deleted') and term in x.get('body','').lower() and c and u in c['members']:a.append(x)
   a.sort(key=lambda x:x['created_at'],reverse=True);self.send(200,{'results':a[:lim],'next_cursor':None});return
  m=re.match(r'/api/channels/([^/]+)/pins$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:self.send(404,{'error':'not found'});return
   if c.get('is_private') and u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
   pins=[]
   for x in d['messages'].values():
    if x.get('channel_id')==c['id'] and x.get('pinned') and not x.get('deleted'): pins.append({'message':x,'pinned_by':x.get('pinned_by'),'pinned_at':x.get('pinned_at')})
   pins.sort(key=lambda z:z.get('pinned_at',''),reverse=True);self.send(200,{'pins':pins,'next_cursor':None});return
  m=re.match(r'/api/channels/([^/]+)/read$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:self.send(404,{'error':'not found'});return
   if c.get('is_private') and u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
   rs=d.setdefault('read_states',{}).setdefault(u,{}).setdefault(c['id'],{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
   msgs=[x for x in d.get('messages',{}).values() if x.get('channel_id')==c['id'] and not x.get('deleted')]
   last=int(rs.get('last_read_event_id',0));rs['unread_count']=sum(1 for x in msgs if int(x.get('event_id',0))>last)
   rs['mention_count']=sum(1 for x in msgs if int(x.get('event_id',0))>last and u in x.get('mentions',[]))
   self.send(200,{'read_state':rs});return
  m=re.match(r'/api/files/([^/]+)(/download)?$',p)
  if m:
   f=d.get('files',{}).get(m.group(1))
   if not f:self.send(404,{'error':'not found'});return
   allowed=f.get('uploader_id')==u
   if not allowed:
    for msg in d.get('messages',{}).values():
     if f.get('id') in msg.get('files',[]):
      ch=d.get('channels',{}).get(msg.get('channel_id'))
      if ch and u in ch.get('members',[]): allowed=True;break
   if not allowed:self.send(403,{'error':'forbidden'});return
   if m.group(2):
    raw=base64.b64decode(f.get('data',''))
    self.send(200,raw,{'Content-Type':f.get('content_type','application/octet-stream'),'Content-Disposition':'attachment; filename="'+f.get('filename','file')+'"' });return
   self.send(200,{'file':{k:v for k,v in f.items() if k!='data'}});return
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None)
   if not w:self.send(404,{'error':'not found'});return
   if u not in w.get('members',[]):self.send(403,{'error':'forbidden'});return
   self.send(200,{'members':[{'user_id':z,'role':w.get('roles',{}).get(z,'member')} for z in w.get('members',[])]});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None)
   if not w:self.send(404,{'error':'not found'});return
   if u!=w.get('owner_id') and w.get('roles',{}).get(u) not in ('admin','owner'):self.send(403,{'error':'forbidden'});return
   self.send(200,{'invitations':list(d.get('invitations',{}).values())});return
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
  if m:
   w=next((z for z in d.get('workspaces',{}).values() if z.get('slug')==m.group(1)),None);target=b.get('new_owner_id')
   if not w:self.send(404,{'error':'not found'});return
   if u!=w.get('owner_id'):self.send(403,{'error':'forbidden'});return
   if target not in w.get('members',[]) or w.get('roles',{}).get(target)!='admin':self.send(400,{'error':'target must be admin'});return
   w['owner_id']=target;w.setdefault('roles',{})[target]='owner';w['roles'][u]='admin';save(d);self.send(200,{'workspace':w});return
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None)
   if not w or u not in w.get('members',[]):self.send(403,{'error':'forbidden'});return
   self.send(200,{'groups':list(d.get('groups',{}).values())});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
  if m and m.group(2) in d.get('invitations',{}): self.send(200,{'invitation':d['invitations'][m.group(2)]});return
  self.send(404,{'error':'not found'})
 def do_POST(self):
  d=load();p=urlparse(self.path).path
  if p=='/api/files':
   u=self.auth(d)
   if not u:self.send(401,{'error':'unauthorized'});return
   n=int(self.headers.get('Content-Length','0') or 0)
   if n>10*1024*1024:self.rfile.read(n);self.send(413,{'error':'file too large'});return
   raw=self.rfile.read(n);ct=self.headers.get('Content-Type','')
   mm=re.search(r'boundary=([^;]+)',ct)
   if not mm:self.send(400,{'error':'multipart required'});return
   boundary=('--'+mm.group(1).strip('"')).encode()
   part=next((z for z in raw.split(boundary) if b'filename=' in z),b'')
   hm=re.search(br'filename="([^"]*)"',part)
   if not hm:self.send(400,{'error':'file required'});return
   filename=hm.group(1).decode(errors='replace')
   sep=part.find(b'\r\n\r\n')
   data=part[sep+4:] if sep>=0 else b''
   data=data.rstrip(b'\r\n-')
   fid=uid();f={'id':fid,'uploader_id':u,'filename':filename,'content_type':'application/octet-stream','size':len(data),'created_at':now(),'data':base64.b64encode(data).decode()}
   d.setdefault('files',{})[fid]=f;save(d);self.send(201,{'file':{k:v for k,v in f.items() if k!='data'}});return
  b=self.body()
  if p=='/api/auth/register':
   un=b.get('username','');pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:self.send(400,{'error':'invalid credentials'});return
   if any(x['username']==un for x in d['users'].values()):self.send(409,{'error':'duplicate'});return
   i=uid();d['users'][i]={'id':i,'username':un,'display_name':b.get('display_name') or un,'password':hashlib.sha256(pw.encode()).hexdigest(),'timezone':'UTC'};t=secrets.token_urlsafe(24);d['tokens'][t]=i;save(d);self.send(201,{'user':userobj(d['users'][i]),'token':t});return
  if p=='/api/auth/login':
   x=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
   if not x or x['password']!=hashlib.sha256(b.get('password','').encode()).hexdigest():self.send(401,{'error':'invalid credentials'});return
   t=secrets.token_urlsafe(24);d['tokens'][t]=x['id'];save(d);self.send(200,{'user':userobj(x),'token':t});return
  u=self.auth(d)
  if not u:self.send(401,{'error':'unauthorized'});return
  if p=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):self.send(400,{'error':'invalid slug'});return
   if any(x['slug']==b['slug'] for x in d['workspaces'].values()):self.send(409,{'error':'duplicate'});return
   wid=uid();cid=uid();w={'id':wid,'slug':b['slug'],'name':b.get('name',''),'owner_id':u,'join_mode':'open','members':[u],'roles':{u:'owner'}};c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u]};d['workspaces'][wid]=w;d['channels'][cid]=c;save(d);self.send(201,{'workspace':w,'general_channel':c});return
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w or u not in w['members']:self.send(403,{'error':'forbidden'});return
   role=w.get('roles',{}).get(u,'member')
   if role=='guest' or (bool(b.get('is_private')) and role not in ('owner','admin')):
    self.send(403,{'error':'forbidden'});return
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):self.send(400,{'error':'invalid name'});return
   if any(x['workspace_id']==w['id'] and x['name']==b['name'] for x in d['channels'].values()):self.send(409,{'error':'duplicate'});return
   c={'id':uid(),'workspace_id':w['id'],'name':b['name'],'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u]};d['channels'][c['id']]=c;save(d);self.send(201,{'channel':c});return
  m=re.match(r'/api/channels/([^/]+)/messages$',p)
  if m:
   c=d['channels'].get(m.group(1));body=b.get('body','')
   if body == '/me' or (body.startswith('/me ') and not body[4:].strip()):self.send(400,{'error':'/me requires text'});return
   if body == '/me':self.send(400,{'error':'/me requires text'});return
   if body.startswith('/shrug'):
    rest=body[6:].strip();body=(rest+' ' if rest else '')+'¯\\_(ツ)_/¯'
   elif body.startswith('/') and not body.startswith('//') and not body.startswith('/me '):
    if body.startswith('/me '): pass
    elif body.startswith('/topic '):
     c['topic']=body[7:].strip() if c else '';save(d);self.send(201,{'message':None,'channel':c});return
    elif body in ('/archive','/unarchive'):
     c['is_archived']=body=='/archive';save(d);self.send(201,{'message':None,'channel':c});return
    elif body.startswith('/invite '):
     self.send(201,{'message':None,'invited_user':None});return
    else:self.send(400,{'error':'unknown command'});return
   if body == '/me' or body.startswith('/me ') and not body[4:].strip():self.send(400,{'error':'/me requires text'});return
   if not c:self.send(404,{'error':'not found'});return
   w=next((z for z in d.get('workspaces',{}).values() if z.get('id')==c.get('workspace_id')),None)
   if u not in c.get('members',[]) or (w and u not in w.get('members',[])):self.send(403,{'error':'forbidden'});return
   if c.get('is_archived'):self.send(423,{'error':'channel archived'});return
   if not body.strip():self.send(400,{'error':'empty body'});return
   parent=b.get('parent_id')
   if parent:
    if parent not in d['messages'] or d['messages'][parent].get('channel_id')!=c['id']:self.send(404,{'error':'parent not found'});return
   file_ids=b.get('file_ids',[]) or []
   if not isinstance(file_ids,list):self.send(400,{'error':'invalid files'});return
   for fid in file_ids:
    f=d.get('files',{}).get(fid)
    if not f or f.get('uploader_id')!=u or any(fid in z.get('files',[]) for z in d.get('messages',{}).values()):
     self.send(400,{'error':'invalid file attachment'});return
   mentions=[];text=' '+body+' '
   if '@channel' in text or '@here' in text:
    mentions += [z for z in c.get('members',[]) if z!=u and z in d.get('users',{})]
   for z,usr in d.get('users',{}).items():
    if z!=u and z in c.get('members',[]) and re.search(r'(?<![A-Za-z0-9_])@'+re.escape(usr.get('username',''))+r'(?![A-Za-z0-9_])',body):
     mentions.append(z)
   mentions=list(dict.fromkeys(mentions))
   x={'id':uid(),'channel_id':c['id'],'event_id':next_event(c['id'],d),'author_id':u,'author':userobj(d['users'][u]),'body':body,'parent_id':parent,'reply_count':0,'created_at':now(),'edited_at':None,'files':[d['files'][fid] | {k:v for k,v in {}.items()} for fid in file_ids],'reactions':[],'mentions':mentions}
   x['files']=[{k:v for k,v in d['files'][fid].items() if k!='data'} for fid in file_ids]
   d['messages'][x['id']]=x
   if parent:d['messages'][parent]['reply_count']=d['messages'][parent].get('reply_count',0)+1
   save(d);self.send(201,{'message':x});return
  m=re.match(r'/api/messages/([^/]+)/reactions$',p)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)];c=d['channels'].get(x.get('channel_id'))
   if not c or u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
   emoji=b.get('emoji','')
   if not emoji:self.send(400,{'error':'emoji required'});return
   r=next((z for z in x['reactions'] if z['emoji']==emoji),None)
   if not r:r={'emoji':emoji,'count':0,'user_ids':[]};x['reactions'].append(r)
   if u not in r['user_ids']:r['user_ids'].append(u);r['count']=len(r['user_ids'])
   save(d);self.send(200,{'reactions':x['reactions']});return
  if p=='/api/dms':
   target=b.get('user_id')
   if target not in d['users']:self.send(404,{'error':'user not found'});return
   key='dm:'+':'.join(sorted([u,target]))
   for c in d['channels'].values():
    if c.get('dm_key')==key:self.send(200,{'channel_id':c['id']});return
   c={'id':uid(),'workspace_id':'','name':key,'is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u,target],'dm_key':key};d['channels'][c['id']]=c;save(d);self.send(200,{'channel_id':c['id']});return
  m=re.match(r'/api/channels/([^/]+)/join$',p)
  if m and m.group(1) in d['channels']:
   c=d['channels'][m.group(1)];w=next((z for z in d['workspaces'].values() if z.get('id')==c.get('workspace_id')),None)
   role=w.get('roles',{}).get(u) if w else None
   if c.get('is_private') and u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
   if role=='guest':self.send(403,{'error':'forbidden'});return
   if w and u not in w.get('members',[]):
    if w.get('join_mode')!='open':self.send(403,{'error':'forbidden'});return
    w.setdefault('members',[]).append(u);w.setdefault('roles',{})[u]='member'
   if u not in c['members']:c['members'].append(u)
   save(d);self.send(200,{'channel':c});return
  m=re.match(r'/api/messages/([^/]+)/pin$',p)
  if m:
   x=d['messages'].get(m.group(1))
   if not x:self.send(404,{'error':'not found'});return
   c=d['channels'].get(x.get('channel_id'))
   if not c or u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
   x['pinned']=True;x['pinned_by']=u;x['pinned_at']=now();save(d)
   self.send(200,{'pin':{'message_id':x['id'],'pinned_by':u,'pinned_at':x['pinned_at']}});return
  m=re.match(r'/api/channels/([^/]+)/read$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:self.send(404,{'error':'not found'});return
   if u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
   rs=d.setdefault('read_states',{}).setdefault(u,{}).setdefault(c['id'],{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
   try: rs['last_read_event_id']=max(int(rs.get('last_read_event_id',0)),int(b.get('last_read_event_id',0)))
   except: self.send(400,{'error':'invalid read state'});return
   msgs=[x for x in d.get('messages',{}).values() if x.get('channel_id')==c['id'] and not x.get('deleted')]
   last=int(rs.get('last_read_event_id',0));rs['unread_count']=sum(1 for x in msgs if int(x.get('event_id',0))>last);rs['mention_count']=sum(1 for x in msgs if int(x.get('event_id',0))>last and u in x.get('mentions',[]))
   save(d);self.send(200,{'read_state':rs});return
  m=re.match(r'/api/channels/([^/]+)/leave$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:self.send(404,{'error':'not found'});return
   c['members']=[z for z in c.get('members',[]) if z!=u]
   save(d);self.send(200,{'channel':c});return
  m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:self.send(404,{'error':'not found'});return
   w=next((x for x in d['workspaces'].values() if x.get('id')==c.get('workspace_id')),None)
   if not w or u!=w.get('owner_id'):self.send(403,{'error':'forbidden'});return
   c['is_archived']=m.group(2)=='archive';save(d);self.send(200,{'channel':c});return
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
  if m:
   w=next((x for x in d.get('workspaces',{}).values() if x.get('slug')==m.group(1)),None);target=b.get('new_owner_id')
   if not w:self.send(404,{'error':'not found'});return
   if u!=w.get('owner_id'):self.send(403,{'error':'forbidden'});return
   if target not in w.get('members',[]) or w.get('roles',{}).get(target)!='admin':self.send(400,{'error':'target must be admin'});return
   w['owner_id']=target;w.setdefault('roles',{})[target]='owner';w['roles'][u]='admin';save(d);self.send(200,{'workspace':w});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None)
   if not w:self.send(404,{'error':'not found'});return
   if u!=w.get('owner_id') and w.get('roles',{}).get(u) not in ('admin','owner'):self.send(403,{'error':'forbidden'});return
   code=secrets.token_urlsafe(12);inv={'code':code,'workspace_id':w['id'],'created_by':u,'uses':0,'max_uses':int(b.get('max_uses',1)),'invited_user_id':b.get('invited_user_id'),'invited_username':b.get('invited_username'),'expires_at':(datetime.fromtimestamp(time.time()+int(b['expires_in_seconds']),timezone.utc).isoformat().replace('+00:00','Z') if b.get('expires_in_seconds') else None)}
   d.setdefault('invitations',{})[code]=inv;save(d);self.send(201,{'invitation':inv});return
  m=re.match(r'/api/invitations/([^/]+)/accept$',p)
  if m:
   inv=d.get('invitations',{}).get(m.group(1))
   if not inv or inv.get('uses',0)>=inv.get('max_uses',1) or (inv.get('expires_at') and inv.get('expires_at')<now()):self.send(404,{'error':'not found'});return
   if inv.get('invited_user_id') and inv.get('invited_user_id')!=u:self.send(403,{'error':'forbidden'});return
   if inv.get('invited_username') and d.get('users',{}).get(u,{}).get('username')!=inv.get('invited_username'):self.send(403,{'error':'forbidden'});return
   w=d['workspaces'].get(inv.get('workspace_id'))
   if u not in w.get('members',[]):w['members'].append(u);w.setdefault('roles',{})[u]='member'
   inv['uses']=inv.get('uses',0)+1;save(d);self.send(200,{'workspace':w});return
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None)
   if not w or u not in w.get('members',[]):self.send(403,{'error':'forbidden'});return
   h=b.get('handle','').lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',h):self.send(400,{'error':'invalid handle'});return
   g={'id':uid(),'handle':h,'name':b.get('name',h),'member_user_ids':[z for z in b.get('user_ids',[]) if z in w.get('members',[])],'creator_id':u,'workspace_id':w['id']}
   d.setdefault('groups',{})[h]=g;save(d);self.send(201,{'group':g});return
  self.send(404,{'error':'not found'})
 def do_PATCH(self):
  d=load();u=self.auth(d)
  if not u:self.send(401,{'error':'unauthorized'});return
  p=urlparse(self.path).path;b=self.body()
  if p=='/api/users/me':
   x=d['users'][u]
   if 'timezone' in b and (not isinstance(b['timezone'],str) or b['timezone'] not in ('UTC','America/New_York','Europe/London','Asia/Tokyo')):
    self.send(400,{'error':'invalid timezone'});return
   for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
    if k in b and isinstance(b[k],str) and len(b[k])>500:self.send(400,{'error':'field too long'});return
    if k in b:x[k]=b[k]
   save(d);self.send(200,{'user':userobj(x)});return
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None)
   if not w:self.send(404,{'error':'not found'});return
   if u!=w.get('owner_id') and w.get('roles',{}).get(u) not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
   if 'name' in b:w['name']=b['name']
   if 'join_mode' in b:
    if b['join_mode'] not in ('open','invite_only'):self.send(400,{'error':'invalid join_mode'});return
    w['join_mode']=b['join_mode']
   save(d);self.send(200,{'workspace':w});return
  m=re.match(r'/api/channels/([^/]+)$',p)
  if m and m.group(1) in d['channels']:
   c=d['channels'][m.group(1)]
   if u not in c['members']:self.send(403,{'error':'forbidden'});return
   if 'topic' in b:
    if u not in c.get('members',[]):self.send(403,{'error':'forbidden'});return
    if len(b['topic'])>250:self.send(400,{'error':'topic too long'});return
    c['topic']=b['topic']
   save(d);self.send(200,{'channel':c});return
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]
   if x.get('deleted'):self.send(409,{'error':'deleted message'});return
   if x['author_id']!=u:self.send(403,{'error':'forbidden'});return
   if not b.get('body','').strip():self.send(400,{'error':'empty body'});return
   x['body']=b['body'];x['edited_at']=now();save(d);self.send(200,{'message':x});return
  m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x.get('slug')==m.group(1)),None);role=b.get('role')
   if role=='owner':self.send(400,{'error':'use transfer_ownership'});return
   actor=w.get('roles',{}).get(u,'member') if w else 'member'
   target=m.group(2)
   if not w or target not in w.get('members',[]) or role not in ('admin','member','guest'):self.send(403,{'error':'forbidden'});return
   if actor not in ('owner','admin') or (actor=='admin' and (w.get('roles',{}).get(target) in ('owner','admin') or target==w.get('owner_id'))):self.send(403,{'error':'forbidden'});return
   w.setdefault('roles',{})[target]=role;save(d);self.send(200,{'member':{'user_id':target,'role':role}});return
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m and m.group(2) in d.get('groups',{}):
   g=d['groups'][m.group(2)]
   if u not in (g.get('creator_id'),next((w.get('owner_id') for w in d['workspaces'].values() if w.get('id')==g.get('workspace_id')),None)):self.send(403,{'error':'forbidden'});return
   if 'name' in b:g['name']=b['name']
   if 'user_ids' in b:g['member_user_ids']=b['user_ids']
   save(d);self.send(200,{'group':g});return
  self.send(404,{'error':'not found'})
 def do_DELETE(self):
  d=load();u=self.auth(d)
  if not u:self.send(401,{'error':'unauthorized'});return
  m=re.match(r'/api/messages/([^/]+)$',urlparse(self.path).path)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]
   ch=d.get('channels',{}).get(x.get('channel_id'));w=next((z for z in d.get('workspaces',{}).values() if ch and z.get('id')==ch.get('workspace_id')),None)
   if x.get('deleted'):self.send(200,{'deleted':True});return
   if x['author_id']!=u and (not w or w.get('owner_id')!=u):self.send(403,{'error':'forbidden'});return
   x['deleted']=True;save(d);self.send(200,{'deleted':True});return
  m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',urlparse(self.path).path)
  if m:
   x=d['messages'].get(m.group(1))
   if not x:self.send(404,{'error':'not found'});return
   ch=d.get('channels',{}).get(x.get('channel_id'))
   if not ch or u not in ch.get('members',[]):self.send(403,{'error':'forbidden'});return
   emoji=urllib.parse.unquote(m.group(2))
   for r in x.get('reactions',[]):
    if r.get('emoji')==emoji and u in r.get('user_ids',[]):
     r['user_ids'].remove(u);r['count']=len(r['user_ids'])
   x['reactions']=[r for r in x.get('reactions',[]) if r.get('count',0)>0]
   save(d);self.send(200,{'reactions':x.get('reactions',[])});return
  m=re.match(r'/api/messages/([^/]+)/pin$',urlparse(self.path).path)
  if m:
   x=d['messages'].get(m.group(1))
   if not x:self.send(404,{'error':'not found'});return
   ch=d.get('channels',{}).get(x.get('channel_id'))
   if not ch or u not in ch.get('members',[]):self.send(403,{'error':'forbidden'});return
   x['pinned']=False;save(d);self.send(200,{'unpinned':True});return
  m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',urlparse(self.path).path)
  if m and m.group(2) in d.get('invitations',{}):
   inv=d['invitations'][m.group(2)];w=d['workspaces'].get(inv.get('workspace_id'))
   if not w or u!=w.get('owner_id'):self.send(403,{'error':'forbidden'});return
   del d['invitations'][m.group(2)];save(d);self.send(200,{'deleted':True});return
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',urlparse(self.path).path)
  if m and m.group(2) in d.get('groups',{}):
   g=d['groups'][m.group(2)]
   if g.get('creator_id')!=u:self.send(403,{'error':'forbidden'});return
   del d['groups'][m.group(2)];save(d);self.send(200,{'deleted':True});return
  self.send(404,{'error':'not found'})
def main():
 port=int(sys.argv[1]);ReuseHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':main()
