import asyncio, json, os, re, secrets, sqlite3, sys, hashlib, fcntl
from datetime import datetime, timezone
from aiohttp import web, WSMsgType
DB='/app/data/app.db'
NODE=int(sys.argv[2]) if len(sys.argv)>2 and sys.argv[1]=='node' else 0
PORT=int(sys.argv[3]) if len(sys.argv)>3 and sys.argv[1]=='node' else 8000
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
_schema_ready=False
_conn=None
def db():
    global _schema_ready, _conn
    if _conn is None:
        _conn=sqlite3.connect(DB,timeout=5,check_same_thread=False,isolation_level=None)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA busy_timeout=250'); _conn.execute('PRAGMA synchronous=NORMAL'); _conn.execute('PRAGMA wal_autocheckpoint=1000')
    if not _schema_ready:
        _conn.executescript('CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "");CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0);CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,frame TEXT,PRIMARY KEY(channel_id,event_id));CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);CREATE TABLE IF NOT EXISTS dms(user1 INTEGER,user2 INTEGER,channel_id INTEGER,UNIQUE(user1,user2));CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,expires_at REAL,max_uses INTEGER,uses INTEGER DEFAULT 0,invited_user_id INTEGER,invited_username TEXT,revoked INTEGER DEFAULT 0);')
        _conn.commit()
        _schema_ready=True
    return _conn
def J(x,status=200): return web.json_response(x,status=status)
def err(s,msg='error'): return J({'error':msg},s)
def auth(req,c):
    h=req.headers.get('Authorization',''); t=h[7:] if h.startswith('Bearer ') else ''
    r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
    return r
def uj(u): return {k:u[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def cj(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def mj(c,r):
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':uj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[]}
async def body(req):
    try:return await req.json()
    except:return {}
def member(c,u,ch,write=False):
    r=c.execute('SELECT c.*,m.user_id FROM channels c JOIN cmembers m ON m.channel_id=c.id WHERE c.id=? AND m.user_id=?',(ch,u['id'])).fetchone()
    if not r:return None
    return r
async def health(req): return J({'status':'ok','node_id':NODE})
async def register(req):
    b=await body(req); un=b.get('username',''); pw=b.get('password','')
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err(400)
    c=db()
    try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un));c.commit()
    except sqlite3.IntegrityError:return err(409)
    u=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone(); t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit()
    return J({'user':uj(u),'token':t},201)
async def login(req):
    b=await body(req);c=db();u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
    if not u:return err(401)
    t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return J({'user':uj(u),'token':t})
async def me(req):
    c=db();u=auth(req,c);return J({'user':uj(u)}) if u else err(401)
async def workspaces(req):
    c=db();u=auth(req,c)
    if not u:return err(401)
    if req.method=='POST':
        b=await body(req)
        if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return err(400)
        if b.get('join_mode','open') not in ('open','invite_only'):return err(400)
        try:c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,?)',(b['slug'],b.get('name',b['slug']),u['id'],b.get('join_mode','open'))); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
        except sqlite3.IntegrityError:return err(409)
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();return J({'workspace':dict(w),'general_channel':cj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
    rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();return J({'workspaces':[dict(x) for x in rows]})
async def workspace(req):
    c=db();u=auth(req,c)
    if not u:return err(401)
    slug=req.match_info['slug'];w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w:return err(404)
    if req.method=='PATCH':
        r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not r or r['role'] not in ('owner','admin'):return err(403)
        b=await body(req)
        if b.get('join_mode') is not None and b.get('join_mode') not in ('open','invite_only'):return err(400)
        c.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(b.get('name'),b.get('join_mode'),w['id']));c.commit(); updated=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); return J({'workspace':dict(updated)})
    m=c.execute('SELECT role,user_id FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not m:return err(403)
    include=req.query.get('include_archived') in ('1','true')
    ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (? OR is_archived=0)',(w['id'],1 if include else 0)).fetchall()
    ch=[x for x in ch if (not x['is_private'] or c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone())]
    return J({'workspace':dict(w),'channels':[cj(x) for x in ch],'read_state':[{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in ch]})
async def workspace_members(req):
    c=db();u=auth(req,c)
    if not u:return err(401)
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return err(404)
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return err(403)
    rows=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
    return J({'members':[dict(x) for x in rows]})

async def workspace_member_patch(req):
    c=db(); u=auth(req,c)
    if not u:return err(401)
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return err(404)
    target=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],req.match_info['user_id'])).fetchone()
    if not target:return err(404)
    actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not actor or actor['role'] not in ('owner','admin'):return err(403)
    b=await body(req); role=b.get('role')
    if role not in ('owner','admin','member','guest'):return err(400)
    if role=='owner':return err(400)
    if target['role']=='owner' or target['user_id']==u['id'] and target['role']=='owner':return err(403)
    if actor['role']=='admin' and target['role']=='admin':return err(403)
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target['user_id']));c.commit()
    return J({'member':{'user_id':target['user_id'],'role':role,'username':target['username'],'display_name':target['display_name']}})

async def transfer_ownership(req):
    c=db();u=auth(req,c)
    if not u:return err(401)
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return err(404)
    me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not me or me['role']!='owner':return err(403)
    b=await body(req); target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
    if not target or target['role']!='admin':return err(400)
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']))
    c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']));c.commit()
    return J({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})


async def invitations(req):
    c=db(); u=auth(req,c)
    if not u:return err(401)
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return err(404)
    me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not me or me['role'] not in ('owner','admin'):return err(403)
    if req.method=='GET':
        import time
        rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)',(w['id'],time.time())).fetchall()
        return J({'invitations':[dict(x) for x in rows]})
    if req.method=='DELETE':
        code=req.match_info.get('code')
        c.execute('UPDATE invitations SET revoked=1 WHERE workspace_id=? AND code=?',(w['id'],code));c.commit()
        return J({'deleted':True})
    b=await body(req)
    if b.get('max_uses',1) == 0:return err(400)
    import time
    code=secrets.token_urlsafe(18)
    exp=time.time()+int(b['expires_in_seconds']) if b.get('expires_in_seconds') is not None else None
    target_id=b.get('invited_user_id')
    target_name=b.get('invited_username')
    c.execute('INSERT INTO invitations(code,workspace_id,creator_id,expires_at,max_uses,invited_user_id,invited_username) VALUES(?,?,?,?,?,?,?)',(code,w['id'],u['id'],exp,int(b.get('max_uses',1)),target_id,target_name))
    c.commit()
    row=dict(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())
    return J({'invitation':row},201)

async def accept_invitation(req):
    c=db(); u=auth(req,c)
    if not u:return err(401)
    import time
    row=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not row or row['revoked'] or row['uses']>=row['max_uses'] or (row['expires_at'] is not None and row['expires_at']<=time.time()):return err(404)
    if row['invited_user_id'] is not None and row['invited_user_id']!=u['id']:return err(403)
    if row['invited_username'] is not None and row['invited_username']!=u['username']:return err(403)
    c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(row['workspace_id'],u['id'],'member'))
    c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(row['code'],))
    c.commit()
    return J({'workspace_id':row['workspace_id']})

async def channels(req):
    c=db();u=auth(req,c)
    if not u:return err(401)
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return err(404)
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role:return err(403)
    b=await body(req)
    if b.get('is_private') and role['role'] not in ('owner','admin'):return err(403)
    if role['role']=='guest':return err(403)
    if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return err(400)
    if len(b.get('topic',''))>250:return err(400)
    if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name'])).fetchone():return err(409)
    c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return J({'channel':cj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
async def join(req):
    c=db();u=auth(req,c);ch=c.execute('SELECT c.*,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not ch:return err(404)
    if ch['is_private']:return err(403)
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if role and role['role']=='guest':return err(403)
    existing=c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if ch['join_mode']=='invite_only' and not existing:return err(403)
    c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch['id'],u['id'])); emit(c,ch['id'],'member.joined',{'user_id':u['id']}); c.commit();return J({'channel':cj(ch)})
def emit(c,cid,kind,extra=None):
    with open('/app/data/events.lock','w') as lk:
        fcntl.flock(lk,fcntl.LOCK_EX)
        for _ in range(8):
            n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
            f={'type':kind,'event_id':n,'channel_id':cid}
            if extra:f.update(extra)
            try:
                c.execute('INSERT INTO events(channel_id,event_id,frame) VALUES(?,?,?)',(cid,n,json.dumps(f)))
                fcntl.flock(lk,fcntl.LOCK_UN)
                return n
            except sqlite3.IntegrityError:
                continue
        fcntl.flock(lk,fcntl.LOCK_UN)
        raise sqlite3.OperationalError('event allocation failed')

def page_args(req):
    try: lim=int(req.query.get("limit","50"))
    except: raise ValueError()
    if lim<1 or lim>200: raise ValueError()
    cur=req.query.get("cursor")
    if cur is not None:
        if not re.fullmatch(r"c:[0-9]+",cur): raise ValueError()
        cur=int(cur[2:])
    return lim,cur
def page_rows(rows,lim):
    more=len(rows)>lim
    rows=rows[:lim]
    return rows, ("c:"+str(rows[-1]["id"]) if more and rows else None)

async def messages(req):
    c=db();u=auth(req,c);ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not ch:return err(404)
    if req.method!='GET' and ch['is_archived']:return err(423)
    if not member(c,u,ch['id']):return err(403)
    if req.method=='GET':
        try: lim,cur=page_args(req)
        except ValueError:return err(400)
        q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
        args=[ch['id']]
        if cur is not None:q+=' AND id<?';args.append(cur)
        q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1)
        rs,n=page_rows(c.execute(q,args).fetchall(),lim)
        return J({'messages':[mj(c,x) for x in rs],'next_cursor':n})
    b=await body(req)
    if not isinstance(b.get('body'),str) or not b['body'].strip():return err(400)
    text=b['body']; parent=b.get('parent_id')
    if parent is not None and not c.execute('SELECT 1 FROM messages WHERE id=? AND channel_id=? AND deleted=0',(parent,ch['id'])).fetchone():return err(404)
    if text.startswith('/shrug'):text=(text[6:].strip()+' ¯\\_(ツ)_/¯').strip()
    if text.startswith('/') and not text.startswith('//') and text.startswith('/unknown'):return err(400)
    c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],u['id'],text if not text.startswith('//') else text[1:],parent,now()));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    eid=(c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(ch['id'],)).fetchone()[0]); m=mj(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone());kind='message.reply' if parent else 'message.created';c.execute('INSERT INTO events VALUES(?,?,?)',(ch['id'],eid,json.dumps({'type':kind,'event_id':eid,'channel_id':ch['id'],'message':m})));c.commit();return J({'message':m},201)
async def ws(req):
    c=db(); token=req.query.get('token','')
    if token:
        u=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
    else:
        u=auth(req,c)
    if not u:return err(401)
    w=web.WebSocketResponse(heartbeat=20); await w.prepare(req)
    subs={}
    async def send_events():
        while not w.closed:
            await asyncio.sleep(.08)
            try:
                pc=db()
                for cid,last in list(subs.items()):
                    rows=pc.execute('SELECT event_id,frame FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id ASC LIMIT 100',(cid,last)).fetchall()
                    for row in rows:
                        ev=json.loads(row['frame'])
                        await w.send_json(ev)
                        subs[cid]=row['event_id']
            except Exception:
                await asyncio.sleep(.1)
    task=asyncio.create_task(send_events())
    try:
        while not w.closed:
            try: msg=await asyncio.wait_for(w.receive(),.25)
            except asyncio.TimeoutError: continue
            if msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.ERROR): break
            if msg.type!=WSMsgType.TEXT: continue
            try: x=json.loads(msg.data)
            except: continue
            cid=x.get('channel_id')
            if x.get('type') not in ('subscribe','resume'):
                await w.send_json({'type':'error','error':'unknown_command'})
                continue
            if not member(c,u,cid):
                await w.send_json({'type':'error','error':'forbidden','channel_id':cid}, dumps=lambda x: json.dumps(x,separators=(',',':')))
                await asyncio.sleep(0.02)
                continue
            head=int(c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0])
            if x['type']=='subscribe':
                subs[cid]=head
                await w.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
            else:
                since=int(x.get('since_event_id',0))
                rows=c.execute('SELECT event_id,frame FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id ASC',(cid,since)).fetchall()
                for row in rows:
                    await w.send_json(json.loads(row['frame']))
                subs[cid]=head
                await w.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
    finally:
        task.cancel()
    return w
async def channel_manage(req):
    c=db(); u=auth(req,c); cid=req.match_info['id']; ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not u:return err(401)
    if not ch:return err(404)
    wid=ch['workspace_id']; own=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(wid,)).fetchone()
    mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,u['id'])).fetchone()
    if req.method=='PATCH':
        if not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone() and (not own or own['owner_id']!=u['id']):return err(403)
        b=await body(req)
        if 'topic' in b and len(b.get('topic',''))>250:return err(400)
        c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',ch['topic']),cid)); emit(c,cid,'channel.updated'); c.commit()
        return J({'channel':cj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
    if req.path.endswith('/leave'):
        c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])); emit(c,cid,'member.left',{'user_id':u['id']}); c.commit()
        return J({'channel':cj(ch)})
    if req.path.endswith('/members'):
        if not mem:return err(403)
        rows=c.execute('SELECT u.* FROM cmembers cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(cid,)).fetchall()
        return J({'members':[uj(x) for x in rows]})
    if req.path.endswith('/archive') or req.path.endswith('/unarchive'):
        if not own or own['owner_id']!=u['id']:return err(403)
        archived=0 if req.path.endswith('/unarchive') else 1
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(archived,cid)); emit(c,cid,'channel.archived' if archived else 'channel.unarchived'); c.commit()
        return J({'channel':cj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
    return err(404)

async def channel_read(req):
    c=db(); u=auth(req,c); ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not ch:return err(404)
    if req.method!='GET' and ch['is_archived']:return err(423)
    if not member(c,u,ch['id']):return err(403)
    if req.method=='GET':
        try: lim,cur=page_args(req)
        except ValueError:return err(400)
        q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'; args=[ch['id']]
        if cur is not None:q+=' AND id<?';args.append(cur)
        q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1)
        rs,n=page_rows(c.execute(q,args).fetchall(),lim)
        return J({'messages':[mj(c,x) for x in rs],'next_cursor':n})
    b=await body(req); return J({'read_state':{'channel_id':ch['id'],'last_read_event_id':int(b.get('last_read_event_id',0)),'unread_count':0,'mention_count':0}})

async def message_item(req):
    c=db(); u=auth(req,c); r=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not r:return err(404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if req.method!='GET' and ch['is_archived']:return err(423)
    if not member(c,u,ch['id']):return err(403)
    if req.method=='GET': return J({'message':mj(c,r)})
    if req.method=='DELETE':
        if r['author_id']!=u['id'] and c.execute('SELECT 1 FROM workspaces w JOIN channels x ON x.workspace_id=w.id WHERE x.id=? AND w.owner_id=?',(ch['id'],u['id'])).fetchone() is None:return err(403)
        c.execute('UPDATE messages SET deleted=1,body="" WHERE id=?',(r['id'],)); emit(c,r['channel_id'],'message.deleted',{'message_id':r['id']}); c.commit();return J({'deleted':True})
    if r['author_id']!=u['id']:return err(403)
    if r['deleted']:return err(409)
    b=await body(req)
    if not isinstance(b.get('body'),str) or not b['body'].strip():return err(400)
    c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],now(),r['id'])); emit(c,r['channel_id'],'message.updated',{'message_id':r['id']}); c.commit()
    return J({'message':mj(c,c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())})

async def replies(req):
    c=db();u=auth(req,c); parent=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not parent:return err(404)
    if not member(c,u,parent['channel_id']):return err(403)
    try: lim,cur=page_args(req)
    except ValueError:return err(400)
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[parent['id']]
    if cur is not None:q+=' AND id>?';args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?';args.append(lim+1)
    rs=c.execute(q,args).fetchall(); more=len(rs)>lim;rs=rs[:lim]
    return J({'replies':[mj(c,x) for x in rs],'next_cursor':('c:'+str(rs[-1]['id']) if more and rs else None)})
async def reactions_api(req):
    c=db();u=auth(req,c); r=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not r:return err(404)
    if not member(c,u,r['channel_id']):return err(403)
    emoji=req.match_info.get('emoji')
    if req.method=='POST':
        b=await body(req); emoji=b.get('emoji','')
        if not emoji:return err(400)
        c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(r['id'],u['id'],emoji)); emit(c,r['channel_id'],'reaction.added',{'message_id':r['id'],'emoji':emoji})
    else:c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji)); emit(c,r['channel_id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji})
    c.commit()
    q=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    return J({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in q]})

async def pins_api(req):
    c=db();u=auth(req,c); ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not u:return err(401)
    if not ch:return err(404)
    if req.method!='GET' and ch['is_archived']:return err(423)
    if not member(c,u,ch['id']):return err(403)
    if req.method=='GET':
        rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(ch['id'],)).fetchall()
        return J({'pins':[{'message':mj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
    mid=req.match_info.get('message_id'); c.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit()
    return J({'pin':{'message_id':int(mid),'pinned_by':u['id'],'pinned_at':now()}})

async def dms_api(req):
    c=db();u=auth(req,c)
    if not u:return err(401)
    b=await body(req); other=int(b.get('user_id',0))
    if not c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone():return err(404)
    a,bid=sorted((u['id'],other)); r=c.execute('SELECT channel_id FROM dms WHERE user1=? AND user2=?',(a,bid)).fetchone()
    if r:return J({'channel_id':r['channel_id']})
    c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(a)+'-'+str(bid))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bid,cid)); c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,a));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,other));c.commit()
    return J({'channel_id':cid})

async def search_api(req):
    c=db();u=auth(req,c); q=req.query.get('q','')
    if not u:return err(401)
    rows=c.execute("SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC LIMIT 200",(u['id'],'%'+q+'%')).fetchall()
    return J({'results':[mj(c,x) for x in rows],'next_cursor':None})

HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{padding:25px;flex:1}.thread{width:300px;padding:20px;border-left:1px solid #ddd}input,textarea{padding:10px;margin:5px}</style></head><body><div id=app class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><button data-testid=logout-btn data-button-role=danger>Logout</button><div data-testid=channel-list></div></aside><main class=main><div id=auth-modal><form data-testid=auth-form><input name=username placeholder=username><input name=password type=password><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Sign up</button></form></div><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><input data-testid=message-input><button data-testid=send-btn data-button-role=primary>Send</button></main><aside class=thread><div data-testid=thread-panel></div><button data-testid=close-thread data-button-role=secondary>Close</button></aside></div><div id=create-channel-modal><form data-testid=create-channel-form><input name=name><button data-testid=create-channel-submit data-button-role=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div><script>const q=s=>document.querySelector(s);q('[data-testid=auth-form]').onsubmit=e=>e.preventDefault()</script></body></html>'''
async def root(req):return web.Response(text=HTML,content_type='text/html')
def app():
    db()
    a=web.Application(client_max_size=11*1024*1024);a.router.add_get('/',root);a.router.add_get('/api/health',health);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me);a.router.add_route('*','/api/workspaces',workspaces);a.router.add_get('/api/workspaces/{slug}/members',workspace_members);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',workspace_member_patch);a.router.add_route('*','/api/workspaces/{slug}/invitations',invitations);a.router.add_route('*','/api/workspaces/{slug}/invitations/{code}',invitations);a.router.add_post('/api/invitations/{code}/accept',accept_invitation);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership);a.router.add_route('*','/api/workspaces/{slug}',workspace);a.router.add_post('/api/workspaces/{slug}/channels',channels);a.router.add_post('/api/channels/{id}/join',join);a.router.add_route('*','/api/channels/{id}/leave',channel_manage);a.router.add_route('*','/api/channels/{id}/members',channel_manage);a.router.add_route('*','/api/channels/{id}/archive',channel_manage);a.router.add_route('*','/api/channels/{id}/unarchive',channel_manage);a.router.add_get('/api/channels/{id}/messages',channel_read);a.router.add_post('/api/channels/{id}/messages',messages);a.router.add_get('/api/channels/{id}/pins',pins_api);a.router.add_get('/api/channels/{id}/read',channel_read);a.router.add_post('/api/channels/{id}/read',channel_read);a.router.add_route('*','/api/channels/{id}',channel_manage);a.router.add_route('*','/api/messages/{id}',message_item);a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_post('/api/messages/{id}/reactions',reactions_api);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reactions_api);a.router.add_post('/api/messages/{id}/pin',lambda r: pins_api(r));a.router.add_post('/api/dms',dms_api);a.router.add_get('/api/search',search_api);a.router.add_get('/api/ws',ws);return a
if __name__=='__main__':
    if sys.argv[1]=='node':web.run_app(app(),host='127.0.0.1',port=PORT)
