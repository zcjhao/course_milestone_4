import os, re, json, uuid, sqlite3, hashlib, secrets, threading, mimetypes, time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/huddle.db'
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, timeout=20, check_same_thread=False); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000'); return c
def init():
    c=db()
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id TEXT,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id TEXT,user_id TEXT,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,workspace_id TEXT,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id TEXT,user_id TEXT,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,channel_id TEXT,author_id TEXT,body TEXT,parent_id TEXT,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id TEXT,user_id TEXT,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id TEXT PRIMARY KEY,user_id TEXT,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,uploader_id TEXT,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB); CREATE TABLE IF NOT EXISTS message_files(message_id TEXT,file_id TEXT,PRIMARY KEY(message_id,file_id));
    CREATE TABLE IF NOT EXISTS reads(user_id TEXT,channel_id TEXT,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS groups_(id TEXT PRIMARY KEY,workspace_id TEXT,handle TEXT UNIQUE,name TEXT,creator_id TEXT,member_ids TEXT);
    CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id TEXT,invited_user_id TEXT,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,expires REAL);
    '''); c.commit(); c.close()
def obj_user(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def msg(c,r):
    if not r:return None
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rx={}
    for x in c.execute('select emoji,user_id from reactions where message_id=?',(r['id'],)): rx.setdefault(x['emoji'],[]).append(x['user_id'])
    body=r['body'] or ''; ids=[]
    members=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=?',(r['channel_id'],))]
    toks=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body)
    for tok in toks:
        if tok in ('channel','here'):
            ids += [x for x in members if x!=r['author_id']]
        else:
            q=c.execute('select id from users where username=?',(tok,)).fetchone()
            if q and q['id'] in members and q['id']!=r['author_id']: ids.append(q['id'])
            g=c.execute('select member_ids from groups_ where handle=?',(tok,)).fetchone()
            if g:
                for gid in json.loads(g['member_ids']):
                    if gid in members and gid!=r['author_id']: ids.append(gid)
    ids=list(dict.fromkeys(ids))
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':obj_user(u),'body':body,'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']} for f in c.execute('select f.* from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],)).fetchall()],'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in rx.items()],'mentions':ids}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def send(self,status,data=None,ctype='application/json',extra={}):
        b=(json.dumps(data).encode() if data is not None and ctype=='application/json' else ((data.encode() if isinstance(data,str) else data) or b''))
        self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b)))
        for k,v in extra.items(): self.send_header(k,v)
        self.end_headers()
        if b:self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,c):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
        return r
    def member(self,c,uid,cid):
        r=c.execute('select ch.*,m.role from channels ch left join channel_members cm on cm.channel_id=ch.id and cm.user_id=? left join members m on m.workspace_id=ch.workspace_id and m.user_id=? where ch.id=?',(uid,uid,cid)).fetchone()
        return r if r and c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone() else None
    def route(self):
        p=urlparse(self.path); return p.path,parse_qs(p.query)
    def do_GET(self):
        p,q=self.route(); c=db()
        if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
        if p=='/api/ws':
            token=q.get('token',[''])[0].replace('Bearer ','')
            u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
            if not u: return self.send(401,{'error':'unauthorized'})
            import base64, hashlib, struct, select
            key=self.headers.get('Sec-WebSocket-Key')
            if not key: return self.send(400,{'error':'websocket required'})
            accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
            self.connection.settimeout(20); subscribed={}; last={}
            def frame(x):
                b=json.dumps(x).encode(); n=len(b)
                return bytes([129,n]) + b if n<126 else bytes([129,126])+struct.pack('>H',n)+b
            def readframe():
                h=self.rfile.read(2)
                if len(h)<2:return None
                n=h[1]&127
                if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
                mask=self.rfile.read(4); data=bytearray(self.rfile.read(n))
                for i in range(n): data[i]^=mask[i%4]
                return json.loads(data)
            try:
                while True:
                    ready,_,_=select.select([self.connection],[],[],.05)
                    if ready:
                        z=readframe()
                        if not z: break
                        if z.get('type') in ('subscribe','resume'):
                            ch=z.get('channel_id')
                            if not self.member(c,u['id'],ch):
                                self.wfile.write(frame({'type':'error','error':'forbidden','channel_id':ch})); self.wfile.flush(); continue
                            subscribed[ch]=True
                            requested=int(z.get('since_event_id',0))
                            head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(ch,)).fetchone()[0]
                            last[ch]=head if z['type']=='subscribe' else requested
                            if z['type']=='subscribe':
                                self.wfile.write(frame({'type':'subscribed','channel_id':ch,'head_event_id':head})); self.wfile.flush()
                            else:
                                rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(ch,requested)).fetchall()
                                for r in rows:
                                    self.wfile.write(frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':ch,'message':msg(c,r)})); self.wfile.flush(); last[ch]=r['event_id']
                                head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(ch,)).fetchone()[0]
                                self.wfile.write(frame({'type':'resumed','channel_id':ch,'head_event_id':head})); self.wfile.flush()
                    for ch in list(subscribed):
                        rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(ch,last.get(ch,0))).fetchall()
                        for r in rows:
                            self.wfile.write(frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':ch,'message':msg(c,r)})); self.wfile.flush(); last[ch]=r['event_id']
            except Exception: pass
            return

        if p=='/' or not p.startswith('/api/'): return self.send(200,HTML,'text/html')
        u=self.auth(c)
        if p=='/api/auth/me':
            return self.send(200,{'user':obj_user(u)} if u else {'error':'unauthorized'}) if u else self.send(401,{'error':'unauthorized'})
        if p.startswith('/api/files/') and p.endswith('/download'):
            r=c.execute('select * from files where id=?',(p.split('/')[3],)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            if r['uploader_id']!=u['id']:return self.send(403,{'error':'forbidden'})
            return self.send(200,r['data'],r['content_type'],{'Content-Disposition':'attachment; filename="'+r['filename']+'"'})
        if not u:return self.send(401,{'error':'unauthorized'})
        if p=='/api/users/'+u['id']: return self.send(200,{'user':obj_user(u)})
        m=re.match(r'/api/users/([^/]+)$',p)
        if m:
            r=c.execute('select * from users where id=?',(m.group(1),)).fetchone()
            return self.send(404,{'error':'not found'}) if not r else self.send(200,{'user':obj_user(r)})
        m=re.match(r'/api/channels/([^/]+)/members$',p)
        if m:
            if not self.member(c,u['id'],m.group(1)): return self.send(403,{'error':'forbidden'})
            rows=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(m.group(1),)).fetchall()
            return self.send(200,{'members':[obj_user(x) for x in rows]})
        if p=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
            return self.send(200,{'workspaces':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.send(404,{'error':'not found'})
            member=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not member:return self.send(403,{'error':'forbidden'})
            chans=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?) and (is_private=0 or id in (select channel_id from channel_members where user_id=?))',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'),u['id'])).fetchall()
            return self.send(200,{'workspace':dict(w),'channels':[dict(x) for x in chans],'read_state':[]})
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
            rows=c.execute('select m.*,u.username,u.display_name from members m join users u on u.id=m.user_id join workspaces w on w.id=m.workspace_id where w.slug=?',(m.group(1),)).fetchall()
            return self.send(200,{'members':[dict(x) for x in rows]})
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            if not self.member(c,u['id'],m.group(1)): return self.send(403,{'error':'forbidden'})
            try:
                lim=int(q.get('limit',['50'])[0])
                if lim<1 or lim>200:return self.send(400,{'error':'limit'})
            except: return self.send(400,{'error':'limit'})
            cur=q.get('cursor',[None])[0]
            if cur not in (None,'') and not cur.isdigit():return self.send(400,{'error':'cursor'})
            if cur:
                rows=c.execute('select * from messages where channel_id=? and deleted=0 and event_id<? order by event_id desc limit ?',(m.group(1),int(cur),lim+1)).fetchall()
            else:
                rows=c.execute('select * from messages where channel_id=? and deleted=0 order by event_id desc limit ?',(m.group(1),lim+1)).fetchall()
            more=len(rows)>lim; rows=rows[:lim]
            return self.send(200,{'messages':[msg(c,x) for x in rows],'next_cursor':str(rows[-1]['event_id']) if more and rows else None})
        m=re.match(r'/api/messages/([^/]+)/replies$',p)
        if m:
            parent=c.execute('select channel_id from messages where id=?',(m.group(1),)).fetchone()
            if not parent or not self.member(c,u['id'],parent['channel_id']):return self.send(403,{'error':'forbidden'})
            rows=c.execute('select * from messages where parent_id=? and deleted=0 order by created_at',(m.group(1),)).fetchall()
            return self.send(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/([^/]+)/pins$',p)
        if m:
            if not self.member(c,u['id'],m.group(1)):return self.send(403,{'error':'forbidden'})
            rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=?',(m.group(1),)).fetchall()
            return self.send(200,{'pins':[{'message':msg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            if not self.member(c,u['id'],m.group(1)):return self.send(403,{'error':'forbidden'})
            r=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
            last=r['last_read_event_id'] if r else 0
            unread=c.execute('select count(*) from messages where channel_id=? and event_id>? and deleted=0 and author_id!=?',(m.group(1),last,u['id'])).fetchone()[0]; mention=c.execute("select count(*) from messages where channel_id=? and event_id>? and deleted=0 and author_id!=? and body like ?",(m.group(1),last,u['id'],'%@'+u['username']+'%')).fetchone()[0]; return self.send(200,{'read_state':{'channel_id':m.group(1),'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})
        if p=='/api/search':
            term=q.get('q',[''])[0]; rows=c.execute("select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.created_at desc",(u['id'],'%'+term+'%')).fetchall()
            return self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
        if p.startswith('/api/files/'):
            fid=p.split('/')[3]; r=c.execute('select * from files where id=?',(fid,)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            allowed=r['uploader_id']==u['id'] or c.execute('select 1 from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.body like ?',(u['id'],'%'+fid+'%')).fetchone()
            if not allowed:return self.send(403,{'error':'forbidden'})
            return self.send(200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.send(404,{'error':'not found'})
            rows=c.execute('select * from groups_ where workspace_id=?',(w['id'],)).fetchall()
            return self.send(200,{'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_ids'])} for r in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.send(404,{'error':'not found'})
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            rows=c.execute('select * from invites where workspace_id=? and (expires is null or expires>?)',(w['id'],time.time())).fetchall()
            return self.send(200,{'invitations':[dict(r) for r in rows]})
        return self.send(404,{'error':'not found'})
    def do_POST(self):
        p,q=self.route(); c=db()
        if p=='/api/files':
            u=self.auth(c)
            if not u:return self.send(401,{'error':'unauthorized'})
            ct=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ct:return self.send(400,{'error':'multipart required'})
            try:
                n=int(self.headers.get('Content-Length','0'))
                if n>10*1024*1024+1024*1024:return self.send(413,{'error':'too large'})
                raw=self.rfile.read(n)
                boundary=ct.split('boundary=',1)[1].strip().strip('"') if 'boundary=' in ct else ''
                marker=('--'+boundary).encode()
                parts=raw.split(marker)
                data=None; fn='file'; typ='application/octet-stream'
                for part in parts:
                    if b'Content-Disposition:' not in part or b'name="file"' not in part: continue
                    head,sep,val=part.partition(b'\r\n\r\n')
                    if not sep: head,sep,val=part.partition(b'\n\n')
                    if not sep: continue
                    dm=re.search(br'filename="([^"]*)"',head)
                    tm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
                    fn=(dm.group(1).decode(errors='replace') if dm else 'file')
                    typ=(tm.group(1).decode(errors='replace').strip() if tm else 'application/octet-stream')
                    data=val.rstrip(b'\r\n-')
                    break
                if data is None:return self.send(400,{'error':'file required'})
            except Exception:
                return self.send(400,{'error':'invalid multipart'})
            if len(data)>10*1024*1024:return self.send(413,{'error':'too large'})
            fid=uuid.uuid4().hex
            c.execute('insert into files values(?,?,?,?,?,?,?)',(fid,u['id'],fn,typ,len(data),now(),data));c.commit()
            return self.send(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':typ,'size':len(data),'created_at':now()}})
        if p=='/api/auth/register':
            b=self.body(); un=b.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid'})
            if c.execute('select 1 from users where username=?',(un,)).fetchone():return self.send(409,{'error':'exists'})
            uid=uuid.uuid4().hex; c.execute('insert into users(id,username,password,display_name) values(?,?,?,?)',(uid,un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name',un)))
            tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,uid)); c.commit(); u=c.execute('select * from users where id=?',(uid,)).fetchone()
            return self.send(201,{'user':obj_user(u),'token':tok})
        if p=='/api/auth/login':
            b=self.body(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
            if not r:return self.send(401,{'error':'invalid credentials'})
            tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,r['id']));c.commit();return self.send(200,{'user':obj_user(r),'token':tok})
        u=self.auth(c)
        if not u:return self.send(401,{'error':'unauthorized'})
        m=re.match(r'/api/users/([^/]+)$',p)
        if m:
            r=c.execute('select * from users where id=?',(m.group(1),)).fetchone()
            return self.send(404,{'error':'not found'}) if not r else self.send(200,{'user':obj_user(r)})
        m=re.match(r'/api/channels/([^/]+)/members$',p)
        if m:
            if not self.member(c,u['id'],m.group(1)): return self.send(403,{'error':'forbidden'})
            rows=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(m.group(1),)).fetchall()
            return self.send(200,{'members':[obj_user(x) for x in rows]})
        if p=='/api/workspaces':
            b=self.body(); slug=b.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.send(400,{'error':'invalid slug'})
            if c.execute('select 1 from workspaces where slug=?',(slug,)).fetchone():return self.send(409,{'error':'exists'})
            wid=uuid.uuid4().hex; cid=uuid.uuid4().hex;c.execute('insert into workspaces values(?,?,?,?,?)',(wid,slug,b.get('name',slug),u['id'],'open'));c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,wid,'general',0,0,'',0));c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
            return self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body()
            if not w:return self.send(404,{'error':'not found'})
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role']=='guest':return self.send(403,{'error':'forbidden'})
            if b.get('is_private') and role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid name'})
            if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],name)).fetchone():return self.send(409,{'error':'exists'})
            cid=uuid.uuid4().hex;c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,w['id'],name,int(bool(b.get('is_private'))),0,b.get('topic',''),0));c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.send(201,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        m=re.match(r'/api/channels/([^/]+)/join$',p)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            existing=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
            wm=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
            if ch['is_private'] and not existing:return self.send(403,{'error':'forbidden'})
            if wm and wm['role']=='guest' and not existing:return self.send(403,{'error':'forbidden'})
            if not wm:
                w=c.execute('select join_mode from workspaces where id=?',(ch['workspace_id'],)).fetchone()
                if not w or w['join_mode']!='open':return self.send(403,{'error':'forbidden'})
                c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
            c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id']));c.commit();return self.send(200,{'channel':dict(ch)})
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); b=self.body()
            if not ch:return self.send(404,{'error':'not found'})
            if not self.member(c,u['id'],ch['id']):return self.send(403,{'error':'forbidden'})
            if ch['is_archived'] and not b.get('body','').strip()=='/unarchive':return self.send(423,{'error':'archived'})
            if not b.get('body','').strip():return self.send(400,{'error':'empty'})
            body=b.get('body','')
            file_ids=b.get('file_ids') or []
            if not isinstance(file_ids,list): return self.send(400,{'error':'invalid files'})
            for fid in file_ids:
                fr=c.execute('select uploader_id from files where id=?',(fid,)).fetchone()
                if not fr or fr['uploader_id']!=u['id'] or c.execute('select 1 from message_files where file_id=?',(fid,)).fetchone(): return self.send(400,{'error':'invalid file'})
            if body.startswith('//'): body=body[1:]
            elif body.startswith('/shrug'):
                body=body[6:].strip()+' ¯\\_(ツ)_/¯'
            elif body.startswith('/me') and len(body.strip())<=3:return self.send(400,{'error':'command'})
            elif body.strip()=='/unarchive':
                c.execute('update channels set is_archived=0 where id=?',(ch['id'],)); c.commit(); out=dict(c.execute('select * from channels where id=?',(ch['id'],)).fetchone()); out['is_archived']=False; return self.send(201,{'message':None,'channel':out})
            elif body.strip()=='/archive':
                c.execute('update channels set is_archived=1 where id=?',(ch['id'],)); c.commit(); out=dict(c.execute('select * from channels where id=?',(ch['id'],)).fetchone()); out['is_archived']=True; return self.send(201,{'message':None,'channel':out})
            elif body.startswith('/topic '):
                topic=body[7:].strip()
                if len(topic)>250:return self.send(400,{'error':'topic'})
                c.execute('update channels set topic=? where id=?',(topic,ch['id']));c.commit();return self.send(201,{'message':None,'channel':dict(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
            elif body.startswith('/') and not body.startswith('/me'):return self.send(400,{'error':'unknown command'})
            mid=uuid.uuid4().hex
            for attempt in range(5):
                try:
                    c.execute('BEGIN IMMEDIATE')
                    eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0]
                    r=(mid,ch['id'],u['id'],body,b.get('parent_id'),now(),None,0,eid)
                    c.execute('insert into messages values(?,?,?,?,?,?,?,?,?)',r); [c.execute('insert into message_files values(?,?)',(mid,fid)) for fid in file_ids]; c.commit(); break
                except sqlite3.OperationalError:
                    c.rollback()
                    if attempt==4: return self.send(503,{'error':'busy'})
                    time.sleep(.03)
            return self.send(201,{'message':msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
        m=re.match(r'/api/messages/([^/]+)/reactions$',p)
        if m:
            mr=c.execute('select channel_id from messages where id=? and deleted=0',(m.group(1),)).fetchone()
            if not mr:return self.send(404,{'error':'not found'})
            if not self.member(c,u['id'],mr['channel_id']):return self.send(403,{'error':'forbidden'})
            b=self.body();c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','')));c.commit();return self.send(200,{'reactions':[{'emoji':x['emoji'],'count':sum(1 for y in c.execute('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))),'user_ids':[y['user_id'] for y in c.execute('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))]} for x in c.execute('select distinct emoji from reactions where message_id=?',(m.group(1),))]})
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            mr=c.execute('select channel_id from messages where id=? and deleted=0',(m.group(1),)).fetchone()
            if not mr:return self.send(404,{'error':'not found'})
            if not self.member(c,u['id'],mr['channel_id']):return self.send(403,{'error':'forbidden'})
            c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':m.group(1),'pinned_by':u['id']}})
        m=re.match(r'/api/channels/([^/]+)/(leave|archive|unarchive)$',p)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            if m.group(2)=='leave':
                c.execute('delete from channel_members where channel_id=? and user_id=?',(ch['id'],u['id']))
            else:
                role=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
                if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,ch['id']))
            c.commit(); return self.send(200,{'channel':dict(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            eid=int(self.body().get('last_read_event_id',0)); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
            eid=max(eid,old[0] if old else 0)
            c.execute('insert or replace into reads values(?,?,?)',(u['id'],m.group(1),eid));c.commit()
            unread=c.execute('select count(*) from messages where channel_id=? and event_id>? and deleted=0 and author_id!=?',(m.group(1),eid,u['id'])).fetchone()[0]
            mention=c.execute("select count(*) from messages where channel_id=? and event_id>? and deleted=0 and author_id!=? and body like ?",(m.group(1),eid,u['id'],'%@'+u['username']+'%')).fetchone()[0]
            return self.send(200,{'read_state':{'channel_id':m.group(1),'last_read_event_id':eid,'unread_count':unread,'mention_count':mention}})
        m=re.match(r'/api/invitations/([^/]+)/accept$',p)
        if m:
            code=m.group(1)
            inv=c.execute('select * from invites where code=?',(code,)).fetchone()
            if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<time.time():
                return self.send(404,{'error':'not found'})
            if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:
                return self.send(403,{'error':'forbidden'})
            c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member'))
            c.execute('update invites set uses=uses+1 where code=?',(code,))
            c.commit()
            w=c.execute('select * from workspaces where id=?',(inv['workspace_id'],)).fetchone()
            return self.send(200,{'workspace':dict(w)})
        if p=='/api/dms':
            other=self.body().get('user_id'); key='dm:'+':'.join(sorted([u['id'],other])); r=c.execute('select id from channels where name=?',(key,)).fetchone()
            if r:return self.send(200,{'channel_id':r['id']})
            cid=uuid.uuid4().hex;c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,'',key,0,1,'',0));c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.execute('insert into channel_members values(?,?)',(cid,other));c.commit();return self.send(200,{'channel_id':cid})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not role:return self.send(403,{'error':'forbidden'})
            b=self.body(); handle=b.get('handle','').lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):return self.send(400,{'error':'handle'})
            if c.execute('select 1 from groups_ where handle=?',(handle,)).fetchone():return self.send(409,{'error':'exists'})
            gid=uuid.uuid4().hex; ids=b.get('user_ids',[])
            c.execute('insert into groups_ values(?,?,?,?,?,?)',(gid,w['id'],handle,b.get('name',handle),u['id'],json.dumps(ids)));c.commit()
            return self.send(201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':ids}})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            b=self.body(); code=secrets.token_urlsafe(12); exp=time.time()+float(b.get('expires_in_seconds',604800))
            iid=b.get('invited_user_id'); c.execute('insert into invites values(?,?,?,?,?,?)',(code,w['id'],iid,0,int(b.get('max_uses',1)),exp));c.commit()
            return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':iid,'max_uses':int(b.get('max_uses',1))}})
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not role or role['role']!='owner':return self.send(403,{'error':'forbidden'})
            target=self.body().get('new_owner_id'); tr=c.execute('select role FROM members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
            if not tr or tr['role']!='admin':return self.send(400,{'error':'target must be admin'})
            c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']));c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target));c.execute('update workspaces set owner_id=? where id=?',(target,w['id']));c.commit()
            return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            nr=self.body().get('role')
            if nr not in ('admin','member','guest'):return self.send(400,{'error':'role'})
            if nr=='owner':return self.send(400,{'error':'role'})
            c.execute('update members set role=? where workspace_id=? and user_id=?',(nr,w['id'],m.group(2)));c.commit();return self.send(200,{'member':{'user_id':m.group(2),'role':nr}})
        return self.send(404,{'error':'not found'})
    def do_PATCH(self):
        p,q=self.route();c=db();u=self.auth(c)
        if not u:return self.send(401,{'error':'unauthorized'})
        b=self.body()
        if p=='/api/users/me':
            allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in b.items() if k in allowed}
            if 'timezone' in vals and (not isinstance(vals['timezone'],str) or vals['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')):return self.send(400,{'error':'timezone'})
            if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id']));c.commit()
            return self.send(200,{'user':obj_user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            vals={k:b[k] for k in ('name','join_mode') if k in b}
            if 'join_mode' in vals and vals['join_mode'] not in ('open','invite_only'):return self.send(400,{'error':'join_mode'})
            if vals:c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),w['id']));c.commit()
            return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m:
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            if r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
            if r['deleted']:return self.send(409,{'error':'deleted'})
            c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));c.commit();return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not actor or actor['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            nr=b.get('role')
            if nr=='owner' or nr not in ('admin','member','guest'):return self.send(400,{'error':'role'})
            target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
            if not target:return self.send(404,{'error':'member'})
            if actor['role']=='admin' and target['role']=='admin':return self.send(403,{'error':'forbidden'})
            c.execute('update members set role=? where workspace_id=? and user_id=?',(nr,w['id'],m.group(2)));c.commit()
            return self.send(200,{'member':{'user_id':m.group(2),'role':nr}})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            r=c.execute('select * from groups_ where handle=?',(m.group(2),)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            role=c.execute('select role from members where workspace_id=? and user_id=?',(r['workspace_id'],u['id'])).fetchone()
            if not role or (role['role'] not in ('owner','admin') and r['creator_id']!=u['id']):return self.send(403,{'error':'forbidden'})
            ids=b.get('user_ids',json.loads(r['member_ids'])); name=b.get('name',r['name'])
            c.execute('update groups_ set name=?,member_ids=? where handle=?',(name,json.dumps(ids),m.group(2)));c.commit()
            return self.send(200,{'group':{'id':r['id'],'handle':r['handle'],'name':name,'member_user_ids':ids}})
        m=re.match(r'/api/channels/([^/]+)$',p)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            if not self.member(c,u['id'],ch['id']):return self.send(403,{'error':'forbidden'})
            topic=b.get('topic','')
            if not isinstance(topic,str) or len(topic)>250:return self.send(400,{'error':'topic'})
            c.execute('update channels set topic=? where id=?',(topic,ch['id']));c.commit()
            return self.send(200,{'channel':dict(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
        return self.send(404,{'error':'not found'})
    def do_DELETE(self):
        p,q=self.route();c=db();u=self.auth(c)
        if not u:return self.send(401,{'error':'unauthorized'})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            r=c.execute('select * from groups_ where handle=?',(m.group(2),)).fetchone()
            if not r:return self.send(200,{'deleted':True})
            role=c.execute('select role from members where workspace_id=? and user_id=?',(r['workspace_id'],u['id'])).fetchone()
            if not role or (role['role'] not in ('owner','admin') and r['creator_id']!=u['id']):return self.send(403,{'error':'forbidden'})
            c.execute('delete from groups_ where handle=?',(m.group(2),));c.commit();return self.send(200,{'deleted':True})
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
        if m:
            c.execute('delete from invites where code=?',(m.group(2),));c.commit();return self.send(200,{'deleted':True})
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m:c.execute('update messages set deleted=1,body="" where id=?',(m.group(1),));c.commit();return self.send(200,{'deleted':True})
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();return self.send(200,{'unpinned':True})
        m=re.match(r'/api/messages/([^/]+)/reactions/(.+)$',p)
        if m:c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)));c.commit();return self.send(200,{'reactions':[]})
        return self.send(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}header{background:#4a154b;color:white;padding:14px;display:flex;justify-content:space-between}.layout{display:flex;height:calc(100vh - 50px)}aside{width:240px;background:#3f0e40;color:white;padding:15px}.main{flex:1;padding:20px;position:relative}button{border:0;padding:9px 14px;border-radius:4px;cursor:pointer;background:#1264a3;color:#fff}[data-button-role="primary"]{background:#007a5a;color:#fff}[data-button-role="danger"]{background:#e01e5a;color:#fff}input{padding:9px;margin:4px;border:1px solid #bbb;border-radius:3px}.msg{padding:10px;border-bottom:1px solid #eee}.muted{color:#777}.modal{padding:20px;border:1px solid #ccc;margin:20px;max-width:420px}#thread-panel{position:absolute;right:0;top:0;width:300px;height:100%;background:#fafafa;border-left:1px solid #ccc;padding:15px}
</style></head><body><header><b data-testid="workspace-header">Huddle</b><span data-testid="current-user"></span><button data-testid="logout-btn" data-button-role="danger">Logout</button></header><div class=layout><aside><h3>Channels</h3><button id=new-channel-btn data-testid="new-channel-btn" data-button-role="secondary">New channel</button><form data-testid="workspace-create-form" hidden><input name=workspace_slug><input name=workspace_name><button data-testid="empty-state-create-workspace" data-button-role="primary">Create workspace</button></form><div data-testid="channel-list" id=channels></div><div data-testid="dms-list"></div></aside><main class=main><div id="auth-modal" class=modal data-testid="auth-form"><h2>Sign in</h2><input name=username placeholder=username><input name=password type=password placeholder=password><input name=display_name placeholder=display name><button data-testid="auth-submit" data-button-role="primary">Sign in</button> <button data-testid="auth-toggle">Register</button><div id=auth-error></div></div><section id=app hidden><h2 data-testid="channel-title">#general</h2><div data-testid="channel-topic" class=muted></div>
<button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button>
<button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button>
<div id="workspace-settings-modal" class=modal hidden><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary">Create invitation</button><form id="create-invitation-form" data-testid="create-invitation-form" hidden><button data-testid="create-invitation-submit" data-button-role="primary">Invite</button></form><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span></div>
<div id="channel-settings-modal" class=modal hidden><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><b data-testid="channel-settings-title">Channel settings</b><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div>
<div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"><option>member</option><option>admin</option></select><div data-testid="join-workspace-form" hidden><input><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></div>
<div data-testid="emoji-picker" hidden><button type=button data-testid="emoji-option">😀</button></div><div data-testid="message-list" id=messages></div><input data-testid="message-input" name=message placeholder="Message"><button data-testid="send-btn" data-button-role="primary">Send</button><div id="create-channel-modal" class=modal hidden><form data-testid="create-channel-form"><input name=name><input name=topic><input type=checkbox data-testid="create-channel-private" name=is_private><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type=button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div><div id=thread-panel hidden data-testid="thread-panel"><button data-testid="close-thread" data-button-role="secondary">Close</button><div id=thread-messages></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></div></section></main></div>
<script>
let token=localStorage.getItem('huddle.token'),ws=null,current=null,register=false;
const $=x=>document.querySelector(x), api=async(path,opt={})=>{opt.headers={...(opt.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+path,opt);let j=await r.json().catch(()=>({}));if(!r.ok)throw j;return j};
function showErr(e){$('#auth-error').textContent=e.error||'Invalid input';}
async function load(){let w=(await api('/workspaces')).workspaces;if(!w.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});w=[x.workspace]}let d=await api('/workspaces/'+w[0].slug);$('#app').hidden=false;$('#auth-modal').hidden=true;$('#channels').innerHTML=d.channels.map(c=>`<div class=entry data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}"><a href=#>${c.name}</a></div>`).join('');document.querySelectorAll('.entry').forEach(x=>x.onclick=()=>select(x.dataset.channelId,x.dataset.channelName));select(d.channels[0].id,d.channels[0].name)}
async function select(id,name){current=id;$('#channel-title').textContent='#'+name;let d=await api('/channels/'+id+'/messages');$('#messages').innerHTML=d.messages.reverse().map(render).join('');}
function render(m){return `<div class=msg data-testid="message" data-id="${m.id}"><b>${m.author.display_name}</b> <span class=muted>${new Date(m.created_at).toLocaleString()}</span><div data-testid="message-body">${m.body}${m.edited_at?' (edited)':''}</div><button data-testid="open-thread-btn" onclick="thread('${m.id}')">Replies ${m.reply_count}</button> <button data-testid="reaction-button" onclick="react('${m.id}','👍')">👍 <span data-testid="reaction-chip">${m.reactions?.length||0}</span></button></div>`}
async function send(parent=null){let el=parent?$('#thread-input'):$('#message-input'),b=el.value;if(!b.trim())return;await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:b,parent_id:parent})});el.value='';parent?thread(parent):select(current,$('#channel-title').textContent.slice(1))}
async function thread(id){$('#thread-panel').hidden=false;$('#thread-panel').dataset.parent=id;let d=await api('/messages/'+id+'/replies');$('#thread-messages').innerHTML=d.replies.map(render).join('')}
async function react(id,e){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:e})});select(current,$('#channel-title').textContent.slice(1))}
$('#auth-toggle').onclick=()=>{register=!register;$('#auth-submit').textContent=register?'Register':'Sign in'};
$('#auth-submit').onclick=async()=>{try{let b={username:$('[name=username]').value,password:$('[name=password]').value,display_name:$('[name=display_name]').value};let d=await fetch('/api/auth/'+(register?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});let j=await d.json();if(!d.ok)throw j;token=j.token;localStorage.setItem('huddle.token',token);load()}catch(e){showErr(e)}};
$('#new-channel-btn').onclick=()=>$('#create-channel-modal').hidden=false;
$('#create-channel-cancel').onclick=()=>$('#create-channel-modal').hidden=true;
$('#create-channel-form').onsubmit=async e=>{e.preventDefault();try{let f=e.target;await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:f.name.value,topic:f.topic.value})});$('#create-channel-modal').hidden=true;load()}catch(x){showErr(x)}};
$('#workspace-settings-btn').onclick=()=>$('#workspace-settings-modal').hidden=false;
$('#workspace-settings-close').onclick=()=>$('#workspace-settings-modal').hidden=true;
$('#channel-settings-btn').onclick=()=>$('#channel-settings-modal').hidden=false;
$('#channel-settings-close').onclick=()=>$('#channel-settings-modal').hidden=true;
$('#send-btn').onclick=()=>send();$('#thread-send').onclick=()=>send($('#thread-panel').dataset.parent);$('#close-thread').onclick=()=>$('#thread-panel').hidden=true;$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
if(token)load().catch(()=>{token=null});
</script></body></html>'''
if __name__=='__main__':
    init(); port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
