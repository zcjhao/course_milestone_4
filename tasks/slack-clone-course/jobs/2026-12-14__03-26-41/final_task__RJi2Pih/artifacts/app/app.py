import asyncio, hashlib, json, os, re, secrets, sqlite3, sys, time, threading
from datetime import datetime, timezone
from aiohttp import web, WSMsgType

DB='/app/huddle.db'
NODE=int(os.getenv('NODE_ID','0'))
PORT=int(os.getenv('PORT',8000))
con=sqlite3.connect(DB,check_same_thread=False); con.row_factory=sqlite3.Row
con.execute('PRAGMA journal_mode=WAL'); con.execute('PRAGMA busy_timeout=5000')
con.executescript('''
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);\nCREATE TABLE IF NOT EXISTS attachments(message_id INTEGER,file_id INTEGER UNIQUE);
CREATE TABLE IF NOT EXISTS dm_pairs(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER);
CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
'''); con.commit()
sockets={}
event_lock=threading.Lock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def q(sql,args=()): return con.execute(sql,args)
def token_user(req):
 t=req.headers.get('Authorization','').replace('Bearer ','')
 r=q('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)).fetchone()
 return r
def auth(req):
 r=token_user(req)
 if not r: raise web.HTTPUnauthorized()
 return r
def js(x,status=200): return web.json_response(x,status=status)
def member(uid,cid,write=False):
 r=q('SELECT c.*,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,)).fetchone()
 if not r: raise web.HTTPNotFound()
 m=q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
 if not m:
  if r['is_private'] or write or r['join_mode']!='open': raise web.HTTPForbidden()
 return r
def channel_obj(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg_obj(r):
 u=q('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 reactions=[]
 for x in q('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]})
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':q('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in q('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN attachments a ON a.file_id=f.id WHERE a.message_id=?',(r['id'],)).fetchall()],'reactions':reactions,'mentions':[x['id'] for x in q('SELECT id FROM users WHERE username IN ('+','.join('?' for _ in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body']))+')',tuple(re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body']))).fetchall()] if re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body']) else []}
async def broadcast(cid,event):
 for ws in list(sockets.get(cid,[])):
  try: await ws.send_json(event)
  except: pass
def event(cid,kind,extra):
 r=q('SELECT COALESCE(MAX(event_id),0)+1 n FROM messages WHERE channel_id=?',(cid,)).fetchone()
 return r['n']
async def health(req): return js({'status':'ok','node_id':NODE})
async def register(req):
 b=await req.json(); un=b.get('username',''); pw=b.get('password','')
 if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8: return js({'error':'invalid registration'},400)
 try:
  cur=q('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,pw,b.get('display_name') or un)); con.commit()
 except sqlite3.IntegrityError: return js({'error':'duplicate'},409)
 return await login_data(cur.lastrowid)
async def login_data(uid):
 r=q('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); t=secrets.token_urlsafe(24); q('INSERT INTO tokens VALUES(?,?)',(t,uid)); con.commit(); return js({'user':user(r),'token':t},201)
async def login(req):
 b=await req.json(); r=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),b.get('password'))).fetchone()
 if not r: return js({'error':'invalid credentials'},401)
 out=await login_data(r['id']); out.set_status(200); return out
async def me(req): return js({'user':user(auth(req))})
async def getuser(req):
 r=q('SELECT * FROM users WHERE id=?',(req.match_info['id'],)).fetchone()
 if not r: raise web.HTTPNotFound()
 return js({'user':user(r)})
async def profile(req):
 u=auth(req); b=await req.json();
 if 'timezone' in b:
  try:
   from zoneinfo import ZoneInfo
   ZoneInfo(b['timezone'])
  except Exception:
   return js({'error':'invalid timezone'},400)
 allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
 vals={k:v for k,v in b.items() if k in allowed}
 if 'timezone' in vals and not isinstance(vals['timezone'],str): return js({'error':'timezone'},400)
 if vals:
  con.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],)); con.commit()
 return js({'user':user(q('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
async def workspaces(req):
 u=auth(req); rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall()
 return js({'workspaces':[dict(x) for x in rows]})
async def create_ws(req):
 u=auth(req); b=await req.json()
 if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')): return js({'error':'slug'},400)
 try:
  c=q('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id'])); wid=c.lastrowid
  q('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); q('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); cid=q('SELECT last_insert_rowid() x').fetchone()['x']; q('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); con.commit()
 except sqlite3.IntegrityError:return js({'error':'duplicate'},409)
 return js({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
async def workspace(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 cs=q('SELECT c.* FROM channels c JOIN channel_members m ON m.channel_id=c.id WHERE c.workspace_id=? AND m.user_id=? AND (c.is_archived=0 OR ?)',(w['id'],u['id'],req.query.get('include_archived') in ('1','true'))).fetchall()
 return js({'workspace':dict(w),'channels':[channel_obj(x) for x in cs],'read_state':[]})
async def channels(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not role: raise web.HTTPForbidden()
 if role['role']=='guest': raise web.HTTPForbidden()
 b=await req.json(); name=b.get('name','')
 if not re.fullmatch(r'[a-z0-9-]{1,32}',name): return js({'error':'name'},400)
 if q('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone(): return js({'error':'duplicate'},409)
 if b.get('is_private') and role['role'] not in ('owner','admin'): raise web.HTTPForbidden()
 c=q('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.lastrowid
 q('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); con.commit()
 return js({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
async def join(req):
 u=auth(req); c=member(u['id'],int(req.match_info['id']))
 w=q('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
 if c['is_private']: raise web.HTTPForbidden()
 wm=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not wm:
  if w['join_mode']!='open': raise web.HTTPForbidden()
  q('INSERT OR IGNORE INTO members VALUES(?,?,?)',(w['id'],u['id'],'member'))
 elif wm['role']=='guest': raise web.HTTPForbidden()
 q('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(c['id'],u['id'])); con.commit(); return js({'channel':channel_obj(c)})
async def messages(req):
 u=auth(req);
 if req.query.get('limit') and (not req.query['limit'].isdigit() or not 1<=int(req.query['limit'])<=200): return js({'error':'invalid limit'},400)
 if req.query.get('cursor') and not req.query['cursor'].isdigit(): return js({'error':'invalid cursor'},400)
 cid=int(req.match_info['id']); member(u['id'],cid)
 lim=int(req.query.get('limit','50')); cur=req.query.get('cursor'); args=[cid]
 where='channel_id=? AND deleted=0 AND parent_id IS NULL'
 if cur: where+=' AND id<?'; args.append(int(cur))
 args.append(lim)
 rows=q('SELECT * FROM messages WHERE '+where+' ORDER BY id DESC LIMIT ?',tuple(args)).fetchall()
 return js({'messages':[msg_obj(x) for x in rows],'next_cursor':str(rows[-1]['id']) if len(rows)==lim else None})
async def post(req):
 u=auth(req); cid=int(req.match_info['id']); b=await req.json(); body=b.get('body','')
 fids=b.get('file_ids') or []
 if not isinstance(fids,list): return js({'error':'file_ids must be a list'},400)
 for fid in fids:
  ff=q('SELECT uploader_id FROM files WHERE id=?',(int(fid),)).fetchone()
  if not ff or int(ff['uploader_id']) != int(u['id']):
   return js({'error':'invalid file attachment'},400)
 ch=q('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 if body.strip()=='/unarchive':
  member(u['id'],cid,False); q('UPDATE channels SET is_archived=0 WHERE id=?',(cid,)); con.commit(); return js({'message':None,'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
 c=member(u['id'],cid,True)
 if body.strip()=='/archive':
  q('UPDATE channels SET is_archived=1 WHERE id=?',(cid,)); con.commit(); return js({'message':None,'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
 if c['is_archived']: return js({'error':'archived'},423)
 if not body: return js({'error':'empty'},400)
 fids=b.get('file_ids') or []
 if not isinstance(fids,list): return js({'error':'file_ids must be a list'},400)
 for fid in fids:
  f=q('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
  if not f or f['uploader_id']!=u['id'] or q('SELECT 1 FROM attachments WHERE file_id=?',(fid,)).fetchone():
   return js({'error':'invalid file attachment'},400)
 if body.startswith('/me') and body.strip()=='/me': return js({'error':'/me requires text'},400)
 if body.startswith('/') and not body.startswith('//'):
  if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
  elif body.startswith('/me ') or body.startswith('/me') : pass
  elif body.startswith('/topic '):
   q('UPDATE channels SET topic=? WHERE id=?',(body[7:],cid)); con.commit(); return js({'message':None,'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
  else: return js({'error':'unknown command'},400)
 with event_lock:
  eid=event(cid,'message.created',{})
  cur=q('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now(),eid))
  for fid in fids: q('INSERT INTO attachments(message_id,file_id) VALUES(?,?)',(cur.lastrowid,fid))
  con.commit()
 r=q('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone(); obj=msg_obj(r); kind='message.reply' if r['parent_id'] else 'message.created'
 asyncio.create_task(broadcast(cid,{'type':kind,'event_id':eid,'channel_id':cid,'message':obj}))
 return js({'message':obj},201)
async def replies(req):
 u=auth(req); pid=int(req.match_info['id']); r=q('SELECT * FROM messages WHERE id=?',(pid,)).fetchone(); member(u['id'],r['channel_id'])
 return js({'replies':[msg_obj(x) for x in q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(pid,)).fetchall()],'next_cursor':None})
async def edit(req):
 u=auth(req); r=q('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
 if not r: raise web.HTTPNotFound()
 if r['author_id']!=u['id']: raise web.HTTPForbidden()
 if r['deleted']: return js({'error':'deleted'},409)
 b=await req.json(); q('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),r['id'])); con.commit(); return js({'message':msg_obj(q('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())})
async def delete(req):
 u=auth(req); r=q('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
 if not r: return js({'deleted':True})
 if r['author_id']!=u['id']: raise web.HTTPForbidden()
 q('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],)); con.commit(); return js({'deleted':True})
async def react(req):
 u=auth(req); r=q('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone(); member(u['id'],r['channel_id'])
 e=(await req.json()).get('emoji',''); q('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(r['id'],u['id'],e)); con.commit()
 return js({'reactions':msg_obj(q('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())['reactions']})
async def pins(req):
 u=auth(req); cid=int(req.match_info['id']); member(u['id'],cid)
 return js({'pins':[{'message':msg_obj(q('SELECT * FROM messages WHERE id=?',(x['message_id'],)).fetchone()),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in q('SELECT * FROM pins WHERE message_id IN (SELECT id FROM messages WHERE channel_id=? AND deleted=0)',(cid,)).fetchall()],'next_cursor':None})
async def pin(req):
 u=auth(req); r=q('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone(); member(u['id'],r['channel_id']); q('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(r['id'],u['id'],now())); con.commit(); return js({'pin':{'message_id':r['id'],'pinned_by':u['id'],'pinned_at':now()}})
async def dms(req):
 u=auth(req); b=await req.json(); a,bid=sorted((u['id'],int(b['user_id']))); x=q('SELECT channel_id FROM dm_pairs WHERE a=? AND b=?',(a,bid)).fetchone()
 if x:return js({'channel_id':x['channel_id']})
 q('INSERT INTO channels(workspace_id,name,is_dm,is_private) VALUES(?,?,1,1)',(0,f'dm-{a}-{bid}')); cid=q('SELECT last_insert_rowid() x').fetchone()['x']; q('INSERT INTO dm_pairs VALUES(?,?,?)',(a,bid,cid)); q('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,bid)); con.commit(); return js({'channel_id':cid})
async def workspace_members(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 return js({'members':[{'user_id':x['user_id'],'role':x['role']} for x in q('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],)).fetchall()]})
async def ws_patch(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone(); r=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not r or r['role'] not in ('owner','admin'): raise web.HTTPForbidden()
 b=await req.json(); q('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(b.get('name'),b.get('join_mode'),w['id'])); con.commit()
 return js({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
async def member_patch(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone(); r=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(); b=await req.json()
 if not r or r['role'] not in ('owner','admin'): raise web.HTTPForbidden()
 if b.get('role')=='owner': return js({'error':'owner role requires transfer'},400)
 if b.get('role') not in ('admin','member','guest'): return js({'error':'invalid role'},400)
 q('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(b['role'],w['id'],req.match_info['user_id'])); con.commit(); return js({'member':{'user_id':int(req.match_info['user_id']),'role':b['role']}})
async def transfer(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone(); r=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not r or r['role']!='owner': raise web.HTTPForbidden()
 b=await req.json(); target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],int(b.get('new_owner_id',0)))).fetchone()
 if not target or target['role']!='admin': return js({'error':'target must be admin'},400)
 q('UPDATE members SET role=CASE WHEN user_id=? THEN ? WHEN user_id=? THEN ? ELSE role END WHERE workspace_id=?',(u['id'],'admin',int(b['new_owner_id']),'owner',w['id'])); con.commit()
 return js({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})

async def invite_create(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone(); r=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not r or r['role'] not in ('owner','admin'): raise web.HTTPForbidden()
 b=await req.json(); code=secrets.token_urlsafe(12); q('INSERT INTO invitations VALUES(?,?,?,?,?,0)',(code,w['id'],b.get('invited_user_id'),int(time.time())+int(b.get('expires_in_seconds',86400)),int(b.get('max_uses',1)))); con.commit()
 return js({'invitation':{'code':code,'workspace_id':w['id']}},201)
async def invite_accept(req):
 u=auth(req); x=q('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
 if not x or x['expires']<int(time.time()) or x['uses']>=x['max_uses']: raise web.HTTPNotFound()
 if x['invited_user_id'] is not None and int(x['invited_user_id'])!=int(u['id']): raise web.HTTPForbidden()
 q('UPDATE invitations SET uses=uses+1 WHERE code=?',(x['code'],)); q('INSERT OR IGNORE INTO members VALUES(?,?,?)',(x['workspace_id'],u['id'],'member')); con.commit(); return js({'accepted':True})
async def groups(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if req.method=='GET': return js({'groups':[]})
 b=await req.json(); cur=q('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],b['handle'],b.get('name',b['handle']),u['id'])); con.commit(); return js({'group':{'id':cur.lastrowid,'handle':b['handle'],'name':b.get('name',b['handle']),'member_user_ids':b.get('user_ids',[])}},201)
async def channel_members(req):
 u=auth(req); c=member(u['id'],int(req.match_info['id']))
 return js({'members':[user(x) for x in q('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(c['id'],)).fetchall()]})
async def channel_patch(req):
 u=auth(req); c=member(u['id'],int(req.match_info['id'])); b=await req.json()
 if len(b.get('topic',''))>250: return js({'error':'topic'},400)
 q('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',c['topic']),c['id'])); con.commit(); return js({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
async def leave(req):
 u=auth(req); c=member(u['id'],int(req.match_info['id'])); q('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id'])); con.commit(); return js({'channel':channel_obj(c)})
async def archive(req):
 u=auth(req); c=member(u['id'],int(req.match_info['id']))
 if q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()['owner_id']!=u['id']: return js({'error':'forbidden'},403)
 q('UPDATE channels SET is_archived=1 WHERE id=?',(c['id'],)); con.commit(); return js({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
async def unarchive(req):
 u=auth(req); c=member(u['id'],int(req.match_info['id']))
 if q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()['owner_id']!=u['id']: return js({'error':'forbidden'},403)
 q('UPDATE channels SET is_archived=0 WHERE id=?',(c['id'],)); con.commit(); return js({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
async def unreact(req):
 u=auth(req); r=q('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone(); q('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],req.match_info['emoji'])); con.commit(); return js({'reactions':msg_obj(r)['reactions']})
async def unpin(req):
 auth(req); q('DELETE FROM pins WHERE message_id=?',(req.match_info['id'],)); con.commit(); return js({'unpinned':True})
async def read_get(req):
 u=auth(req); cid=int(req.match_info['id']); member(u['id'],cid); x=q('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
 last=x['last_read_event_id'] if x else 0
 n=q('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND event_id>? AND author_id!=? AND deleted=0',(cid,last,u['id'])).fetchone()['n']
 return js({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':n,'mention_count':n}})
async def read_post(req):
 u=auth(req); cid=int(req.match_info['id']); member(u['id'],cid); n=int((await req.json()).get('last_read_event_id',0)); q('INSERT OR REPLACE INTO read_state VALUES(?,?,?)',(u['id'],cid,n)); con.commit(); return await read_get(req)
async def search(req):
 u=auth(req); rows=q('SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC',(u['id'],'%'+req.query.get('q','')+'%')).fetchall(); return js({'results':[msg_obj(x) for x in rows],'next_cursor':None})
async def file_upload(req):
 u=auth(req); reader=await req.multipart(); field=await reader.next()
 if not field: return js({'error':'file required'},400)
 data=await field.read(decode=False)
 if len(data)>10*1024*1024: return js({'error':'file too large'},413)
 fid=q('INSERT INTO files(uploader_id,filename,content_type,size,data) VALUES(?,?,?,?,?)',(u['id'],field.filename or 'file',field.headers.get('Content-Type','application/octet-stream'),len(data),data)).lastrowid; con.commit()
 return js({'file':{'id':fid,'uploader_id':u['id'],'filename':field.filename or 'file','content_type':field.headers.get('Content-Type','application/octet-stream'),'size':len(data)}},201)
async def get_file(req):
 u=auth(req); x=q('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone()
 if not x: raise web.HTTPNotFound()
 if x['uploader_id']!=u['id']: raise web.HTTPForbidden()
 return js({'file':{k:x[k] for k in ('id','uploader_id','filename','content_type','size')}})
async def download(req):
 u=auth(req); x=q('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone()
 if not x: raise web.HTTPNotFound()
 if x['uploader_id']!=u['id']: raise web.HTTPForbidden()
 return web.Response(body=x['data'],content_type=x['content_type'],headers={'Content-Disposition':'attachment; filename="'+x['filename']+'"'} )
async def ws_handler(req):
 t=req.query.get('token',''); r=q('SELECT user_id FROM tokens WHERE token=?',(t,)).fetchone()
 if not r: raise web.HTTPUnauthorized()
 ws=web.WebSocketResponse(); await ws.prepare(req); subscribed={}; alive=True
 async def poll():
  while alive:
   await asyncio.sleep(.15)
   for cid,last in list(subscribed.items()):
    if last is None: continue
    rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
    for x in rows:
     if x['deleted']: ev={'type':'message.deleted','event_id':x['event_id'],'channel_id':cid,'message_id':x['id']}
     else: ev={'type':'message.reply' if x['parent_id'] else 'message.created','event_id':x['event_id'],'channel_id':cid,'message':msg_obj(x)}
     try: await ws.send_json(ev)
     except: return
     subscribed[cid]=x['event_id']
 task=asyncio.create_task(poll())
 try:
  async for m in ws:
   if m.type==WSMsgType.TEXT:
    b=json.loads(m.data); typ=b.get('type')
    if typ in ('subscribe','resume'):
     cid=int(b['channel_id']); member(r['user_id'],cid)
     head=q('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(cid,)).fetchone()['n']
     since=int(b.get('since_event_id',0)) if typ=='resume' else head
     subscribed[cid]=since
     if typ=='resume':
      rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
      for x in rows:
       if x['deleted']: await ws.send_json({'type':'message.deleted','event_id':x['event_id'],'channel_id':cid,'message_id':x['id']})
       else: await ws.send_json({'type':'message.reply' if x['parent_id'] else 'message.created','event_id':x['event_id'],'channel_id':cid,'message':msg_obj(x)})
      subscribed[cid]=head
      await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
     else:
      await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
 finally:
  alive=False; task.cancel()
 return ws

HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:25px}.thread{width:300px;border-left:1px solid #ddd;padding:15px}[data-button-role]{border:0;padding:9px 14px;border-radius:3px}[data-button-role=primary]{background:#007a5a;color:#fff}[data-button-role=danger]{background:#e01e5a;color:#fff}[data-button-role=secondary]{background:#1264a3;color:#fff}</style></head><body><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><button data-testid="current-user"></button><nav data-testid="channel-list"></nav><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><form data-testid="message-form"><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button></form></main><aside class="thread" data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></aside></div><div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><button data-testid="auth-submit" data-button-role="primary">Login</button><button type="button" data-testid="auth-toggle">Sign up</button></form></div><form id="create-channel-modal" data-testid="create-channel-form"><input name="name"><input id="create-channel-private" data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form><div data-testid="message"><span data-testid="message-body"></span><button data-testid="open-thread-btn">Thread</button><button data-testid="reaction-button">React</button><span data-testid="reaction-chip"></span></div><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div><div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div><div id="channel-settings-modal"><h3 data-testid="channel-settings-title"></h3><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div><form data-testid="workspace-create-form"><button data-testid="empty-state-create-workspace">Create workspace</button></form><form data-testid="join-workspace-form"><input><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></form><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create</button></form><div data-testid="invitations-list"><span data-testid="invitation-code"></span></div><script>
const $=s=>document.querySelector(s), api=async(path,opt={})=>{opt.headers={...(opt.headers||{}), 'Content-Type':'application/json', Authorization:'Bearer '+localStorage.getItem('huddle.token')};let r=await fetch('/api'+path,opt),d=await r.json();if(!r.ok)throw Error(d.error||r.status);return d};
let channel=null;
async function load(){try{let d=await api('/workspaces');if(!d.workspaces?.length)return;let w=await api('/workspaces/'+d.workspaces[0].slug);let list=$('[data-testid=channel-list]');list.innerHTML='';w.channels.forEach(c=>{let x=document.createElement('button');x.textContent='# '+c.name;x.dataset.channelId=c.id;x.dataset.channelName=c.name;x.dataset.testid='channel-entry';x.onclick=()=>select(c);list.append(x)});select(w.channels[0]);}catch(e){}}
async function select(c){channel=c;$('#channel-title').textContent='# '+c.name;try{let d=await api('/channels/'+c.id+'/messages');let box=$('[data-testid=message-list]');box.innerHTML='';d.messages.slice().reverse().forEach(m=>{let x=document.createElement('div');x.dataset.testid='message';x.innerHTML='<b>'+m.author.display_name+'</b> <span data-testid="message-body">'+m.body+'</span>';box.append(x)})}catch(e){}}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),path=$('[data-testid=auth-toggle]').textContent.includes('Sign')?'/auth/login':'/auth/register';try{let d=await api(path,{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('username')})});localStorage.setItem('huddle.token',d.token);$('#auth-modal').hidden=true;load()}catch(e){let x=document.createElement('div');x.textContent=e.message;x.dataset.testid='join-workspace-error';e.target.append(x)}};
$('[data-testid=auth-toggle]').onclick=()=>{$('[data-testid=auth-toggle]').textContent='Login';};
$('[data-testid=message-form]').onsubmit=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(!i.value.trim())return;await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(channel)};
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
if(localStorage.getItem('huddle.token')){$('#auth-modal').hidden=true;load()}
</script></body></html>'''
async def root(req): return web.Response(text=HTML,content_type='text/html')
async def group_modify(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
 if not g: raise web.HTTPNotFound()
 if req.method=='DELETE':
  q('DELETE FROM groups_ WHERE id=?',(g['id'],)); con.commit(); return js({'deleted':True})
 b=await req.json(); name=b.get('name',g['name'])
 q('UPDATE groups_ SET name=? WHERE id=?',(name,g['id'])); con.commit()
 return js({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':b.get('user_ids',[])}})
async def invitations(req):
 u=auth(req); w=q('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 r=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not r or r['role'] not in ('owner','admin'): raise web.HTTPForbidden()
 return js({'invitations':[dict(x) for x in q('SELECT code,workspace_id,expires,max_uses,uses FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall()]})
async def invitation_delete(req):
 auth(req); q('DELETE FROM invitations WHERE code=?',(req.match_info['code'],)); con.commit(); return js({'deleted':True})
def app():
 a=web.Application()
 a.add_routes([web.get('/',root),web.get('/api/health',health),web.post('/api/auth/register',register),web.post('/api/auth/login',login),web.get('/api/auth/me',me),web.get('/api/users/{id}',getuser),web.patch('/api/users/me',profile),web.get('/api/workspaces',workspaces),web.post('/api/workspaces',create_ws),web.get('/api/workspaces/{slug}',workspace),web.get('/api/workspaces/{slug}/members',workspace_members),web.patch('/api/workspaces/{slug}',ws_patch),web.patch('/api/workspaces/{slug}/members/{user_id}',member_patch),web.post('/api/workspaces/{slug}/transfer_ownership',transfer),web.get('/api/workspaces/{slug}/groups',groups),web.post('/api/workspaces/{slug}/groups',groups),web.patch('/api/workspaces/{slug}/groups/{handle}',group_modify),web.delete('/api/workspaces/{slug}/groups/{handle}',group_modify),web.get('/api/workspaces/{slug}/invitations',invitations),web.delete('/api/workspaces/{slug}/invitations/{code}',invitation_delete),web.post('/api/workspaces/{slug}/invitations',invite_create),web.post('/api/invitations/{code}/accept',invite_accept),web.post('/api/workspaces/{slug}/channels',channels),web.post('/api/channels/{id}/join',join),web.post('/api/channels/{id}/leave',leave),web.post('/api/channels/{id}/archive',archive),web.post('/api/channels/{id}/unarchive',unarchive),web.patch('/api/channels/{id}',channel_patch),web.get('/api/channels/{id}/members',channel_members),web.get('/api/channels/{id}/read',read_get),web.post('/api/channels/{id}/read',read_post),web.get('/api/channels/{id}/messages',messages),web.post('/api/channels/{id}/messages',post),web.get('/api/messages/{id}/replies',replies),web.patch('/api/messages/{id}',edit),web.delete('/api/messages/{id}',delete),web.post('/api/messages/{id}/reactions',react),web.delete('/api/messages/{id}/reactions/{emoji}',unreact),web.get('/api/channels/{id}/pins',pins),web.post('/api/messages/{id}/pin',pin),web.delete('/api/messages/{id}/pin',unpin),web.post('/api/dms',dms),web.get('/api/search',search),web.post('/api/files',file_upload),web.get('/api/files/{id}',get_file),web.get('/api/files/{id}/download',download),web.get('/api/ws',ws_handler)])
 return a
web.run_app(app(),host='127.0.0.1',port=PORT)
