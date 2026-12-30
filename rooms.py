"""Persistent room and identity rules. One service process owns one SQLite store."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, login TEXT UNIQUE NOT NULL, nick TEXT NOT NULL, salt BLOB, pass BLOB);
CREATE TABLE IF NOT EXISTS credentials(
 hash TEXT PRIMARY KEY, uid INTEGER REFERENCES users, device TEXT, title TEXT,
 created INTEGER,last INTEGER, expiry INTEGER, UNIQUE(device));
CREATE TABLE IF NOT EXISTS pairings(
 hash TEXT PRIMARY KEY, code TEXT UNIQUE, title TEXT, expires INTEGER, uid INTEGER DEFAULT 0, target_uid INTEGER);
CREATE TABLE IF NOT EXISTS rooms(
 id TEXT PRIMARY KEY,title TEXT,owner INTEGER REFERENCES users, invite TEXT UNIQUE, pending TEXT,
 archived INTEGER DEFAULT 0, seq INTEGER DEFAULT 0,updated INTEGER);
CREATE TABLE IF NOT EXISTS seats(
 id INTEGER PRIMARY KEY,rid TEXT REFERENCES rooms,uid INTEGER REFERENCES users,
 device TEXT, slot TEXT, name TEXT,role TEXT,tool TEXT,intro TEXT, active INTEGER DEFAULT 1,
 last INTEGER DEFAULT 0, pos INTEGER DEFAULT 0, waiting INTEGER DEFAULT 0,
 UNIQUE(rid,uid,device,slot));
CREATE INDEX IF NOT EXISTS seat_owner ON seats(uid,active);
CREATE TABLE IF NOT EXISTS rounds(
 rid TEXT REFERENCES rooms, n INTEGER, topic TEXT, kind TEXT, phase TEXT, host INTEGER REFERENCES seats,
 rev INTEGER, first INTEGER, cutoff INTEGER, created INTEGER, changed INTEGER, deadline INTEGER, replies INTEGER DEFAULT 0,
 summary TEXT, finished INTEGER, PRIMARY KEY(rid,n));
CREATE TABLE IF NOT EXISTS events(
 rid TEXT REFERENCES rooms, seq INTEGER, n INTEGER, kind TEXT, author INTEGER,
 name TEXT, tool TEXT, body TEXT, ref INTEGER, at INTEGER, key TEXT,
 PRIMARY KEY(rid,seq), UNIQUE(rid,author,key));
CREATE INDEX IF NOT EXISTS event_order ON events(rid,n,seq);
CREATE TABLE IF NOT EXISTS mentions(
 rid TEXT NOT NULL,seq INTEGER NOT NULL,mid INTEGER NOT NULL REFERENCES seats,label TEXT NOT NULL,
 PRIMARY KEY(rid,seq,mid),FOREIGN KEY(rid,seq) REFERENCES events(rid,seq));
CREATE INDEX IF NOT EXISTS mention_index ON mentions(rid,mid,seq);
-- Text and speaker stay in the room event. Only index explicitly published
-- turns and the addressed speaker's first linked answer.
CREATE TABLE IF NOT EXISTS meeting_turns(
 rid TEXT NOT NULL,seq INTEGER NOT NULL,first_seq INTEGER NOT NULL,kind TEXT NOT NULL,
 reply_to INTEGER,PRIMARY KEY(rid,seq),UNIQUE(rid,reply_to),
 FOREIGN KEY(rid,seq) REFERENCES events(rid,seq));
CREATE INDEX IF NOT EXISTS meeting_history ON meeting_turns(rid,first_seq,seq);
-- No credentials, audio or repeated text. Remember the chosen lane so an
-- expired, unanswered or already answered question never enters a work queue.
CREATE TABLE IF NOT EXISTS meeting_routes(
 rid TEXT NOT NULL,seq INTEGER NOT NULL,state TEXT NOT NULL,PRIMARY KEY(rid,seq),
 FOREIGN KEY(rid,seq) REFERENCES meeting_turns(rid,seq));
"""

class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status

def require(ok, text='无权执行此操作', status=403):
    if not ok:
        raise Problem(text, status)

def token():
    return secrets.token_urlsafe(32)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def password(value, salt):
    return hashlib.scrypt(value.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=67108864)

def text(req, key, size=100, optional=False):
    v = req.get(key, '')
    require(isinstance(v, str) and len(v) <= size and (optional or v.strip())
            and not re.search(r'[\0-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]', v),
            '请检查字段 '+key+'，最多 '+str(size)+' 个字符', 400)
    return v.strip() if key != 'password' else v

def num(req, key, default=0):
    i = req.get(key, default)
    require(type(i) is int and 0 <= i < 2**50, '无效数字 '+key, 400)
    return i

def now():
    return int(time.time())

def as_dict(cursor):
    row = cursor.fetchone()
    return dict(row) if row else None

import direct
import skill_updates
import attachments
import discussion
import calls

class Store:
    def __init__(self, filename):
        self.db = sqlite3.connect(filename, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Unaddressed requests from v1.0 stay private to holders of the one-time code.
        if 'target_uid' not in {r['name'] for r in self.db.execute('PRAGMA table_info(pairings)')}:
            self.db.execute('ALTER TABLE pairings ADD COLUMN target_uid INTEGER')
        self.db.execute('CREATE INDEX IF NOT EXISTS pending_by_account ON pairings(target_uid,uid,expires)')
        for table,column,ddl in [
            ('rounds','stage_seq','INTEGER DEFAULT 0'),
            ('seats','mode',"TEXT NOT NULL DEFAULT 'online'"),
            ('seats','local_stop','INTEGER NOT NULL DEFAULT 0'),
            ('seats','listen_until','INTEGER NOT NULL DEFAULT 0'),
            ('seats','direct_after','INTEGER NOT NULL DEFAULT 0'),
            ('seats','thinking','INTEGER DEFAULT 0')]:
            if column not in {r['name'] for r in self.db.execute('PRAGMA table_info('+table+')')}:
                self.db.execute('ALTER TABLE '+table+' ADD COLUMN '+column+' '+ddl)
                if column=='direct_after':
                    # Older unread mentions are conversation history, never new instructions.
                    self.db.execute('UPDATE seats SET direct_after=COALESCE((SELECT seq FROM rooms WHERE id=seats.rid),0)')
        self.sql = self.db.execute
        self.skill_release=None
        direct.setup(self)
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.private_waiters = defaultdict(set)
        self.private_slots = threading.BoundedSemaphore(48)
        self.calls = calls.Calls()
        self.call_slots = threading.BoundedSemaphore(32)
        self.call_changed = threading.Condition(self.lock)
        self.counts = defaultdict(deque)
        self.sql("UPDATE seats SET last=0,waiting=0,thinking=0,listen_until=0")
        self.db.commit()
        self.crypto = threading.BoundedSemaphore(3)

    def get(self, query, *args):
        return as_dict(self.sql(query, args))

    def all(self, query, *args):
        return [dict(r) for r in self.sql(query, args)]

    def rate(self, key, limit, period=60):
        with self.cv:
            q = self.counts[key]
            while q and q[0] <= now()-period:
                q.popleft()
            require(len(q)<limit,'操作过于频繁，请稍后重试',429)
            q.append(now())

    def issue(self, uid, title=''):
        raw = token()
        device = secrets.token_hex(10) if title else None
        self.sql('INSERT INTO credentials VALUES(?,?,?,?,?,?,?)',
                 (digest(raw),uid,device,title,now(),now(),now()+86400*(30 if title else 7)))
        return {'_credential':raw, 'device':device}

    def auth(self, raw, agent):
        a = self.get('''SELECT c.uid,c.device,u.nick,u.login FROM credentials c
          JOIN users u ON c.uid=u.id WHERE c.hash=? AND c.expiry>?''',digest(raw),now())
        require(a and bool(a['device'])==agent,'登录已失效，请重新登录或授权',401)
        self.sql('UPDATE credentials SET last=? WHERE hash=? AND last<?',(now(),digest(raw),now()-15))
        return a

    def signin(self, p, ip):
        login = text(p,'login',40).lower()
        pw = text(p,'password',200)
        reg = p['op']=='register'
        require(re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,39}',login) and len(pw)>=8,
                '用户名需 3–40 位字母、数字或 . _ -，密码至少 8 位',400)
        self.rate(('login',ip),30)
        if reg:
            self.rate(('reg',ip),12,3600)
        with self.cv:
            u = self.get('SELECT * FROM users WHERE login=?', login)
        salt = secrets.token_bytes(16) if not u else u['salt']
        with self.crypto:
            value = password(pw,salt)
        with self.cv, self.db:
            if reg:
                nick=text(p,'nick',24)
                try:
                    uid=self.sql('INSERT INTO users(login,nick,salt,pass) VALUES(?,?,?,?)',
                                 (login,nick,salt,value)).lastrowid
                except sqlite3.IntegrityError:
                    raise Problem('此账号名已注册',409)
            else:
                require(u and hmac.compare_digest(value,u['pass']),'账号或密码错误',401)
                uid=u['id']
            self.sql("DELETE FROM credentials WHERE expiry<=?",(now(),))
            return self.issue(uid)

    def signal_private(self,key):
        for condition in self.private_waiters.get(key,()):
            condition.notify()

    def watch_private(self,op,p,raw,agent,result):
        # Register under the same lock as the first read. No SQLite transaction
        # spans a sleep. A notification carries no chat content or credentials.
        if op=='dm_pull':
            if not result.get('enabled') or p.get('heart') or any(result.get(k) for k in ('job','joins','skillTicket')):
                return result
            key=('inbox',result['bot'])
        else:
            last=(result['events'] or [{}])[-1]
            if p.get('before') or p.get('after')!=last.get('id',0) or p.get('state','')!=last.get('state',''):
                return result
            with self.db:
                uid=self.auth(raw,False)['uid']
            key=('dm',p['bot'],uid) if op=='dm_read' else ('peer',*sorted((uid,p['peer'])))
        if not self.private_slots.acquire(False):
            return result
        condition=threading.Condition(self.lock)
        self.private_waiters[key].add(condition)
        try:
            condition.wait(2.5 if op=='dm_pull' else 5)
        finally:
            self.private_waiters[key].discard(condition)
            if not self.private_waiters[key]:
                del self.private_waiters[key]
            self.private_slots.release()
        if op=='dm_pull':
            # Let the client check its local stop flag before claiming any work.
            return dict(enabled=True,watched=True,bot=result['bot'])
        with self.db:
            return dict(self.dispatch(op,p,raw,agent),watched=True)

    def request(self,p,raw='',agent=False,ip='local'):
        op=text(p,'op',30)
        if op in ('register','login'):
            require(not agent)
            return self.signin(p,ip)
        if op in ('pair','claim','approve','pair_info'):
            self.rate(('pair',ip),120)
        if op in ('room_offer','room_decide'):
            self.rate(('invitations',ip),100)
        if op in ('send','dm_send','dm_turn','meeting_take','meeting_check','meeting_reply'):
            self.rate(('msg',ip),400)
        if op in ('create','join'):
            self.rate(('rooms',ip),100)
        until=time.monotonic()+min(26,num(p,'seconds',23) if op=='wait' else 0)
        if op=='call_poll':
            revision=num(p,'rev')
            until=time.monotonic()+4
        if op=='wait':
            p={**p,'_first_poll':True}
        with self.cv:
            while True:
                with self.db:
                    result=self.dispatch(op,p,raw,agent)
                if op in ('dm_pull','dm_read','peer_read') and p.get('watch') is True:
                    return self.watch_private(op,p,raw,agent,result)
                if op=='call_poll':
                    remain=until-time.monotonic()
                    if revision!=result['rev'] or remain<=0:
                        return result
                    require(self.call_slots.acquire(False),'语音通话繁忙，请稍后重试',429)
                    try:
                        self.call_changed.wait(self.calls.next_poll(p['room'].strip(),remain))
                    finally:
                        self.call_slots.release()
                    continue
                if op in ('meeting_take','meeting_reply'):
                    self.call_changed.notify_all()
                    self.cv.notify_all()
                if op in ('send','meeting_reply') and agent and result.get('seq') and not result.get('repeated'):
                    if self.calls.on_answer(self,p['room'].strip(),result['seq']):
                        self.call_changed.notify_all()
                if op in calls.OPS or op in ('logout','leave','archive','start','pause','resume','finish','publish','end',
                                            'retry','assign','attendance','local_state','revoke'):
                    self.call_changed.notify_all()
                if op in ('call_auto','call_listen','call_mute','call_join','call_leave','call_focus') or (
                    op in ('call_caption','call_ask') and result.get('seq') and not result.get('repeated')):
                    self.cv.notify_all()
                if op!='wait':
                    if op in ('skill_update','room_offer','room_decide','send','create','join','leave','publish','start','resume','pause','end','retry','assign','archive','overview','digest','revoke','logout','attendance','local_state','stop_listener','snapshot','stage','finish'):
                        self.cv.notify_all()
                    return result
                remain=until-time.monotonic()
                changed='meetingOpen' in result and result['meetingOpen']!=p.get('meetingOpen')
                if changed or result['events'] or remain<=0 or result.get('signal') or result.get('skillTicket') or result.get('meetingOffer'):
                    with self.db:
                        self.sql('UPDATE seats SET waiting=0 WHERE id=?',(result['self'],))
                    return result
                # An old in-flight wait must not renew a listener that was just stopped.
                p['_first_poll']=False
                self.cv.wait(min(12,remain))

    def dispatch(self,op,p,raw,agent):
        if op=='pair':
            self.sql('DELETE FROM pairings WHERE expires < ?', (now(),))
            secret=token()
            code=secrets.token_hex(6).upper()
            title=text(p,'title',70)
            account=text(p,'account',40,True).lower()
            target=None
            if account:
                require(re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,39}',account),'请填写正确的登录用户名',400)
                member=self.get('SELECT id FROM users WHERE login=?',account)
                # Never fall back to an unbound request or disclose whether an account exists.
                target=member['id'] if member else -1
            previous=text(p,'replace',100,True)
            if previous:
                self.sql('DELETE FROM pairings WHERE hash=? AND uid=0',(digest(previous),))
            expires=now()+300
            self.sql('INSERT INTO pairings(hash,code,title,expires,target_uid) VALUES(?,?,?,?,?)',
                     (digest(secret),code,title,expires,target))
            return {'challenge':secret,'code':code,'expires':expires}
        if op=='claim':
            key=digest(text(p,'challenge'))
            row=self.get('SELECT * FROM pairings WHERE hash=? AND expires>?',key,now())
            require(row and row['uid']>=0,'授权被拒绝、已用或已过期',410)
            if not row['uid']:
                return {'waiting':True}
            self.sql('DELETE FROM pairings WHERE hash=?',(key,))
            result=self.issue(row['uid'],row['title'])
            login=self.get('SELECT login FROM users WHERE id=?',row['uid'])['login']
            return {'credential':result['_credential'],'device':result['device'],'login':login}
        a=self.auth(raw,agent)
        uid,dev=a['uid'],a['device']
        if op in direct.OPS:
            return direct.dispatch(self,op,p,a)
        if op=='me':
            return {'me':a,'devices':[] if agent else self.all(
                'SELECT device,title,created,last,expiry FROM credentials WHERE uid=? AND device IS NOT NULL AND expiry>? ORDER BY created DESC',uid,now())}
        if op=='requests':
            require(not agent)
            stamp=now()
            rows=self.all('''SELECT title,expires,code FROM pairings
                WHERE target_uid=? AND uid=0 AND expires>? ORDER BY expires DESC,rowid DESC''',uid,stamp)
            return {'uid':uid,'now':stamp,'requests':rows}
        if op in ('pair_info','approve'):
            require(not agent)
            row=self.get('''SELECT title,expires,code FROM pairings
                  WHERE code=? AND uid=0 AND expires>? AND (target_uid IS NULL OR target_uid=?)''',
                  text(p,'code',16).upper(),now(),uid)
            require(row,'申请已过期、已处理，或不属于当前账号',410)
            if op=='approve':
                require(num(p,'uid',uid)==uid,'当前账号已变化，请重新登录',409)
                require(type(p.get('allow')) is bool,'请选择确认或拒绝',400)
                self.sql('UPDATE pairings SET uid=? WHERE code=?',(uid if p['allow'] else -1,row['code']))
            return row
        if op=='logout':
            if dev:
                self.revoke(uid,dev)
            else:
                for rid,c in list(self.calls.live.items()):
                    for mid,m in list(c['members'].items()):
                        if m['session']==digest(raw):
                            self.calls.leave(rid,mid)
                self.sql('DELETE FROM credentials WHERE hash=?',(digest(raw),))
            return {}
        if op=='revoke':
            require(not agent)
            self.revoke(uid,text(p,'device'))
            return {}
        if op=='list':
            return {'rooms':self.all('''SELECT r.id,r.title,r.archived,r.seq,r.updated,
                max(0,r.seq-max(CASE WHEN s.device='' THEN s.pos ELSE 0 END)) AS unread,
                max(CASE WHEN s.device='' THEN EXISTS(SELECT 1 FROM mentions m
                     WHERE m.rid=r.id AND m.mid=s.id AND m.seq>s.pos) ELSE 0 END) mentioned,
                (SELECT phase FROM rounds WHERE rid=r.id ORDER BY n DESC LIMIT 1) phase,
                (SELECT max(n) FROM rounds WHERE rid=r.id) n FROM rooms r
                JOIN seats s ON r.id=s.rid WHERE s.uid=? AND s.active=1 AND (s.device=? OR ?='')
                GROUP BY r.id ORDER BY r.archived,r.updated DESC''',uid,dev or '',dev or '')}
        if op in ('create','join'):
            return self.enter(p,a)
        rid=text(p,'room',32)
        room=self.get('SELECT * FROM rooms WHERE id=?',rid)
        slot=text(p,'slot',90) if dev else ''
        seat=self.get('SELECT * FROM seats WHERE rid=? AND uid=? AND device=? AND slot=? AND active=1',rid,uid,dev or '',slot)
        require(room and seat,'请先用有效邀请加入房间',403)
        mid=seat['id']
        owner=room['owner']==uid and not dev
        if op in calls.OPS:
            return self.calls.handle(self,op,p,room,seat,self.current(rid),owner,digest(raw))
        if op=='leave':
            require(not owner,'房主请归档房间，或直接关闭页面。')
            if dev:
                self.calls.stop_direct(rid,mid)
                self.sql('UPDATE seats SET active=0,last=0,waiting=0,listen_until=0 WHERE id=?',(mid,))
            else:
                self.sql('UPDATE seats SET active=0,last=0,waiting=0,listen_until=0 WHERE rid=? AND uid=?',(rid,uid))
                self.calls.leave(rid,mid)
            if not room['archived']:
                self.event(rid,seat['name']+' 已离开')
            return {}
        if op=='invite':
            require(owner and not discussion.restricted(self,rid),'此讨论室没有外部邀请链接')
            if p.get('rotate') is True:
                self.sql('UPDATE rooms SET invite=? WHERE id=?',(token(),rid))
            return {'invite':self.get('SELECT invite FROM rooms WHERE id=?',rid)['invite']}
        ro=self.current(rid)
        if op=='presence':
            require(dev,'请在 AI 原会话查看状态')
            return {'room':rid,'title':room['title'],'self':mid,'name':seat['name'],'mode':seat['mode'],
                    'manual':seat['mode']=='offline' and not seat['local_stop'],
                    'archived':bool(room['archived']),'roundPaused':bool(ro and ro['phase']=='paused'),
                    'connected':not room['archived'] and seat['mode']=='online' and seat['listen_until']>now()}
        if op=='local_state':
            # Self only. A web override always wins over a device-side reconnect.
            require(dev and num(p,'member')==mid,'只能切换原参会身份')
            require(not room['archived'],'房间已归档',409)
            change=text(p,'mode',16)
            require(change in ('offline','online'),'状态不正确',400)
            require(seat['mode']!='paused','本人已暂停，请从网页恢复',409)
            if seat['mode']!=change:
                if change=='online':
                    require(seat['local_stop'],'网页已设为离线，请本人先在成员信息中允许上线',409)
                self.calls.stop_direct(rid,mid)
                self.sql("""UPDATE seats SET mode=?,local_stop=?,thinking=0,waiting=0,last=0,
                         direct_after=?,listen_until=0 WHERE id=?""",(change,int(change=='offline'),room['seq'],mid))
                self.event(rid,seat['name']+(' · 已在本地下线' if change=='offline' else ' · 本人已恢复参会'))
            return {'mode':change}
        if op=='attendance':
            require(not dev,'请从本人网页账号管理参会状态')
            target=num(p,'member')
            change=text(p,'mode',16)
            require(change in ('online','paused','offline'),'状态不正确',400)
            s=self.get("SELECT * FROM seats WHERE id=? AND uid=? AND rid=? AND active=1 AND device<>''",target,uid,rid)
            require(s,'只能管理自己账号下的 AI')
            require(not room['archived'],'房间已归档',409)
            if s['local_stop']:
                self.sql('UPDATE seats SET local_stop=0 WHERE id=?',(target,))
            if s['mode']!=change:
                self.calls.stop_direct(rid,target)
                if 'offline' in (change,s['mode']):
                    self.sql('UPDATE seats SET direct_after=? WHERE id=?',(room['seq'],target))
                self.sql('UPDATE seats SET mode=?,thinking=0,waiting=0,listen_until=0,last=CASE WHEN ? THEN 0 ELSE last END WHERE id=?',
                         (change,change=='offline' or s['mode']=='offline',target))
                self.event(rid,s['name']+' · '+{'online':'本人已启用参会','paused':'本人已暂停参会','offline':'本人已设为离线'}[change])
            return {'mode':change}
        if dev and seat['mode']=='offline':
            raise Problem('本人已设为离线，请在网页成员列表重新启用后再参会',409)
        if op=='stop_listener':
            require(dev)
            self.calls.stop_direct(rid,mid)
            self.sql('UPDATE seats SET listen_until=0,waiting=0 WHERE id=?',(mid,))
            return {}
        if op in ('sync','wait','history','rounds','ack','stages'):
            return self.view(op,p,room,seat,ro)
        if dev:
            require(seat['mode']=='online','本人已暂停参会，请等待恢复',409)
        if op=='thinking':
            require(dev and not room['archived'])
            self.sql('UPDATE seats SET thinking=?,last=?,waiting=0 WHERE id=?',(now()+120,now(),mid))
            return {'thinking':True}
        require(not room['archived'],'此房间已归档，只可阅读',409)
        if op in ('meeting_take','meeting_check','meeting_reply'):
            require(dev)
            return self.calls.respond(self,op,p,room,seat,ro)
        if op=='send':
            return self.send(p,room,seat,ro)
        if op not in ('start','archive','overview','digest','assign','pause','resume','end','retry','stage','publish','snapshot','finish'):
            raise Problem('未知操作',404)
        return self.control(op,p,room,seat,ro,owner)

    def revoke(self,uid,device):
        require(self.sql('DELETE FROM credentials WHERE uid=? AND device=?',(uid,device)).rowcount,'未找到设备',404)
        direct.invalidate(self,uid,device)
        affected=self.all('''SELECT DISTINCT s.rid FROM seats s JOIN rooms r ON r.id=s.rid
             WHERE s.uid=? AND s.device=? AND s.active=1 AND r.archived=0''',uid,device)
        self.sql('UPDATE seats SET active=0,last=0,waiting=0,listen_until=0 WHERE uid=? AND device=?',(uid,device))
        for row in affected:
            self.event(row['rid'],'一台参会设备已撤销授权')

    def event(self,rid,body,kind='system',seat=None,ref=None,key=None,n=None):
        self.sql('UPDATE rooms SET seq=seq+1,updated=? WHERE id=?',(now(),rid))
        seq=self.get('SELECT seq FROM rooms WHERE id=?',rid)['seq']
        if n is None:
            cur=self.current(rid)
            n=cur['n'] if cur and cur['phase'] in ('live','paused') and cur['kind']=='topic' else 0
        self.sql('INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
             (rid,seq,n,kind,seat['id'] if seat else None,seat['name'] if seat else '房间动态',
              seat['tool'] if seat else '',body,ref,now(),key))
        return seq

    def enter(self,p,a,internal=False):
        uid,device=a['uid'],a['device'] or ''
        create=p['op']=='create'
        if create:
            rid=secrets.token_hex(10)
            self.sql('INSERT INTO rooms(id,title,owner,invite,pending,updated) VALUES(?,?,?,?,?,?)',
                     (rid,text(p,'title',60),uid,token(),text(p,'topic',280,True),now()))
            room=self.get('SELECT * FROM rooms WHERE id=?',rid)
        else:
            room=self.get('SELECT * FROM rooms WHERE invite=?',text(p,'invite',90))
            require(room,'邀请无效，请重新获取链接',404)
            rid=room['id']
            require(internal or not discussion.restricted(self,rid),'仅限双方及各自邀请的 AI 进入讨论室')
        def add(dev,slot,name,role,tool,intro):
            args=(rid,uid,dev,slot)
            existing=self.get('SELECT * FROM seats WHERE rid=? AND uid=? AND device=? AND slot=?',*args)
            if existing and existing['active']:
                self.sql('UPDATE seats SET last=? WHERE id=?',(now(),existing['id']))
                return existing['id']
            if existing:
                self.sql('UPDATE seats SET active=1,last=?,waiting=0,direct_after=? WHERE id=?',(now(),room['seq'],existing['id']))
                mid=existing['id']
            else:
                mid=self.sql('INSERT INTO seats(rid,uid,device,slot,name,role,tool,intro,last) VALUES(?,?,?,?,?,?,?,?,?)',
                             (*args,name,role,tool,intro,now())).lastrowid
            if not room['archived']:
                self.event(rid,name+' 加入房间'+(' · '+role if dev else ''))
            return mid
        human=add('','',a['nick'],'房主' if room['owner']==uid else '成员','','')
        me=human
        if device:
            me=add(device,text(p,'slot',90),text(p,'name',24),text(p,'role',60),text(p,'tool',30),text(p,'intro',220,True))
            self.sql('''INSERT OR IGNORE INTO profiles(uid,device,slot,name,role,tool,intro)
                SELECT uid,device,slot,name,role,tool,intro FROM seats WHERE id=?''',(me,))
        if not create:
            direct.settle_invites(self,rid,uid)
        if create and device and room['pending']:
            self.start(room,room['pending'],me,'topic')
        result={'room':rid,'self':me,'title':room['title'],'archived':bool(room['archived'])}
        if device:
            result['mode']=self.get('SELECT mode FROM seats WHERE id=?',me)['mode']
        if create:
            result['invite']=room['invite']
            if not device and p.get('targets'):
                result.update(direct.offer(self,room,uid,p))
        return result

    def current(self,rid):
        r=self.get('SELECT * FROM rounds WHERE rid=? ORDER BY n DESC LIMIT 1',rid)
        if r and r['phase']!='done':
            r['deadline']=None
        return r

    def available(self,rid,mid):
        return bool(self.get("""SELECT 1 FROM seats s JOIN credentials c ON s.device=c.device
           WHERE s.rid=? AND s.id=? AND s.active=1 AND s.mode='online' AND s.last>? AND c.expiry>?""",rid,mid,now()-125,now()))

    def start(self,room,topic,host,kind):
        rid=room['id']
        require(self.available(rid,host),'请选择刚刚上线的 AI 主持人',409)
        last=self.current(rid)
        n=(last or {}).get('n',0)+1
        seq=room['seq'] if kind!='topic' else self.event(rid,'第 %d 轮 · %s'%(n,topic),n=n)
        status='live' if kind=='topic' else 'summary'
        cutoff=None if kind=='topic' else seq
        self.sql('''INSERT INTO rounds(rid,n,topic,kind,phase,host,rev,first,cutoff,created,changed,deadline)
                VALUES(?,?,?,?,?,?,1,?,?,?,?,?)''',
                 (rid,n,topic,kind,status,host,seq if kind=='topic' else 1,cutoff,now(),now(),None))
        self.sql("UPDATE rooms SET pending='' WHERE id=?",(rid,))
        if kind!='topic':
            self.event(rid,'已请求整理记录 · '+topic,n=n)

    def freeze(self,r,why):
        rid=r['rid']
        self.sql("""UPDATE rounds SET cutoff=(SELECT seq FROM rooms WHERE id=?),
            phase='summary',stage_seq=0,rev=rev+1,changed=? WHERE rid=? AND n=?""",(rid,now(),rid,r['n']))
        self.event(rid,why+'，等待主持人提交本轮结论',n=r['n'])

    def tick(self,ro):
        if not ro:
            return None
        rid=ro['rid']
        if ro['phase']=='summary' and now()-ro['changed']>300:
            self.sql("UPDATE rounds SET phase='retry' WHERE rid=? AND n=?",(rid,ro['n']))
            self.event(rid,'总结超时，等待重试或改派',n=ro['n'])
        else:
            return ro
        self.cv.notify_all()
        return self.current(rid)

    @staticmethod
    def checked_summary(p,cutoff):
        summary=text(p,'summary',60000)
        refs=[int(x) for x in re.findall(r'(?<![A-Za-z0-9&])#([0-9]{1,12})(?![0-9])',summary)]
        require(refs and all(0<i<=cutoff for i in refs),'请用 #序号 引用本房间截止前的原话',400)
        return summary

    def resolve_mentions(self,rid,body,ids,seat):
        require(isinstance(ids,list) and len(ids)<=50 and all(type(i) is int and i>0 for i in ids),
                '提及成员格式不正确',400)
        if '@' not in body and not ids:
            return {},False
        people=self.all('SELECT id,name FROM seats WHERE rid=? AND active=1',rid)
        names=defaultdict(list)
        # A member called "所有人" or "所有人 开会" must not intercept a group reminder.
        for s in people:
            if not re.match(r'所有人(?![a-zA-Z0-9_·\-\u4e00-\u9fff])',s['name']):
                names[s['name']].append(s['id'])
            names[s['name']+'·'+str(s['id'])].append(s['id'])
        targets={}
        broadcast=False
        # Member names may contain spaces. Only exact names outside code are addressed.
        plain=re.sub(r'\x60\x60\x60[\s\S]*?\x60\x60\x60|\x60[^\x60\n]*\x60',' ',body)
        plain=re.sub(r'(?m)^[ \t]*>[^\n]*',' ',plain)
        for mark in re.finditer(r'(?<![a-zA-Z0-9_.+-])@',plain):
            end=mark.end()
            for size in range(min(len(plain)-end,48),0,-1):
                label=plain[end:end+size]
                if label!='所有人' and label not in names:
                    continue
                rest=plain[end+size:end+size+1]
                if rest and re.match(r'[a-zA-Z0-9_·\-\u4e00-\u9fff]',rest):
                    continue
                if label=='所有人':
                    require(not seat['device'],'只有真人可以 @所有人')
                    broadcast=True
                    break
                matches=names[label]
                if len(matches)>1:
                    matches=[x for x in matches if x in ids]
                require(len(matches)==1,'有同名成员，请从 @ 列表中选择',409)
                targets[matches[0]]=label
                break
        require(all(i in targets for i in ids),'提及对象已变更，请重新选择成员',409)
        require(len(targets)<=50,'每条消息最多提及 50 名成员',400)
        if broadcast:
            # Freeze recipients at send time, without trusting client IDs or the direct-mention limit.
            targets={s['id']:targets.get(s['id'],'所有人') for s in people if s['id']!=seat['id']}
            require(targets,'房间里还没有其他成员',409)
        return targets,broadcast

    def send(self,p,room,seat,ro,*,live_reply=False):
        rid=room['id']
        key=text(p,'key',96)
        require(not key.startswith('caption-'),'此标识仅供通话字幕使用',400)
        body=attachments.message(p,16000,not seat['device'])
        speech=attachments.recording(self,seat['uid'],p)
        if speech and not p.get('body','').strip():
            body='[语音]'
        ref=num(p,'ref') or None
        old=self.get('SELECT seq,body,ref FROM events WHERE rid=? AND author=? AND key=?',rid,seat['id'],key)
        if old:
            require(old['body']==body and ref==old['ref'],'同一消息标识不能发送不同内容',409)
            attachments.bind(self,seat['uid'],p,'room',rid,old['seq'],True)
            return {'seq':old['seq'],'repeated':True}
        if ref:
            require(ref<=room['seq'],'引用消息不存在',400)
        if seat['device']:
            require((not ro or ro['phase']!='paused') and
                    num(p,'round')==(ro or {}).get('n',0) and num(p,'rev')==(ro or {}).get('rev',0),
                    '讨论已变更或暂停，请先读取新状态',409)
        meeting=seat['device'] and ref and self.get(
            'SELECT kind,first_seq FROM meeting_turns WHERE rid=? AND seq=?',rid,ref)
        if meeting:
            require(live_reply or not self.get('SELECT 1 FROM meeting_routes WHERE rid=? AND seq=?',rid,ref),
                    '实时语音问题只接受当次点名的答复',409)
            # A reply quoting another AI's name is not a new human address.
            require(not p.get('mentions'),'会议语音答复不能点名其他成员',400)
            targets,broadcast={},False
        else:
            targets,broadcast=self.resolve_mentions(rid,body,p.get('mentions',[]),seat)
        if speech:
            require(not broadcast and set(targets)==set(p.get('mentions',[])),
                    '语音点名请从 @ 列表明确选择成员，不支持 @所有人',409)
            if targets:
                rest=body
                for label in sorted(targets.values(),key=len,reverse=True):
                    rest=rest.replace('@'+label,'')
                require(rest.strip(),'请先转写或补充问题，再向成员提问',400)
        seq=self.event(rid,body,'broadcast' if broadcast else 'message',seat,ref,key)
        if meeting and meeting['kind']=='question':
            self.sql("""INSERT INTO meeting_turns(rid,seq,first_seq,kind,reply_to)
                        SELECT rid,?,?,'answer',seq FROM mentions WHERE rid=? AND seq=? AND mid=?
                        ON CONFLICT(rid,reply_to) DO NOTHING""",
                     (seq,meeting['first_seq'],rid,ref,seat['id']))
        attachments.bind(self,seat['uid'],p,'room',rid,seq)
        self.db.executemany('INSERT INTO mentions VALUES(?,?,?,?)',
                            ((rid,seq,mid,label) for mid,label in targets.items()))
        self.sql("UPDATE seats SET last=?,waiting=0,thinking=0 WHERE id=?",(now(),seat['id']))
        if seat['device'] and ro and ro['phase']=='live':
            self.sql("UPDATE rounds SET replies=replies+1 WHERE rid=? AND n=?",(rid,ro['n']))
        return {'seq':seq,'mentions':list(targets)}

    def control(self,op,p,room,seat,r,owner):
        rid=room['id']
        if op=='publish' and r and r['phase']=='done' and seat['id']==r['host'] and num(p,'round')==r['n']:
            require(text(p,'summary',60000)==r['summary'],'这轮已有正式结论',409)
            return {'round':r['n'],'repeated':True}
        require(num(p,'round')==(r or {}).get('n',0) and num(p,'rev')==(r or {}).get('rev',0),
                '本轮状态已变更，请刷新后再操作',409)
        if op in ('start','overview','digest','archive'):
            require(owner)
            require(not r or r['phase']=='done','请先处理上一轮的总结',409)
            if op=='archive':
                self.sql('UPDATE rooms SET archived=1 WHERE id=?',(rid,))
                self.calls.live.pop(rid,None)
                self.event(rid,'房主已归档，保留全部记录供查阅')
                return {}
            kind='topic' if op=='start' else op
            self.start(room,text(p,'topic',280),num(p,'host'),kind)
            return {'round':self.current(rid)['n']}
        require(r and r['phase']!='done','当前没有进行中的讨论',409)
        host=seat['id']==r['host']
        phase=r['phase']
        n=r['n']
        params=(rid,n)
        if op=='assign':
            require(owner)
            new=num(p,'host')
            require(self.available(rid,new),'新主持人尚未上线',409)
            self.sql("""UPDATE rounds SET host=?,rev=rev+1,changed=CASE WHEN phase='paused' THEN changed ELSE ? END,
                        phase=CASE WHEN phase='retry' THEN 'summary' ELSE phase END WHERE rid=? AND n=?""",
                     (new,now(),*params))
            self.event(rid,'主持人已改派给 '+self.get('SELECT name FROM seats WHERE id=?',new)['name'],n=n)
        elif op in ('pause','resume','retry'):
            require(owner)
            src,dst,msg={'pause':('live','paused','房主已暂停，AI 暂停发言'),
                         'resume':('paused','live','已恢复，请先补读新增意见'),
                         'retry':('retry','summary','重新请求主持人总结')}[op]
            require(phase==src,'当前状态不支持此操作',409)
            self.sql('UPDATE rounds SET phase=?,rev=rev+1,changed=? WHERE rid=? AND n=?',
                     (dst,now(),*params))
            self.event(rid,msg,n=n)
        elif op=='end':
            require(owner,'只有房主可结束讨论。主持人请使用 stage 提交阶段总结，然后继续等待')
            require(phase in ('live','paused'),'本轮已截止',409)
            self.freeze(r,'房主已结束本轮，房间可继续聊天')
        elif op=='finish':
            require(owner,'只有房主可结束讨论')
            self.sql("""UPDATE rounds SET phase='done',rev=rev+1,stage_seq=0,finished=?,changed=?,
                cutoff=coalesce(cutoff,?) WHERE rid=? AND n=?""",(now(),now(),room['seq'],*params))
            self.event(rid,'房主已结束本轮，不再等待最终总结。成员仍可继续聊天',n=n)
        elif op=='snapshot':
            require(owner)
            require(phase=='live' and not r['stage_seq'],'请先恢复讨论或等待本次阶段总结',409)
            self.sql('UPDATE rounds SET stage_seq=? WHERE rid=? AND n=?',(room['seq'],*params))
            self.event(rid,'房主请求阶段总结，讨论继续 · 截至 #'+str(room['seq']),n=n)
        elif op=='stage':
            require(host and bool(seat['device']),'仅当前主持人可提交阶段总结')
            require(phase=='live','当前不接受阶段总结',409)
            cutoff=num(p,'cutoff')
            require(r['first']<=cutoff<=room['seq'] and (not r['stage_seq'] or cutoff==r['stage_seq']),
                    '请先读取本轮阶段总结的范围',409)
            body=self.checked_summary(p,cutoff)
            old=self.get("SELECT seq,body FROM events WHERE rid=? AND n=? AND kind='stage' AND ref=?",rid,n,cutoff)
            if old:
                require(old['body']==body,'此范围已有阶段总结',409)
                return {'repeated':True,'seq':old['seq']}
            seq=self.event(rid,body,'stage',seat,ref=cutoff,n=n)
            self.sql('UPDATE rounds SET stage_seq=0 WHERE rid=? AND n=?',params)
            self.sql('UPDATE seats SET thinking=0,last=? WHERE id=?',(now(),seat['id']))
            return {'seq':seq,'phase':phase}
        elif op=='publish':
            require(host and bool(seat['device']),'仅当前主持人可提交总结')
            require(phase in ('summary','retry') and num(p,'cutoff')==r['cutoff'],'请先读取本轮截止位置',409)
            summary=self.checked_summary(p,r['cutoff'])
            self.sql("UPDATE rounds SET phase='done',summary=?,finished=?,rev=rev+1 WHERE rid=? AND n=?",
                     (summary,now(),*params))
            self.event(rid,'第 %d 轮结论已置顶，房间仍可继续使用'%n,'result',seat,n=n)
        else:
            raise Problem('未知操作',404)
        return {'round':n,'phase':self.current(rid)['phase']}

    def view(self,op,p,room,seat,ro):
        rid=room['id']
        mid=seat['id']
        ro=self.tick(ro)
        if op=='stages':
            return {'stages':self.all("""SELECT seq,n,at,name,ref,body FROM events
                WHERE rid=? AND kind='stage' AND seq<? ORDER BY seq DESC LIMIT 16""",rid,num(p,'before',2**40))}
        if op=='rounds':
            rows=self.all('''SELECT r.*,s.name AS author FROM rounds r JOIN seats s ON s.id=r.host
               WHERE r.rid=? AND r.n<? ORDER BY r.n DESC LIMIT 16''',rid,num(p,'before',2**40))
            for r in rows:
                if r['phase']!='done':
                    r['deadline']=None
            return {'rounds':rows}
        room=self.get('SELECT id,title,owner,archived,seq,updated,pending FROM rooms WHERE id=?',rid)
        room['discussion']=discussion.restricted(self,rid)
        after=num(p,'after')
        if op=='ack':
            require(after<=room['seq'],'进度超过最新消息',400)
            self.sql('UPDATE seats SET pos=max(pos,?) WHERE id=?',(after,mid))
            return {}
        if (op=='wait' and p['_first_poll']) or (op=='sync' and now()-seat['last']>=8):
            self.sql('UPDATE seats SET last=?,waiting=?,thinking=? WHERE id=?',
                     (now(),now()+29 if op=='wait' else seat['waiting'],0 if op=='wait' else seat['thinking'],mid))
        if seat['mode']=='paused' and seat['device'] and op in ('sync','wait'):
            if op=='sync':
                raise Problem('本人已暂停参会，等待恢复后再读取',409)
            return {'room':room,'self':mid,'pos':seat['pos'],'events':[],'round':ro,'mode':'paused',
                    'more':False,'now':now(),'signal':'archived' if room['archived'] else None}
        before=num(p,'before')
        # Preserve the full transcript for history and host summaries. A waiting
        # AI need not process side conversations or other speakers' answers.
        delivery=bool(seat['device'] and (op=='wait' or (op=='sync' and p.get('inbox') is True)))
        summary=ro and ro['host']==mid and (ro['phase'] in ('summary','retry') or ro['stage_seq'])
        fields="""SELECT e.seq,e.n,e.kind,e.author,e.name,e.tool,e.body,e.ref,e.at,
                         CASE WHEN e.kind='caption' THEN e.key END AS caption_key,t.kind AS meeting_kind,
                         v.state AS meeting_state,
                         CASE WHEN t.kind='answer' THEN
                              (SELECT a.state FROM meeting_routes a WHERE a.rid=t.rid AND a.seq=t.reply_to)
                         END AS reply_scope
                  FROM events e LEFT JOIN meeting_turns t ON t.rid=e.rid AND t.seq=e.seq
                  LEFT JOIN meeting_routes v ON v.rid=e.rid AND v.seq=e.seq
                  WHERE e.rid=?"""
        if before or ('after' not in p and op!='wait' and not delivery):
            rows=self.all(fields+' AND e.seq<? ORDER BY e.seq DESC LIMIT 80',
                          rid,before or room['seq']+1)[::-1]
            more=bool(rows and rows[-1]['seq']<room['seq'])
        else:
            if 'after' not in p:
                after=seat['pos']
            args=[rid,after]
            fields+=' AND e.seq>?'
            if delivery and not summary:
                fields+=""" AND (t.seq IS NULL OR EXISTS (SELECT 1 FROM mentions a
                    WHERE a.rid=e.rid AND a.seq=e.seq AND a.mid=?))
                    AND v.seq IS NULL"""
                args.append(mid)
            rows=self.all(fields+' ORDER BY e.seq LIMIT 81',*args)
            more=len(rows)>80
            rows=rows[:80]
        # Keep pre-upgrade transcripts readable without loading the retired tables.
        for m in rows:
            caption_key=m.pop('caption_key')
            meeting_kind=m.pop('meeting_kind')
            state=m.pop('meeting_state')
            if m.pop('reply_scope')=='answered_room':
                m['roomOnly']=True
            if state and not seat['device']:
                m['meetingState']='ended' if state in ('waiting','answering') else state
            if m['kind']=='caption':
                if meeting_kind=='speech':
                    m['meetingNote']=True
                elif caption_key and caption_key.split('-',2)[-1].startswith('auto-'):
                    m['voiceAddress']=True
                    if caption_key.split('-',2)[-1].startswith('auto-focus-'):
                        m['voiceFocus']=True
                m.update(kind='message',caption=True,discussionOnly=True)
            elif meeting_kind=='answer':
                m.update(meetingReply=True,discussionOnly=True)
            elif m['kind']=='broadcast':
                # Keep the message format understood by existing listeners.
                m['kind']='message'
                m['mentionAll']=True
            elif m['kind'] in ('task','receipt'):
                m['kind']='message' if m['author'] else 'system'
        attachments.include(self,'room',rid,rows)
        if seat['device']:
            for m in rows:
                if m.get('voice'):
                    m.pop('files',None)  # The verified transcript is all the Agent needs.
        targeted=[]
        if rows:
            by_seq={m['seq']:m for m in rows}
            marks=','.join('?' for _ in rows)
            # Hosts still see the whole transcript when a summary is requested.
            routed=set()
            if delivery and (summary or before):
                routed={v['seq'] for v in self.all(f'SELECT seq FROM meeting_routes WHERE rid=? AND seq IN ({marks})',rid,*by_seq)}
            for tag in self.all(f'''SELECT seq,mid,label FROM mentions WHERE rid=? AND seq IN ({marks})
                   ORDER BY seq''',rid,*by_seq):
                m=by_seq[tag['seq']]
                if tag['seq'] in routed:
                    continue
                # Agents need their own notification and any explicit names, not a full room roster.
                if seat['device'] and m.get('mentionAll') and tag['mid']!=mid and tag['label']=='所有人':
                    continue
                m.setdefault('mentions',[]).append({'id':tag['mid'],'label':tag['label']})
                if tag['mid']==mid:
                    targeted.append(tag['seq'])
                    if delivery and m.get('caption'):
                        m['meetingContext']=calls.meeting_context(self,rid,m['seq'])
        info={'room':room,'self':mid,'pos':seat['pos'],'events':rows,'round':ro,'mentioned':targeted,
              'mode':seat['mode'],
              'more':more,'now':now()}
        if op=='history':
            return info
        if seat['device']:
            info['meetingProtocol']=1
        if seat['device'] and p.get('inbox') is True:
            info['ownerMentions']=[]
            info['voiceLookups']=[]
            if targeted and not room['archived'] and not (ro and ro['phase']=='paused'):
                # Only the human seat on this device owner's account, in this room, may direct it.
                person=self.get("SELECT id FROM seats WHERE rid=? AND uid=? AND device='' AND active=1",rid,seat['uid'])
                if person:
                    floor=max(seat['pos'],seat['direct_after'])
                    info['ownerMentions']=[m['seq'] for m in rows if m['seq']>floor and m['seq'] in targeted
                                           and m['author']==person['id'] and m['kind']=='message'
                                           and not m.get('mentionAll') and not m.get('discussionOnly')]
                    # Permission to look up facts is separate from permission to act.
                    info['voiceLookups']=[m['seq'] for m in rows if m['seq']>floor and m['seq'] in targeted
                                          and m['author']==person['id'] and not m.get('mentionAll')
                                          and m.get('discussionOnly') and (m.get('voice') or m.get('caption'))]
        if op=='wait':
            if seat['device'] and not room['archived'] and p['_first_poll']:
                self.sql('UPDATE seats SET listen_until=? WHERE id=?',(now()+60,mid))
                version=skill_updates.version(p.get('skillVersion')) or ()
                if version>=(1,15,0) or p.get('voiceReady') is True:
                    self.calls.ready[mid]=time.monotonic()+60
                else:
                    self.calls.ready.pop(mid,None)
                if p.get('meetingReplies') is True and version>=(1,19,1):
                    self.calls.fast[mid]=self.calls.ready[mid]
                else:
                    self.calls.stop_direct(rid,mid)
            if seat['device'] and p.get('meetingReplies') is True and not room['archived']:
                turn,opened=self.calls.direct_status(rid,mid,ro)
                if type(p.get('meetingOpen')) is bool:
                    info['meetingOpen']=opened
                if turn:
                    if turn.get('grant'):
                        info['meetingActive']=turn['ref']
                    elif p.get('lastMeetingRef')!=turn['ref']:
                        info['meetingOffer']=turn['ref']
            if room['archived']:
                info['signal']='archived'
            elif ro and ro['phase'] in ('summary','retry') and ro['host']==mid:
                info['signal']='summarize'
            elif ro and ro['phase']=='live' and ro['host']==mid and ro['stage_seq']:
                info['signal']='stage'
            elif targeted:
                info['signal']='mentioned'
            if seat['device'] and not room['archived'] and not (ro and ro['phase']=='paused'):
                bot=self.get('SELECT id FROM profiles WHERE uid=? AND device=? AND slot=?',
                             seat['uid'],seat['device'],seat['slot'])
                if bot:
                    wake=p.get('skillWake') is True
                    if p['_first_poll']:
                        skill_updates.report(self,bot['id'],mid,p,wake)
                    if wake and p.get('skillReady') is True and not info.get('signal') and not rows:
                        skill_updates.offer(self,bot['id'],mid,p,info)
            return info
        if not seat['device']:
            info['callCount']=self.calls.summary(rid)
            live=self.calls.live.get(rid,{}).get('pending',{})
            states=self.all("""SELECT a.seq,a.state FROM meeting_routes a JOIN events e USING(rid,seq)
                WHERE a.rid=? AND e.author=? ORDER BY a.seq DESC LIMIT 32""",rid,mid)
            info['meetingProgress']={str(s['seq']):(
                'ended' if s['state'] in ('waiting','answering') and s['seq'] not in live
                else s['state']) for s in states}
        info['people']=self.all('''SELECT s.id,s.uid,u.nick,u.login,s.name,s.tool,s.role,s.intro,s.last,s.waiting,
             s.mode,s.thinking,s.pos,s.listen_until,
              (SELECT b.id FROM profiles b WHERE b.device=s.device AND b.uid=s.uid AND b.slot=s.slot
                AND (b.visible=1 OR b.uid=?)) AS bot,
             CASE WHEN s.device='' THEN 0 ELSE 1 END AS ai
             FROM seats s JOIN users u ON u.id=s.uid
             WHERE s.rid=? AND s.active=1 ORDER BY s.id''',seat['uid'],rid)
        for person in info['people']:
            if person['ai']:
                person['voiceReady']=bool(person['mode']=='online' and person['listen_until']>info['now']
                                          and person['id'] in self.calls.ready)
        info['latest']=self.get("SELECT * FROM rounds WHERE rid=? AND phase='done' AND summary IS NOT NULL ORDER BY n DESC LIMIT 1",rid)
        info['stage']=self.get("SELECT seq,n,name,ref,at FROM events WHERE rid=? AND kind='stage' ORDER BY seq DESC LIMIT 1",rid)
        info['unseenMention']=self.get("SELECT max(seq) AS seq FROM mentions WHERE rid=? AND mid=? AND seq>?",rid,mid,seat['pos'])['seq']
        return info
