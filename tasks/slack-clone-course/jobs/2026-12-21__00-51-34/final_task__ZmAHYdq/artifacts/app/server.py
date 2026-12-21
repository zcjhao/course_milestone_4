import asyncio, json, os, re, secrets, sqlite3, sys, hashlib
from zoneinfo import ZoneInfo
from datetime import datetime, timezone
from aiohttp import web, WSMsgType

DB='/app/data/app.db'
os.makedirs('/app/data',exist_ok=True)
def db():
    c=sqlite3.connect(DB,timeout=10,check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000')
    return c
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init():
 c=db()
 c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS wm(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS cm(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,UNIQUE(channel_id,event_id)); CREATE TABLE IF NOT EXISTS ws_presence(user_id INTEGER,channel_id INTEGER,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS user_events(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,kind TEXT,payload TEXT);
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,expires_at TEXT,invited_user_id INTEGER,revoked INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER, UNIQUE(workspace_id,handle)); CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id)); CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
 '''); c.commit(); c.close()
def ujson(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def err(n,msg='error'): return web.json_response({'error':msg},status=n)
async def body(req):
 try:return await req.json()
 except:return {}
def user(req):
 h=req.headers.get('Authorization','')
 token=h[7:] if h.startswith('Bearer ') else req.query.get('token','')
 if not token: return None
 c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def auth(req):
 r=user(req); return r
def user_required(req):
 r=user(req)
 return r
def channel(c,i): return c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
def member(c,ch,uid): return c.execute('SELECT 1 FROM cm WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone()
def wmember(c,w,uid): return c.execute('SELECT * FROM wm WHERE workspace_id=? AND user_id=?',(w,uid)).fetchone()
def cjson(c,r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msgjson(c,r):
 au=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('SELECT emoji,COUNT(*) n FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(r['id'],x['emoji']))]})
 bodytxt=r['body'] or ''; ids=[]
 names=re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',bodytxt)
 for name in names:
  u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
  if u and u['id']!=r['author_id'] and c.execute('SELECT 1 FROM cm WHERE channel_id=? AND user_id=?',(r['channel_id'],u['id'])).fetchone(): ids.append(u['id'])
 if '@channel' in bodytxt:
  ids += [x['user_id'] for x in c.execute('SELECT user_id FROM cm WHERE channel_id=? AND user_id!=?',(r['channel_id'],r['author_id']))]
 if '@here' in bodytxt:
  ids += [x['user_id'] for x in c.execute('SELECT user_id FROM ws_presence WHERE channel_id=? AND user_id!=?',(r['channel_id'],r['author_id']))]
 ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
 for handle in re.findall(r'(?<![\\w@])@([A-Za-z0-9_-]+)',bodytxt):
  if handle in ('channel','here'): continue
  gs=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],handle)).fetchall() if ch else []
  for g in gs:
   ids += [x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? AND user_id!=? AND user_id IN (SELECT user_id FROM cm WHERE channel_id=?)',(g['id'],r['author_id'],r['channel_id']))]
 ids=list(dict.fromkeys(x for x in ids if x!=r['author_id']))
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':ujson(au),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in c.execute('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=?',(r['id'],)).fetchall()],'reactions':rx,'mentions':ids}
def event(c,ch,kind,payload):
 n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(ch,)).fetchone()[0]
 c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch,n,kind,json.dumps(payload))); return n
async def health(req): return web.json_response({'status':'ok','node_id':req.app['node']})
async def register(req):
 d=await body(req); un=d.get('username',''); pw=d.get('password','')
 if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err(400,'invalid')
 c=db()
 try:
  h=hashlib.sha256(pw.encode()).hexdigest(); cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,h,d.get('display_name') or un)); uid=cur.lastrowid
  tok=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(tok,uid)); c.commit()
 except sqlite3.IntegrityError:c.close();return err(409,'duplicate')
 r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();c.close();return web.json_response({'user':ujson(r),'token':tok},status=201)
async def login(req):
 d=await body(req);c=db();r=c.execute('SELECT * FROM users WHERE username=?',(d.get('username',''),)).fetchone()
 if not r or hashlib.sha256(d.get('password','').encode()).hexdigest()!=r['password']:c.close();return err(401)
 t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();c.close();return web.json_response({'user':ujson(r),'token':t})
async def me(req):
 r=auth(req);return err(401) if r is None else web.json_response({'user':ujson(r)})
async def workspaces(req):
 r=auth(req)
 if not r:return err(401)
 c=db()
 if req.method=='POST':
  d=await body(req)
  if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):c.close();return err(400)
  try:
   x=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d.get('name',''),r['id'])).lastrowid
   c.execute('INSERT INTO wm VALUES(?,?,?)',(x,r['id'],'owner')); ch=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(x,'general')).lastrowid;c.execute('INSERT INTO cm VALUES(?,?)',(ch,r['id']));c.commit()
  except sqlite3.IntegrityError:c.close();return err(409)
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(x,)).fetchone();q=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone();c.close()
  return web.json_response({'workspace':dict(w),'general_channel':cjson(None,q)},status=201)
 rows=c.execute('SELECT w.* FROM workspaces w JOIN wm m ON m.workspace_id=w.id WHERE m.user_id=?',(r['id'],)).fetchall();c.close()
 return web.json_response({'workspaces':[dict(x) for x in rows]})
async def workspace(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return err(404)
 if req.method=='PATCH':
  role=wmember(c,w['id'],r['id'])
  if not role or role['role'] not in ('owner','admin'):c.close();return err(403)
  d=await body(req)
  if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):c.close();return err(400)
  c.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(d.get('name'),d.get('join_mode'),w['id']))
  c.commit();w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone();c.close()
  return web.json_response({'workspace':dict(w)})
 include_arch=req.query.get('include_archived') in ('1','true')
 cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],include_arch)).fetchall()
 visible=[x for x in cs if not x['is_private'] or member(c,x['id'],r['id'])]
 states=[]
 for x in visible:
  c.execute('INSERT OR IGNORE INTO read_state(user_id,channel_id) VALUES(?,?)',(r['id'],x['id']))
  st=c.execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(r['id'],x['id'])).fetchone()
  head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(x['id'],)).fetchone()[0]
  states.append({'channel_id':x['id'],'last_read_event_id':st['last_read_event_id'],'unread_count':max(0,head-st['last_read_event_id']),'mention_count':0})
 c.commit();c.close()
 return web.json_response({'workspace':dict(w),'channels':[cjson(None,x) for x in visible],'read_state':states})

async def workspace_members(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return err(404)
 if not wmember(c,w['id'],r['id']):c.close();return err(403)
 rows=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM wm m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
 out=[{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in rows]
 c.close();return web.json_response({'members':out})

async def workspace_role(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return err(404)
 actor=wmember(c,w['id'],r['id']); target=wmember(c,w['id'],int(req.match_info['user_id']))
 if not target:c.close();return err(404)
 d=await body(req);role=d.get('role')
 if role not in ('owner','admin','member','guest'):c.close();return err(400)
 if role=='owner':c.close();return err(400)
 if not actor or actor['role'] not in ('owner','admin'):c.close();return err(403)
 if target['user_id']==r['id'] or target['role']=='owner':c.close();return err(403)
 if actor['role']=='admin' and target['role']=='admin':c.close();return err(403)
 c.execute('UPDATE wm SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target['user_id']));c.commit()
 out=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM wm m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],target['user_id'])).fetchone();c.close()
 return web.json_response({'member':{'user_id':out['user_id'],'role':out['role'],'username':out['username'],'display_name':out['display_name']}})

async def transfer_ownership(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return err(404)
 actor=wmember(c,w['id'],r['id'])
 if not actor or actor['role']!='owner':c.close();return err(403)
 d=await body(req);target=wmember(c,w['id'],int(d.get('new_owner_id',0)))
 if not target or target['role']!='admin':c.close();return err(400)
 c.execute('UPDATE wm SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],r['id']))
 c.execute('UPDATE wm SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target['user_id']))
 c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target['user_id'],w['id']));c.commit()
 w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone();c.close()
 return web.json_response({'workspace':dict(w)})

async def channel_update(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 w=wmember(c,q['workspace_id'],r['id'])
 if not w or (not member(c,q['id'],r['id']) and w['role']!='owner'):c.close();return err(403)
 d=await body(req)
 if 'topic' in d and (not isinstance(d['topic'],str) or len(d['topic'])>250):c.close();return err(400)
 if 'topic' in d:c.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],q['id']))
 c.commit();q=channel(c,q['id']);c.close();return web.json_response({'channel':cjson(None,q)})
async def leave(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 c.execute('DELETE FROM cm WHERE channel_id=? AND user_id=?',(q['id'],r['id']));c.commit();c.close();return web.json_response({'channel':cjson(None,q)})
async def archive(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 w=c.execute('SELECT * FROM workspaces WHERE id=?',(q['workspace_id'],)).fetchone();m=wmember(c,q['workspace_id'],r['id'])
 if not m or m['user_id']!=w['owner_id']:c.close();return err(403)
 val=1 if req.path.endswith('/archive') else 0;c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,q['id']));event(c,q['id'],'channel.archived' if val else 'channel.unarchived',{});c.commit();q=channel(c,q['id']);c.close();return web.json_response({'channel':cjson(None,q)})
async def message_change(req):
 r=auth(req)
 if not r:return err(401)
 c=db();m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
 if not m:return err(404)
 q=channel(c,m['channel_id']);wm=wmember(c,q['workspace_id'],r['id'])
 if not member(c,q['id'],r['id']):c.close();return err(403)
 if req.method=='PATCH':
  if m['deleted']:c.close();return err(409)
  if m['author_id']!=r['id']:c.close();return err(403)
  d=await body(req)
  if not isinstance(d.get('body'),str) or not d['body'].strip():c.close();return err(400)
  t=now();c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(d['body'],t,m['id']));m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone();event(c,q['id'],'message.updated',msgjson(c,m));c.commit();c.close();return web.json_response({'message':msgjson(db(),m)})
 if m['deleted']:
  c.close();return web.json_response({'deleted':True})
 if m['author_id']!=r['id'] and (not wm or wm['role']!='owner'):c.close();return err(403)
 c.execute('UPDATE messages SET deleted=1,body=? WHERE id=?',('',m['id']));event(c,q['id'],'message.deleted',{});c.commit();c.close();return web.json_response({'deleted':True})
async def reaction(req):
 r=auth(req)
 if not r:return err(401)
 c=db()
 try: mid=int(req.match_info['id'])
 except: c.close();return err(404)
 m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m:c.close();return err(404)
 if m['deleted']:c.close();return err(404)
 if not member(c,m['channel_id'],r['id']):c.close();return err(403)
 if req.method=='POST':
  d=await body(req); e=d.get('emoji','')
  if not isinstance(e,str) or not e or len(e)>64:c.close();return err(400)
  exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,r['id'],e)).fetchone()
  if not exists:
   c.execute('INSERT INTO reactions VALUES(?,?,?)',(mid,r['id'],e))
   event(c,m['channel_id'],'reaction.added',{'emoji':e,'user_id':r['id'],'message_id':mid})
 else:
  e=req.match_info['emoji']
  exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,r['id'],e)).fetchone()
  if exists:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,r['id'],e))
   event(c,m['channel_id'],'reaction.removed',{'emoji':e,'user_id':r['id'],'message_id':mid})
 c.commit(); rows=[]
 for x in c.execute('SELECT emoji,COUNT(*) n FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)', (mid,)):
  rows.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(mid,x['emoji']))]})
 c.close();return web.json_response({'reactions':rows})
async def files(req):
 r=auth(req)
 if not r:return err(401)
 c=db()
 if req.method=='POST':
  data=await req.read()
  if len(data)>10485760:return err(413)
  ct=req.headers.get('Content-Type','')
  m=re.search(r'boundary=([^;]+)',ct)
  if not m:return err(400)
  b=m.group(1).encode(); parts=data.split(b'--'+b)
  chosen=None; fn=''; typ='application/octet-stream'
  for part in parts:
   if b'Content-Disposition' not in part or b'name="file"' not in part: continue
   head,sep,content=part.partition(b'\r\n\r\n')
   if not sep: continue
   fm=re.search(br'filename="([^"]*)"',head); tm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
   fn=(fm.group(1).decode(errors='replace') if fm else 'file')
   typ=(tm.group(1).decode().strip() if tm else 'application/octet-stream')
   chosen=content.rstrip(b'\r\n-')
   break
  if chosen is None:return err(400)
  t=now(); cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(r['id'],fn,typ,len(chosen),t,chosen));c.commit()
  x=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(cur.lastrowid,)).fetchone();c.close()
  return web.json_response({'file':dict(x)},status=201)
 try: fid=int(req.match_info['id'])
 except:c.close();return err(404)
 x=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
 if not x:c.close();return err(404)
 if x['uploader_id']!=r['id'] and not c.execute('SELECT 1 FROM cm a JOIN cm b ON a.channel_id=b.channel_id WHERE a.user_id=? AND b.user_id=?',(r['id'],x['uploader_id'])).fetchone():c.close();return err(403)
 if req.path.endswith('/download'):
  out=web.Response(body=x['data'],content_type=x['content_type']);out.headers['Content-Disposition']='attachment; filename="'+x['filename']+'"';c.close();return out
 out={'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']};c.close();return web.json_response({'file':out})
async def groups(req):
 r=auth(req)
 if not r:return err(401)
 c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return err(404)
 wm=wmember(c,w['id'],r['id'])
 if not wm:c.close();return err(403)
 handle=req.match_info.get('handle')
 if req.method=='GET' and not handle:
  rows=c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall()
  out=[]
  for g in rows:
   ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
   out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
  c.close();return web.json_response({'groups':out})
 if req.method=='POST':
  d=await body(req);h=d.get('handle','');name=d.get('name','')
  if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9_-]{1,32}',h) or not isinstance(name,str) or not name.strip():c.close();return err(400)
  if c.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone():c.close();return err(409)
  cur=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,name,r['id']))
  gid=cur.lastrowid
  uids=d.get('user_ids',[])
  if not isinstance(uids,list) or any(not c.execute('SELECT 1 FROM wm WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone() for uid in uids): c.rollback();c.close();return err(400)
  for uid in uids:c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(gid,uid))
  c.commit();ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(gid,))];c.close()
  return web.json_response({'group':{'id':gid,'handle':h,'name':name,'member_user_ids':ids}},status=201)
 g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone()
 if not g:
  if req.method=='DELETE': c.close();return web.json_response({'deleted':True})
  c.close();return err(404)
 owner=(g['creator_id']==r['id'] or wm['role']=='owner')
 if req.method=='DELETE':
  if not owner:c.close();return err(403)
  c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],));c.execute('DELETE FROM groups WHERE id=?',(g['id'],));c.commit();c.close();return web.json_response({'deleted':True})
 if req.method=='PATCH':
  if not owner:c.close();return err(403)
  d=await body(req);name=d.get('name',g['name']);ids=d.get('user_ids')
  c.execute('UPDATE groups SET name=? WHERE id=?',(name,g['id']))
  if ids is not None:
   c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
   for uid in ids:
    if c.execute('SELECT 1 FROM wm WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone():c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(g['id'],uid))
  c.commit();ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))];c.close()
  return web.json_response({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
 c.close();return err(400)
async def profile(req):
 r=auth(req)
 if not r:return err(401)
 if req.method=='GET':
  try: uid=int(req.match_info['id'])
  except: return err(404)
  c=db();x=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();c.close()
  return web.json_response({'user':ujson(x)}) if x else err(404)
 d=await body(req); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
 if any(k not in allowed for k in d): return err(400)
 if 'timezone' in d:
  try: ZoneInfo(d['timezone'])
  except Exception: return err(400)
 limits={'display_name':80,'timezone':64,'avatar_url':1024,'status_text':140,'status_emoji':64}
 if any(k not in limits or not isinstance(v,str) or len(v)>limits[k] for k,v in d.items()): return err(400)
 if 'display_name' in d and not d['display_name']: return err(400)
 c=db(); sets=','.join(k+'=?' for k in d); vals=list(d.values())+[r['id']]
 if sets:
  c.execute('UPDATE users SET '+sets+' WHERE id=?',vals); x=c.execute('SELECT * FROM users WHERE id=?',(r['id'],)).fetchone(); c.execute('INSERT INTO user_events(user_id,kind,payload) VALUES(?,?,?)',(r['id'],'user.updated',json.dumps({'user':ujson(x)}))); c.commit()
 x=c.execute('SELECT * FROM users WHERE id=?',(r['id'],)).fetchone(); payload={'user':ujson(x)}
 c.close();return web.json_response(payload)
async def dms(req):
 r=auth(req)
 if not r:return err(401)
 d=await body(req); target=d.get('user_id')
 if target is None: return err(400)
 c=db();u=c.execute('SELECT * FROM users WHERE id=?',(target,)).fetchone()
 if not u:c.close();return err(404)
 a,b=sorted((r['id'],int(target)))
 tag=f'dm-{a}-{b}'
 x=c.execute('SELECT * FROM channels WHERE name=? AND is_dm=1',(tag,)).fetchone()
 if not x:
  xid=c.execute('INSERT INTO channels(workspace_id,name,is_dm,is_private) VALUES(NULL,?,1,1)',(tag,)).lastrowid
  c.execute('INSERT INTO cm VALUES(?,?),(?,?)',(xid,r['id'],xid,int(target)));c.commit()
 else:xid=x['id']
 c.close();return web.json_response({'channel_id':xid})
async def channels(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return err(404)
 m=wmember(c,w['id'],r['id'])
 if not m or m['role']=='guest':c.close();return err(403)
 d=await body(req); name=d.get('name',''); private=bool(d.get('is_private',False))
 if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or len(d.get('topic',''))>250:c.close();return err(400)
 if private and m['role'] not in ('owner','admin'):c.close();return err(403)
 if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone():c.close();return err(409)
 x=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(private),d.get('topic',''))).lastrowid
 c.execute('INSERT INTO cm VALUES(?,?)',(x,r['id']));c.commit();q=channel(c,x);c.close();return web.json_response({'channel':cjson(None,q)},status=201)
async def join(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 w=c.execute('SELECT * FROM workspaces WHERE id=?',(q['workspace_id'],)).fetchone();wm=wmember(c,w['id'],r['id'])
 if q['is_private'] or (w['join_mode']=='invite_only' and not wm) or (wm and wm['role']=='guest'):c.close();return err(403)
 c.execute('INSERT OR IGNORE INTO wm VALUES(?,?,?)',(w['id'],r['id'],'member'));c.execute('INSERT OR IGNORE INTO cm VALUES(?,?)',(q['id'],r['id']));c.commit();c.close();return web.json_response({'channel':cjson(None,q)})
async def read_state(req):
 r=auth(req)
 if not r:return err(401)
 c=db(); q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 if not member(c,q['id'],r['id']):c.close();return err(403)
 c.execute('INSERT OR IGNORE INTO read_state(user_id,channel_id) VALUES(?,?)',(r['id'],q['id']))
 st=c.execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(r['id'],q['id'])).fetchone()
 head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(q['id'],)).fetchone()[0]
 if req.method=='POST':
  d=await body(req); v=d.get('last_read_event_id')
  if not isinstance(v,int) or v<0:c.close();return err(400)
  v=min(v,head,max(st['last_read_event_id'],v))
  c.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(v,r['id'],q['id']));c.commit()
  st=c.execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(r['id'],q['id'])).fetchone()
 out={'channel_id':q['id'],'last_read_event_id':min(st['last_read_event_id'],head),'unread_count':max(0,head-min(st['last_read_event_id'],head)),'mention_count':0}
 c.close();return web.json_response({'read_state':out})
async def channel_members(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 w=wmember(c,q['workspace_id'],r['id'])
 if not w or (q['is_private'] and not member(c,q['id'],r['id'])):c.close();return err(403)
 z=c.execute('SELECT u.* FROM users u JOIN cm ON cm.user_id=u.id WHERE cm.channel_id=?',(q['id'],)).fetchall();c.close();return web.json_response({'members':[ujson(x) for x in z]})
async def messages(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 if not member(c,q['id'],r['id']):c.close();return err(403)
 if req.method=='POST':
  d=await body(req);text=d.get('body','')
  if not isinstance(text,str) or not text.strip():c.close();return err(400)
  if q['is_archived'] and not (text.startswith('/unarchive') or text.startswith('/archive')):c.close();return err(423)
  if text.startswith('/') and not text.startswith('//'):
   parts=text.split(' ',1);cmd=parts[0];arg=parts[1].strip() if len(parts)>1 else ''
   if cmd=='/shrug': text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
   elif cmd=='/me':
    if not arg:c.close();return err(400)
   elif cmd in ('/topic','/invite','/archive','/unarchive'):
    if not arg and cmd in ('/topic','/invite'):c.close();return err(400)
    if cmd=='/topic':
     if len(arg)>250:c.close();return err(400)
     c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,q['id']));c.commit();q=channel(c,q['id']);c.close();return web.json_response({'message':None,'channel':cjson(None,q)},status=201)
    if cmd=='/invite':
     un=arg[1:] if arg.startswith('@') else arg;u=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
     if not u:c.close();return err(404)
     c.execute('INSERT OR IGNORE INTO cm VALUES(?,?)',(q['id'],u['id']));c.commit();c.close();return web.json_response({'message':None,'invited_user':ujson(u)},status=201)
    actor=wmember(c,q['workspace_id'],r['id'])
    if not actor or actor['role']!='owner':c.close();return err(403)
    if cmd=='/archive': c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(q['id'],))
    else: c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(q['id'],))
    c.commit();q=channel(c,q['id']);c.close();return web.json_response({'message':None,'channel':cjson(None,q)},status=201)
   else:c.close();return err(400)
  if text.startswith('//'): text=text
  ids=d.get('file_ids',[])
  if not isinstance(ids,list):c.close();return err(400)
  for fid in ids:
   f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
   if not f or f['uploader_id']!=r['id'] or c.execute('SELECT 1 FROM message_files WHERE file_id=?',(fid,)).fetchone():c.close();return err(400)
  mentions=set()
  for uname in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',text):
   if uname in ('channel','here'): continue
   u=c.execute('SELECT id FROM users WHERE username=?',(uname,)).fetchone()
   if u and u['id']!=r['id'] and c.execute('SELECT 1 FROM cm WHERE channel_id=? AND user_id=?',(q['id'],u['id'])).fetchone(): mentions.add(u['id'])
  if '@channel' in text:
   mentions.update(x['user_id'] for x in c.execute('SELECT user_id FROM cm WHERE channel_id=? AND user_id!=?',(q['id'],r['id'])))
  for gh in re.findall(r'(?<![\\w@])@([A-Za-z0-9_-]+)',text):
   g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(q['workspace_id'],gh)).fetchone()
   if g:
    mentions.update(x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? AND user_id!=? AND user_id IN (SELECT user_id FROM cm WHERE channel_id=?)',(g['id'],r['id'],q['id'])))
  par=d.get('parent_id');t=now();cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(q['id'],r['id'],text,par,t));m=c.execute('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone()
  for fid in ids:c.execute('INSERT INTO message_files VALUES(?,?)',(m['id'],fid))
  event(c,q['id'],'message.reply' if par else 'message.created',{'message':msgjson(c,m)});c.commit();out=msgjson(c,m);c.close();return web.json_response({'message':out},status=201)
 raw=req.query.get('limit','50')
 try:lim=int(raw)
 except:c.close();return err(400)
 if lim<1 or lim>200:c.close();return err(400)
 cur=req.query.get('cursor'); before=None
 if cur:
  try: before=int(cur[2:]) if cur.startswith('m:') else (_ for _ in ()).throw(ValueError())
  except:c.close();return err(400)
 sql='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0';args=[q['id']]
 if before is not None:sql+=' AND id<?';args.append(before)
 sql+=' ORDER BY id DESC LIMIT ?';args.append(lim+1);z=c.execute(sql,args).fetchall();more=len(z)>lim;z=z[:lim];nxt='m:'+str(z[-1]['id']) if more else None;out=[msgjson(c,x) for x in z];c.close();return web.json_response({'messages':out,'next_cursor':nxt})
async def replies(req):
 r=auth(req);c=db();p=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
 if not r:return err(401)
 if not p:return err(404)
 if not member(c,p['channel_id'],r['id']):c.close();return err(403)
 z=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC',(p['id'],)).fetchall();c.close();return web.json_response({'replies':[msgjson(db(),x) for x in z],'next_cursor':None})
async def ws(req):
 r=auth(req)
 if not r:return err(401)
 w=web.WebSocketResponse();await w.prepare(req)
 subscribed={}
 c0=db(); last_global=c0.execute('SELECT COALESCE(MAX(id),0) FROM user_events').fetchone()[0]; c0.close()
 async def pump():
  nonlocal last_global
  while not w.closed:
   c=db()
   for ch,since in list(subscribed.items()):
    for e in c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,since)):
     payload=json.loads(e['payload']); await w.send_json({'type':e['kind'],'event_id':e['event_id'],'channel_id':ch,**payload});subscribed[ch]=e['event_id']
   for e in c.execute('SELECT * FROM user_events WHERE id>? ORDER BY id',(last_global,)):
    await w.send_json({'type':e['kind'],**json.loads(e['payload'])});last_global=e['id']
   c.close();await asyncio.sleep(.05)
 task=asyncio.create_task(pump())
 try:
  async for x in w:
   if x.type!=WSMsgType.TEXT: continue
   d=json.loads(x.data);ch=int(d.get('channel_id',0));c=db()
   if d.get('type') in ('subscribe','resume') and not member(c,ch,r['id']): await w.send_json({'type':'error','channel_id':ch});c.close();continue
   if d.get('type') in ('subscribe','resume'): c.execute('INSERT OR IGNORE INTO ws_presence VALUES(?,?)',(r['id'],ch)); c.commit()
   head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(ch,)).fetchone()[0]
   if d.get('type')=='resume':
    since=int(d.get('since_event_id',0))
    for e in c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,since)):
     payload=json.loads(e['payload'])
     await w.send_json({'type':e['kind'],'event_id':e['event_id'],'channel_id':ch,**payload})
    subscribed[ch]=head
    await w.send_json({'type':'resumed','channel_id':ch,'head_event_id':head})
   else:
    subscribed[ch]=head
    await w.send_json({'type':'subscribed','channel_id':ch,'head_event_id':head})
   c.close()
 finally:
  c=db(); c.execute('DELETE FROM ws_presence WHERE user_id=?',(r['id'],)); c.commit(); c.close(); task.cancel()
 return w
async def search(req):
 r=auth(req)
 if not r:return err(401)
 qtext=req.query.get('q','').lower()
 try: lim=int(req.query.get('limit','50'))
 except: return err(400)
 if lim<1 or lim>200:return err(400)
 c=db(); cur=req.query.get('cursor')
 try: before=int(cur[2:]) if cur else 10**18
 except: c.close();return err(400)
 ws=req.query.get('workspace_id')
 args=[r['id']]
 sql='SELECT m.* FROM messages m JOIN cm ON cm.channel_id=m.channel_id AND cm.user_id=? JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE ? AND m.id<?'
 args.append('%'+qtext+'%');args.append(before)
 if ws:
  try: int(ws)
  except: c.close();return err(400)
  sql+=' AND ch.workspace_id=?';args.append(int(ws))
 sql+=' ORDER BY m.id DESC LIMIT ?';args.append(lim+1)
 rows=c.execute(sql,args).fetchall();more=len(rows)>lim;rows=rows[:lim]
 out=[msgjson(c,x) for x in rows];nxt='s:'+str(rows[-1]['id']) if more and rows else None
 c.close();return web.json_response({'results':out,'next_cursor':nxt})
async def pin(req):
 r=auth(req); 
 if not r:return err(401)
 c=db();m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
 if not m:return err(404)
 if not member(c,m['channel_id'],r['id']):c.close();return err(403)
 if req.method=='POST':
  c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m['id'],r['id'],now()));c.commit()
  z=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone();c.close()
  return web.json_response({'pin':{'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}})
 c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],));c.commit();c.close();return web.json_response({'unpinned':True})
async def pins(req):
 r=auth(req)
 if not r:return err(401)
 c=db();q=channel(c,int(req.match_info['id']))
 if not q:return err(404)
 if not member(c,q['id'],r['id']):c.close();return err(403)
 rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.message_id IN (SELECT id FROM messages WHERE channel_id=?) ORDER BY p.pinned_at DESC',(q['id'],)).fetchall()
 out=[]
 for x in rows:
  out.append({'message':msgjson(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
 c.close();return web.json_response({'pins':out,'next_cursor':None})


async def invitations(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return err(404)
 m=wmember(c,w['id'],r['id'])
 if not m or m['role'] not in ('owner','admin'):c.close();return err(403)
 if req.method=='POST':
  d=await body(req);mu=d.get('max_uses',1)
  if not isinstance(mu,int) or mu<1:c.close();return err(400)
  target=d.get('invited_user_id')
  if d.get('invited_username'):
   z=c.execute('SELECT id FROM users WHERE username=?',(d['invited_username'],)).fetchone()
   if not z:c.close();return err(400)
   target=z['id']
  exp=None
  if 'expires_in_seconds' in d:
   if not isinstance(d['expires_in_seconds'],(int,float)) or d['expires_in_seconds']<=0:c.close();return err(400)
   import time;exp=str(time.time()+d['expires_in_seconds'])
  code=secrets.token_urlsafe(18)
  c.execute('INSERT INTO invitations(code,workspace_id,max_uses,expires_at,invited_user_id) VALUES(?,?,?,?,?)',(code,w['id'],mu,exp,target));c.commit()
  out={'code':code,'workspace_id':w['id'],'max_uses':mu,'uses':0,'expires_at':exp,'invited_user_id':target};c.close();return web.json_response({'invitation':out},status=201)
 import time
 rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?)",(w['id'],time.time())).fetchall()
 out=[{'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses'],'expires_at':x['expires_at'],'invited_user_id':x['invited_user_id']} for x in rows];c.close();return web.json_response({'invitations':out})
async def accept_inv(req):
 r=auth(req)
 if not r:return err(401)
 c=db();x=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
 if not x:return err(404)
 import time
 if x['revoked'] or x['uses']>=x['max_uses'] or (x['expires_at'] and float(x['expires_at'])<=time.time()):c.close();return err(404)
 if x['invited_user_id'] and x['invited_user_id']!=r['id']:c.close();return err(403)
 c.execute('INSERT OR IGNORE INTO wm VALUES(?,?,?)',(x['workspace_id'],r['id'],'member'))
 c.execute('UPDATE invitations SET uses=uses+1,revoked=CASE WHEN invited_user_id IS NOT NULL THEN 1 ELSE revoked END WHERE code=?',(x['code'],));c.commit();c.close();return web.json_response({'accepted':True})
async def revoke_inv(req):
 r=auth(req)
 if not r:return err(401)
 c=db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone();m=wmember(c,w['id'],r['id']) if w else None
 if not w:return err(404)
 if not m or m['role'] not in ('owner','admin'):c.close();return err(403)
 c.execute('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']));c.commit();c.close();return web.json_response({'deleted':True})

HTML=r"""<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>\n*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222;background:#f8f8f8}button{border:0;border-radius:4px;padding:9px 14px;cursor:pointer;color:#fff}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}input,select,textarea{padding:9px;border:1px solid #bbb;border-radius:4px}#app{min-height:100vh}.bar{background:#3f0f4f;color:white;padding:16px;font-size:20px}.layout{display:grid;grid-template-columns:240px 1fr;min-height:calc(100vh - 58px)}aside{background:#4a154b;color:#fff;padding:16px}.main{padding:22px;max-width:900px}.row{display:flex;gap:8px;align-items:center;margin:8px 0}.entry{padding:10px;border-radius:4px;cursor:pointer}.entry:hover,.active{background:#6b2c6d}.msg{padding:12px;border-bottom:1px solid #ddd;background:white}.muted{color:#777}.hidden{display:none}.modal{padding:22px;background:#fff;border:1px solid #ddd;border-radius:8px;max-width:480px;margin:50px auto}h2{margin-top:0}\n</style></head><body><div id="app">\n<div id="auth-modal" class="modal"><h2>Welcome to Huddle</h2><form data-testid="auth-form" id="auth-form" data-mode="login"><input name="username" placeholder="username" required><input name="password" type="password" placeholder="password" required><input name="display_name" placeholder="display name"><div class="row"><button id="auth-submit" data-testid="auth-submit" data-button-role="primary" class="primary">Sign in</button><button type="button" id="auth-toggle" data-testid="auth-toggle" class="secondary" data-button-role="secondary">Create account</button></div><div id="auth-error" data-testid="auth-error"></div></form></div>\n<div id="workspace-settings-modal" class="hidden"><input id="workspace-name-input" data-testid="workspace-name-input"><select id="workspace-join-mode" data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button><button id="workspace-settings-close" data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button></div>\n<div id="create-channel-modal" class="hidden"><form id="create-channel-form" data-testid="create-channel-form"><input name="name"><input id="create-channel-private" data-testid="create-channel-private" type="checkbox"><button id="create-channel-submit" data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button></form></div>\n<div id="channel-settings-modal" class="hidden"><h3 id="channel-settings-title" data-testid="channel-settings-title"></h3><input id="channel-topic-input" data-testid="channel-topic-input"><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save topic</button><button id="channel-settings-close" data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button></div>\n<div id="workspace" class="hidden"><header class="bar"><span id="workspace-header" data-testid="workspace-header">Huddle</span><button id="workspace-settings-btn" data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Settings</button><span id="current-user" data-testid="current-user"></span><button id="logout-btn" data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button></header><div class="layout"><aside><button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button><div id="channel-list" data-testid="channel-list"></div><div id="dms-list" data-testid="dms-list"></div><button id="empty-state-create-workspace" data-testid="empty-state-create-workspace" class="secondary" data-button-role="secondary">Create workspace</button><form id="workspace-create-form" data-testid="workspace-create-form" class="hidden"><input name="slug"><input name="name"></form><form id="join-workspace-form" data-testid="join-workspace-form" class="hidden"><input name="code"><button id="join-workspace-submit" data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join</button><span id="join-workspace-error" data-testid="join-workspace-error"></span></form></aside><main class="main"><div id="channel-title" data-testid="channel-title">Select a channel</div><div id="channel-topic" data-testid="channel-topic" class="muted"></div><button id="channel-settings-btn" data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Channel settings</button><div id="channel-members-list" data-testid="channel-members-list"></div><div id="message-list" data-testid="message-list"><div class="muted">No messages yet. Start the conversation.</div></div><form id="message-form" class="row"><input id="message-input" data-testid="message-input" name="body" placeholder="Write a message..." autocomplete="off"><button id="send-btn" data-testid="send-btn" data-button-role="primary" class="primary">Send</button></form><div id="thread-panel" data-testid="thread-panel" class="hidden"><button id="close-thread" data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button><input id="thread-input" data-testid="thread-input"><button id="thread-send" data-testid="thread-send" data-button-role="primary" class="primary">Reply</button></div></main></div></div>\n<div id="sidebar" data-testid="sidebar"></div><div id="create-channel-error" data-testid="create-channel-error"></div><form id="channel-add-member-form" data-testid="channel-add-member-form"><input id="channel-add-member-input" data-testid="channel-add-member-input"><button id="channel-add-member-submit" data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add member</button></form><button id="archive-channel-btn" data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button id="unarchive-channel-btn" data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button><button id="create-invitation-btn" data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><div id="settings-tab-members" data-testid="settings-tab-members"></div><div id="settings-tab-invitations" data-testid="settings-tab-invitations"></div><div id="settings-tab-general" data-testid="settings-tab-general"></div><div id="settings-pane-members" data-testid="settings-pane-members"></div><div id="settings-pane-invitations" data-testid="settings-pane-invitations"></div><div id="settings-pane-general" data-testid="settings-pane-general"></div><div id="invitations-list" data-testid="invitations-list"></div><form id="create-invitation-form" data-testid="create-invitation-form" class="hidden"><button id="create-invitation-submit" data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button></form>\n</div><script>\nlet token=localStorage.getItem(\'huddle.token\'), current=null, signup=false;\nconst $=x=>document.querySelector(x), api=async(u,o={})=>{o.headers={...(o.headers||{}),Authorization:\'Bearer \'+token,\'Content-Type\':\'application/json\'};return fetch(\'/api\'+u,o)};\nfunction show(x){$(\'#auth-modal\').classList.toggle(\'hidden\',!x);$(\'#workspace\').classList.toggle(\'hidden\',x)}\nasync function load(){let r=await api(\'/auth/me\');if(!r.ok){show(true);return}let me=(await r.json()).user;show(false);$(\'#current-user\').textContent=me.display_name||me.username;let w=await api(\'/workspaces\');let a=(await w.json()).workspaces||[];if(a[0]){let d=await api(\'/workspaces/\'+a[0].slug);let z=await d.json();$(\'#workspace-header\').textContent=z.workspace.name;$(\'#channel-list\').innerHTML=(z.channels||[]).map(c=>\'<div class="entry" data-testid="channel-entry" data-channel-id="\'+c.id+\'" data-channel-name="\'+c.name+\'" onclick="selectChannel(\'+c.id+\',\\\'\'+c.name+\'\\\')"># \'+c.name+\'</div>\').join(\'\');}}\nasync function selectChannel(id,name){current=id;$(\'#channel-title\').textContent=\'# \'+name;let r=await api(\'/channels/\'+id+\'/messages\');let z=await r.json();$(\'#message-list\').innerHTML=(z.messages||[]).map(m=>\'<div class="msg" data-testid="message"><b>\'+((m.author||{}).display_name||\'User\')+\'</b><div data-testid="message-body">\'+m.body+\'</div><button data-testid="open-thread-btn" class="secondary" data-button-role="secondary">Replies</button><button data-testid="reaction-button" class="secondary" data-button-role="secondary">😊</button></div>\').join(\'\')||\'<div class="muted">No messages yet. Start the conversation.</div>\'}\n$(\'#auth-toggle\').onclick=()=>{signup=!signup;$(\'#auth-submit\').textContent=signup?\'Sign up\':\'Sign in\'};;$('#auth-form').setAttribute('data-mode',signup?'register':'login')\n$(\'#auth-form\').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));let r=await fetch(\'/api/auth/\'+(signup?\'register\':\'login\'),{method:\'POST\',headers:{\'Content-Type\':\'application/json\'},body:JSON.stringify(d)});let z=await r.json();if(!r.ok){$(\'#auth-error\').textContent=z.error||\'Invalid input\';return}token=z.token;localStorage.setItem(\'huddle.token\',token);load()};\n$(\'#logout-btn\').onclick=()=>{localStorage.removeItem(\'huddle.token\');token=null;show(true)};$(\'#message-form\').onsubmit=async e=>{e.preventDefault();let body=$(\'#message-input\').value;if(!body.trim()||!current)return;await api(\'/channels/\'+current+\'/messages\',{method:\'POST\',body:JSON.stringify({body})});$(\'#message-input\').value=\'\';selectChannel(current,$(\'#channel-title\').textContent.replace(\'# \',\'\'))};\nload();\n</script></body></html>"""
HTML=HTML.replace(chr(92)+chr(110),chr(10)).replace(chr(92)+chr(92)+chr(39),chr(92)+chr(39)).replace(chr(92)+chr(39),chr(39))
async def index(req):
 return web.Response(text=HTML,content_type='text/html')
def make(node):
 a=web.Application(client_max_size=11*1024*1024);a['node']=node
 a.router.add_get('/api/health',health);a.router.add_route('*','/api/workspaces/{slug}/groups',groups);a.router.add_route('*','/api/workspaces/{slug}/groups/{handle}',groups);a.router.add_route('*','/api/files',files);a.router.add_route('*','/api/files/{id}',files);a.router.add_get('/api/files/{id}/download',files);a.router.add_get('/api/users/{id}',profile);a.router.add_patch('/api/users/me',profile);a.router.add_post('/api/dms',dms);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me)
 a.router.add_route('*','/api/workspaces',workspaces);a.router.add_get('/api/workspaces/{slug}/members',workspace_members);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',workspace_role);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership);a.router.add_post('/api/workspaces/{slug}/channels',channels);a.router.add_route('*','/api/workspaces/{slug}/invitations',invitations);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_inv);a.router.add_post('/api/invitations/{code}/accept',accept_inv);a.router.add_route('*','/api/workspaces/{slug}',workspace);a.router.add_patch('/api/channels/{id}',channel_update);a.router.add_post('/api/channels/{id}/leave',leave);a.router.add_post('/api/channels/{id}/archive',archive);a.router.add_post('/api/channels/{id}/unarchive',archive);a.router.add_post('/api/channels/{id}/join',join);a.router.add_get('/api/channels/{id}/members',channel_members);a.router.add_route('*','/api/channels/{id}/read',read_state);a.router.add_route('*','/api/channels/{id}/messages',messages);a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_route('*','/api/messages/{id}',message_change);a.router.add_post('/api/messages/{id}/reactions',reaction);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reaction);a.router.add_get('/api/search',search);a.router.add_post('/api/messages/{id}/pin',pin);a.router.add_delete('/api/messages/{id}/pin',pin);a.router.add_get('/api/channels/{id}/pins',pins);a.router.add_get('/api/ws',ws);a.router.add_get('/',index);return a
if __name__=='__main__':
 init()
 if sys.argv[1]=='node':web.run_app(make(int(sys.argv[2])),host='127.0.0.1',port=int(sys.argv[3]))
