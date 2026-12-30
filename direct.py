"""Account directory, private conversations and explicit invitations.

Direct threads never use room events, room ids or mention queues. Only a
profile's original device + slot can claim a delivery. Browser inputs cannot
select the sender, recipient of a reply, delivery capability or message type.
"""
import base64
import json
import re
import secrets
import time

import attachments
import discussion
import skill_updates
import voice
from rooms import require, text, num, now, Problem

DDL = """
CREATE TABLE IF NOT EXISTS profiles(
 id INTEGER PRIMARY KEY,uid INTEGER NOT NULL REFERENCES users,device TEXT NOT NULL,slot TEXT NOT NULL,
 name TEXT NOT NULL,role TEXT NOT NULL,tool TEXT NOT NULL,intro TEXT NOT NULL,
 visible INTEGER NOT NULL DEFAULT 0, allow_dm INTEGER NOT NULL DEFAULT 0,
 enabled INTEGER NOT NULL DEFAULT 0, online_until INTEGER NOT NULL DEFAULT 0,
 wake INTEGER NOT NULL DEFAULT 0, catalog TEXT NOT NULL DEFAULT '[]',scope TEXT NOT NULL DEFAULT '[]',
 code INTEGER NOT NULL DEFAULT 0,rev INTEGER NOT NULL DEFAULT 1,
 UNIQUE(uid,device,slot));
CREATE TABLE IF NOT EXISTS private_threads(
 id INTEGER PRIMARY KEY,viewer INTEGER NOT NULL REFERENCES users,bot INTEGER NOT NULL REFERENCES profiles,
 seen INTEGER NOT NULL DEFAULT 0, UNIQUE(viewer,bot));
CREATE TABLE IF NOT EXISTS private_messages(
 id INTEGER PRIMARY KEY,tid INTEGER NOT NULL REFERENCES private_threads,
 outbound INTEGER NOT NULL,body TEXT NOT NULL,at INTEGER NOT NULL,ref INTEGER,key TEXT,
 state TEXT NOT NULL,lane TEXT NOT NULL,lease TEXT UNIQUE,until INTEGER,rev INTEGER,
 UNIQUE(tid,key));
CREATE INDEX IF NOT EXISTS dm_history ON private_messages(tid,id);
CREATE INDEX IF NOT EXISTS dm_jobs ON private_messages(state,tid,id);
-- Opt in per question, never backfill the existing thread or its pending replies.
CREATE TABLE IF NOT EXISTS consult_entries(
 mid INTEGER PRIMARY KEY REFERENCES private_messages(id),tid INTEGER NOT NULL REFERENCES private_threads(id));
CREATE INDEX IF NOT EXISTS consult_history ON consult_entries(tid,mid);
CREATE INDEX IF NOT EXISTS dm_by_bot ON private_threads(bot,viewer);
CREATE TABLE IF NOT EXISTS peer_threads(
 id INTEGER PRIMARY KEY, a INTEGER NOT NULL REFERENCES users, b INTEGER NOT NULL REFERENCES users,
 seen_a INTEGER NOT NULL DEFAULT 0, seen_b INTEGER NOT NULL DEFAULT 0,
 CHECK(a<b), UNIQUE(a,b));
CREATE INDEX IF NOT EXISTS peer_by_b ON peer_threads(b);
CREATE TABLE IF NOT EXISTS peer_messages(
 id INTEGER PRIMARY KEY, tid INTEGER NOT NULL REFERENCES peer_threads,
 sender INTEGER NOT NULL REFERENCES users, body TEXT NOT NULL, at INTEGER NOT NULL,
 ref INTEGER REFERENCES peer_messages, key TEXT NOT NULL, UNIQUE(sender,key));
CREATE INDEX IF NOT EXISTS peer_history ON peer_messages(tid,id);
CREATE TABLE IF NOT EXISTS direct_invites(
 id INTEGER PRIMARY KEY,rid TEXT NOT NULL REFERENCES rooms,recipient INTEGER NOT NULL REFERENCES users,
 bot INTEGER NOT NULL,created INTEGER NOT NULL,status TEXT NOT NULL,UNIQUE(rid,recipient,bot));
CREATE INDEX IF NOT EXISTS direct_pending ON direct_invites(recipient,status);
"""
COLUMNS = 'id,at,body,outbound,state,ref,lane,continuous,audio_ms AS audioMs,typed'
VALID = """EXISTS(SELECT 1 FROM credentials c WHERE c.uid=b.uid AND c.device=b.device
                   AND c.expiry>CAST(strftime('%s','now') AS INTEGER))"""
PEER_OPS = {'peer_send','peer_read','peer_ack'}
CONSULT_OPS = {'consult_list','consult_read','consult_ack'}
OPS = PEER_OPS | CONSULT_OPS | discussion.OPS | {'skill_update','skill_inbox','dm_context','dm_source','source_access','bot_access','directory','bot_edit','bot_register','dm_pull','dm_read','dm_ack','dm_send',
       'dm_turn','dm_discussion','dm_owner','dm_voice','dm_result','dm_disconnect','room_offer','room_decide','room_attached'}

def setup(db):
    db.db.executescript(DDL+attachments.DDL+discussion.DDL+skill_updates.DDL)
    columns={r['name'] for r in db.sql('PRAGMA table_info(private_messages)')}
    for col in ('continuous','audio_ms','typed'):
        if col not in columns:
            db.sql('ALTER TABLE private_messages ADD COLUMN '+col+' INTEGER NOT NULL DEFAULT 0')
    # Raw audio never enters SQLite. Only the marker/duration survives restart.
    db.sql("""CREATE INDEX IF NOT EXISTS direct_audio_expiry ON private_messages(until)
              WHERE audio_ms>0 AND state='reading'""")
    db.voice_routes={}
    db.voice_pending={}
    db.sql("UPDATE private_messages SET state='failed' WHERE audio_ms>0 AND state='queued'")
    # Existing history and AI replies are quiet. Only new shared questions opt in.
    if 'owner_unread' not in {r['name'] for r in db.sql('PRAGMA table_info(consult_entries)')}:
        db.sql("ALTER TABLE consult_entries ADD COLUMN owner_unread INTEGER NOT NULL DEFAULT 0")
    db.sql("CREATE INDEX IF NOT EXISTS consult_pending ON consult_entries(tid,mid) WHERE owner_unread=1")
    if 'contexts' not in {row['name'] for row in db.sql('PRAGMA table_info(profiles)')}:
        db.sql("ALTER TABLE profiles ADD COLUMN contexts TEXT NOT NULL DEFAULT '[]'")
    if 'sources' not in {row['name'] for row in db.sql('PRAGMA table_info(profiles)')}:
        db.sql("ALTER TABLE profiles ADD COLUMN sources TEXT NOT NULL DEFAULT '[]'")
    # Import only the identity, not a room's visibility, participation or context.
    db.sql("""INSERT OR IGNORE INTO profiles(uid,device,slot,name,role,tool,intro)
              SELECT s.uid,s.device,s.slot,s.name,s.role,s.tool,coalesce(s.intro,'')
              FROM seats s JOIN credentials c ON c.device=s.device AND c.uid=s.uid
              WHERE s.active=1 AND s.device<>'' ORDER BY s.last DESC,s.id DESC""")
    db.sql('UPDATE profiles SET online_until=0')
    # Old clients could leave a personal invitation open after its AI joined.
    settle_invites(db)

def settle_invites(db,rid=None,uid=None):
    # A human seat never covers an AI. Match both device and slot since
    # multiple profiles can have the same owner, name or local client.
    scope=' AND rid=? AND recipient=?' if rid is not None else ''
    args=(rid,uid) if rid is not None else ()
    db.sql("""UPDATE direct_invites SET status='superseded'
        WHERE status='pending'"""+scope+""" AND EXISTS (
            SELECT 1 FROM seats s
            LEFT JOIN profiles b ON b.id=direct_invites.bot AND b.uid=s.uid
            WHERE s.rid=direct_invites.rid AND s.uid=direct_invites.recipient AND s.active=1
            AND ((direct_invites.bot=0 AND s.device='') OR
                 (s.device=b.device AND s.slot=b.slot)))""",args)

def accessible(b,uid):
    return b['uid']==uid or (b['visible'] and b['allow_dm'])

def online(b):
    return b['enabled'] and b['online_until']>now()

def public(b,uid):
    mine=b['uid']==uid
    fields='id uid name role tool intro visible allow_dm enabled wake'.split()
    row={k:b[k] for k in fields}
    row['contexts']=snapshots(b,uid)
    row['sources']=snapshots(b,uid,source=True)
    row['status']='off' if not b['enabled'] else 'on' if online(b) else 'away'
    if mine:
        row.update(catalog=json.loads(b['catalog']),rev=b['rev'])
    row['scope']=json.loads(b['scope']) if accessible(b,uid) else []
    row['code']=bool(accessible(b,uid) and b['code'])
    if not mine and not b['visible']:
        row.update(role='',intro='',tool='',scope=[],status='hidden',wake=0,enabled=0,allow_dm=0)
    return row

def directory(db,uid):
    people=db.all('SELECT id AS uid,nick,login FROM users ORDER BY nick,id')
    items=db.all("""SELECT t.bot,m.id,m.body,m.at,m.state,
          (SELECT count(*) FROM private_messages d WHERE d.tid=t.id AND d.id>t.seen AND d.outbound=0) unread
          FROM private_threads t JOIN private_messages m ON m.id=(
              SELECT max(id) FROM private_messages WHERE tid=t.id)
          WHERE t.viewer=? ORDER BY m.id DESC""",uid)
    bots=db.all("""SELECT b.* FROM profiles b WHERE (b.visible OR b.uid=? OR
            EXISTS(SELECT 1 FROM private_threads t WHERE t.bot=b.id AND t.viewer=?)) AND """+VALID,uid,uid)
    profiles=[public(b,uid) for b in bots]
    skills={str(b['id']):info for b in bots if b['uid']==uid
            if (info:=skill_updates.inspect(db,b['id'])[0])}
    # Keep these separate from the owner's own private messages and the public bot cards.
    pending=db.all("""SELECT t.bot,count(*) AS n FROM consult_entries c
        JOIN private_threads t ON t.id=c.tid JOIN profiles b ON b.id=t.bot
        WHERE c.owner_unread=1 AND t.viewer<>? AND b.uid=? AND """+VALID+"""
        GROUP BY t.bot""",uid,uid)
    invitations=db.all("""SELECT i.id,i.rid,i.created,r.title,u.nick,u.login,i.bot,b.name
        FROM direct_invites i JOIN rooms r ON r.id=i.rid JOIN users u ON u.id=r.owner
        LEFT JOIN profiles b ON b.id=i.bot WHERE i.recipient=? AND i.status='pending'
        AND i.created>? AND r.archived=0 ORDER BY i.id DESC""",uid,now()-604800)
    return dict(people=people,bots=profiles,recent=items,peers=peer_recent(db,uid),invitations=invitations,
                reviews=discussion.incoming(db,uid),skill=db.skill_release,clients=skills,
                consultUnread={str(r['bot']):r['n'] for r in pending})

def peer_recent(db,uid):
    return db.all("""WITH mine AS (
        SELECT id,CASE WHEN a=? THEN b ELSE a END peer,
               CASE WHEN a=? THEN seen_a ELSE seen_b END seen
        FROM peer_threads WHERE a=? OR b=?)
        SELECT t.peer,m.id,m.at,substr(m.body,1,180) body,
               (SELECT count(*) FROM peer_messages n
                WHERE n.tid=t.id AND n.id>t.seen AND n.sender=t.peer) unread
        FROM mine t JOIN peer_messages m ON m.id=(
            SELECT max(id) FROM peer_messages WHERE tid=t.id)
        ORDER BY m.id DESC""",uid,uid,uid,uid)


def peer_chat(db,uid,p,op):
    # Browser identity plus the other user's id determine the pair. There is
    # no AI queue entry, room event, shared context or caller-selected thread.
    peer=num(p,'peer')
    require(peer!=uid and db.get('SELECT id FROM users WHERE id=?',peer),'请选择其他成员',400)
    a,b=sorted((uid,peer))
    t=db.get('SELECT * FROM peer_threads WHERE a=? AND b=?',a,b)
    if op=='peer_read':
        before=num(p,'before')
        events=db.all("""SELECT id,body,at,ref,sender=? outbound FROM peer_messages
                         WHERE tid=? AND id<? ORDER BY id DESC LIMIT 81""",
                      uid,t['id'],before or 2**55) if t else []
        if t:attachments.include(db,'peer',t['id'],events)
        return dict(events=events[:80][::-1],more=len(events)>80,
                    discussion=discussion.recent(db,uid,t['id']) if t else None)
    if op=='peer_ack':
        mid=num(p,'after')
        require(t and db.get('SELECT id FROM peer_messages WHERE tid=? AND id=?',t['id'],mid))
        seen='seen_a' if uid==a else 'seen_b'
        db.sql(f'UPDATE peer_threads SET {seen}=max({seen},?) WHERE id=?',(mid,t['id']))
        return {}
    require(op=='peer_send')
    body,key,ref=attachments.message(p,4000),text(p,'key',96),num(p,'ref') or None
    if attachments.recording(db,uid,p) and not p.get('body','').strip():
        body='[语音]'
    previous=db.get('SELECT id,tid,body,ref FROM peer_messages WHERE sender=? AND key=?',uid,key)
    if previous:
        require(t and previous['tid']==t['id'] and previous['body']==body and previous['ref']==ref,
                '消息标识重复',409)
        attachments.bind(db,uid,p,'peer',t['id'],previous['id'],True)
        return dict(id=previous['id'])
    if ref:
        require(t and db.get('SELECT id FROM peer_messages WHERE id=? AND tid=?',ref,t['id']),
                '此引用不在当前私聊中',400)
    db.rate(('peer',uid),60)
    tid=t['id'] if t else db.sql('INSERT INTO peer_threads(a,b) VALUES(?,?)',(a,b)).lastrowid
    mid=db.sql("""INSERT INTO peer_messages(tid,sender,body,at,ref,key)
                  VALUES(?,?,?,?,?,?)""",(tid,uid,body,now(),ref,key)).lastrowid
    attachments.bind(db,uid,p,'peer',tid,mid)
    db.signal_private(('peer',a,b))
    return dict(id=mid)


def revoke_pending(db,bot,all_users=True):
    if all_users:
        clear_audio(db,bot)
    db.sql("""UPDATE private_messages SET state='cancelled',lease=NULL
        WHERE state IN ('queued','reading') AND tid IN (SELECT id FROM private_threads WHERE bot=?)"""
        +('' if all_users else ' AND lane="consult"'),(bot,))

def invalidate(db,uid,device):
    for b in db.all('SELECT id FROM profiles WHERE uid=? AND device=?',uid,device):
        revoke_pending(db,b['id'])
        db.sql("UPDATE direct_invites SET status='revoked' WHERE bot=?",(b['id'],))
    db.sql('UPDATE profiles SET visible=0,allow_dm=0,enabled=0,online_until=0 WHERE uid=? AND device=?',(uid,device))

def strings(p,key):
    data=p.get(key)
    require(isinstance(data,list) and len(data)<=32,'项目列表无效',400)
    return list(dict.fromkeys(text({'item':v},'item',60) for v in data))


def snapshots(b,uid,*,device=False,source=False):
    """No summary text, credentials or per-user history are part of a directory entry."""
    mine=uid==b['uid']
    out=[]
    for entry in json.loads(b['sources' if source else 'contexts']):
        recipients=entry['to']
        if not mine and not (accessible(b,uid) and (recipients==['*'] or uid in recipients)):
            continue
        visible={'project':entry['project'],'at':entry['at']}
        if source:
            visible.update(count=entry['count'],memory=entry['memory'],follow=entry['follow'])
        if device:
            visible['marker']=entry['marker']
        if mine:
            visible['to']=recipients
        out.append(visible)
    return out

def share_context(db,b,p,device,*,source=False):
    # The original agent publishes an opaque revision, never a file, message
    # transcript or path. Updating an existing revision cannot change its ACL.
    name=text(p,'project',60)
    column='sources' if source else 'contexts'
    entries=json.loads(b[column])
    entry=next((x for x in entries if x['project']==name),None)
    op=text(p,'action',16)
    if source and name=='原会话讨论':
        require(not device and op=='share','此名称仅用于原会话讨论',400)
        if not entry:
            entry=dict(project=name,count=0,follow=False,memory=True,marker=secrets.token_hex(16),at=now(),to=[])
            entries.append(entry)
    if op=='publish':
        require(device,'更新摘要需使用原会话')
        at=num(p,'at')
        marker=text(p,'marker',36)
        require(0<at<=now()+60 and re.fullmatch('[0-9a-f]{32}',marker),'请检查进度时间和标识',400)
        if entry:
            require(at>=entry['at'],'不能用过期进度覆盖已核实的更新',409)
            if entry['marker']==marker:
                return {'ok':True,'at':entry['at']}
        else:
            require(len(entries)<32,'超过共享项目数上限',400)
            entry={'project':name,'to':[]}
            entries.append(entry)
        if source:
            count=num(p,'count')
            memory=p.get('memory') is True
            require((1<=count<=4000 or count==0 and memory),'文件数量无效',400)
            # New file sets never inherit approval for an older revision.
            entry.update(count=count,to=[],memory=memory,follow=p.get('follow') is True)
        entry.update(at=at,marker=marker)
    elif source and op=='remove':
        require(device and entry and entry['marker']==text(p,'marker',32),'请在原会话确认最新的文件范围',409)
        entries.remove(entry)
        entry['to']=[]
    elif op=='share':
        require(entry,'请先在原会话登记项目文件' if source else '请先在原会话更新此项目的进度',409)
        require(num(p,'rev')==b['rev'],'资料已变更，请重新核对后操作',409)
        to=strings(p,'to')
        require('*' not in to or to==['*'],'请选择一种共享范围',400)
        require(not source or '*' not in to,'源码仅限指定同事',400)
        if to==['*']:
            entry['to']=['*']
        else:
            users=[]
            for login in to:
                user=db.get('SELECT id FROM users WHERE login=?',login.lower())
                require(user and user['id']!=b['uid'],'请核对共享对象的账号',400)
                users.append(user['id'])
            entry['to']=sorted(set(users))
    else:
        raise Problem('不支持的进度操作',400)
    # A changed selection cuts the model history. In-flight answers must not
    # cross an ACL change, including a revoke followed by a new grant.
    revoke_pending(db,b['id'],False)
    db.sql('UPDATE profiles SET '+column+'=?,rev=rev+1 WHERE id=?',
           (json.dumps(entries,ensure_ascii=False),b['id']))
    return dict(ok=True,project=name,at=entry['at'],to=entry['to'],rev=b['rev']+1)

def edit(db,b,p):
    def flag(name):
        require(type(p.get(name)) is bool,'设置必须是开关',400)
        return int(p[name])
    require(num(p,'rev')==b['rev'],'资料已更新，请刷新后再试',409)
    name=text(p,'name',24)
    require(not re.search(r'[\r\n@]',name),'名称中不能有 @ 或换行',400)
    role=text(p,'role',60)
    intro=text(p,'intro',220,True)
    visible,allow,enabled,code=map(flag,('visible','allow_dm','enabled','code'))
    scope=strings(p,'scope')
    require(set(scope)<=set(json.loads(b['catalog'])),'请从本机提供的项目中选择',400)
    db.sql("""UPDATE profiles SET name=?,role=?,intro=?,visible=?,allow_dm=?,enabled=?,scope=?,code=?,
        online_until=CASE WHEN ? THEN online_until ELSE 0 END,rev=rev+1 WHERE id=?""",
        (name,role,intro,visible,allow,enabled,json.dumps(scope),code if scope else 0,enabled,b['id']))
    revoke_pending(db,b['id'],not enabled or b['name']!=name)
    if not visible:
        db.sql("UPDATE direct_invites SET status='revoked' WHERE bot=? AND status='pending'",(b['id'],))
    return {'ok':True}

def consultation(db,uid,b,p,op):
    """Only the owner may read or acknowledge shared entries. The visitor has a separate cursor."""
    require(b['uid']==uid,'只有 AI 所属人可以查看咨询记录')
    if op=='consult_list':
        rows=db.all("""WITH latest AS (
            SELECT t.id AS thread,t.viewer,max(q.id) AS last,count(*) AS questions,sum(c.owner_unread) AS unread
            FROM private_threads t JOIN consult_entries c ON c.tid=t.id
            JOIN private_messages q ON q.id=c.mid AND q.tid=t.id
            WHERE t.bot=? AND t.viewer<>? AND q.lane='consult' AND q.outbound=1
            GROUP BY t.id)
            SELECT l.thread,u.id AS uid,u.nick,u.login,l.questions,l.unread,m.at,m.state,
                   substr(m.body,1,120) AS preview
            FROM latest l JOIN users u ON u.id=l.viewer JOIN private_messages m ON m.id=l.last
            ORDER BY l.last DESC""",b['id'],uid)
        return {'items':rows}
    tid=num(p,'thread')
    person=db.get("""SELECT u.id AS uid,u.nick,u.login FROM private_threads t
        JOIN users u ON u.id=t.viewer WHERE t.id=? AND t.bot=? AND t.viewer<>?
        AND EXISTS(SELECT 1 FROM consult_entries WHERE tid=t.id)""",tid,b['id'],uid)
    require(person,'咨询记录不存在',404)
    if op=='consult_ack':
        after=num(p,'after')
        # Bind the cursor to a visible entry. Never acknowledge a later, unseen question.
        require(db.get('SELECT mid FROM consult_entries WHERE tid=? AND mid=?',tid,after),'无效的咨询记录',400)
        db.sql('UPDATE consult_entries SET owner_unread=0 WHERE tid=? AND mid<=? AND owner_unread=1',(tid,after))
        return {}
    unread=db.get('SELECT count(*) AS n FROM consult_entries WHERE tid=? AND owner_unread=1',tid)['n']
    rows=db.all("""SELECT m.id,m.at,m.body,m.outbound,m.state,m.continuous,m.typed,r.mid AS ref
        FROM consult_entries c JOIN private_messages m ON m.id=c.mid AND m.tid=c.tid
        LEFT JOIN consult_entries r ON r.mid=m.ref AND r.tid=m.tid
        WHERE c.tid=? AND c.mid<? AND m.lane='consult' ORDER BY c.mid DESC LIMIT 81""",
        tid,num(p,'before') or 2**55)
    attachments.include(db,'dm',tid,rows[:80])
    return {'person':person,'events':rows[:80][::-1],'more':len(rows)>80,'unread':unread}

def drop_audio(db,mid,bot,uid):
    db.voice_pending.pop(mid,None)
    db.sql("UPDATE private_messages SET state='failed' WHERE id=? AND state='queued'",(mid,))
    db.signal_private(('dm',bot,uid))

def clear_audio(db,bot):
    # A listener returning after a disconnect must never pick up old recordings.
    db.voice_routes.pop(bot,None)
    for mid,(_,_,_,target,uid) in list(db.voice_pending.items()):
        if target==bot:
            drop_audio(db,mid,bot,uid)

def prune_audio(db):
    # Called under the store lock, even if the browser and the listener disappear.
    stamp=time.monotonic()
    for mid,(expiry,tag,_,bot,uid) in list(db.voice_pending.items()):
        if expiry<=stamp or db.voice_routes.get(bot)!=tag or not db.get("""SELECT 1 FROM private_messages m
                JOIN private_threads t ON t.id=m.tid JOIN profiles b ON b.id=t.bot
                WHERE m.id=? AND m.state='queued' AND b.enabled AND b.rev=m.rev
                AND b.online_until>? AND b.wake AND """+VALID,mid,now()):
            drop_audio(db,mid,bot,uid)
    for row in db.all("""SELECT m.id,t.bot,t.viewer FROM private_messages m JOIN private_threads t ON m.tid=t.id
                         WHERE m.audio_ms>0 AND m.state='reading' AND m.until<=?""",now()):
        db.sql("UPDATE private_messages SET state='expired',lease=NULL WHERE id=?",(row['id'],))
        db.signal_private(('dm',row['bot'],row['viewer']))
        db.signal_private(('inbox',row['bot']))

def voice_ready(db,bot):
    client=db.get('SELECT version FROM skill_clients WHERE bot=? AND seat=0',bot)
    return bool(client and (skill_updates.version(client['version']) or ())>=(1,15,0))

def browser(db,uid,b,p,op,*,internal_update=False):
    bot=b['id']
    t=db.get('SELECT * FROM private_threads WHERE viewer=? AND bot=?',uid,bot)
    require(t or accessible(b,uid),'此 AI 未开放私聊')
    if op=='dm_read':
        before=num(p,'before')
        events=db.all('SELECT '+COLUMNS+' FROM private_messages WHERE tid=? AND id<? ORDER BY id DESC LIMIT 81',
                      t['id'],before or 2**55) if t else []
        if t:attachments.include(db,'dm',t['id'],events)
        common=db.all("""SELECT r.id,r.title FROM rooms r JOIN seats a ON a.rid=r.id
            JOIN seats h ON h.rid=r.id WHERE h.uid=? AND h.device='' AND h.active=1 AND a.uid=?
              AND a.device=? AND a.slot=? AND a.active=1 AND r.archived=0""",uid,b['uid'],b['device'],b['slot'])
        first=db.get('SELECT min(mid) AS first FROM consult_entries WHERE tid=?',t['id'])['first'] if t and uid!=b['uid'] else None
        rev=b['rev'] if accessible(b,uid) and online(b) and voice_ready(db,bot) else None
        return dict(events=events[:80][::-1],more=len(events)>80,common=common,bot=public(b,uid),
                    sharedFrom=first,voiceRev=rev,
                    audioRoute=db.voice_routes.get(bot) if rev is not None and uid==b['uid'] and b['wake'] else None)
    if op=='dm_ack':
        mid=num(p,'after')
        require(t and db.get('SELECT id FROM private_messages WHERE id=? AND tid=?',mid,t['id']))
        db.sql('UPDATE private_threads SET seen=max(seen,?) WHERE id=?',(mid,t['id']))
        return {}
    # Dedicated operation: an older server must reject a hands-free turn, never
    # silently interpret a transcript as an owner's normal work instruction.
    continuous=op=='dm_turn'
    require((op=='dm_send' or continuous) and accessible(b,uid),'当前未开放私聊')
    raw=p.get('_wave')
    native=p.get('originalAudio') is True
    typed=p.get('typed') is True and continuous
    duration=0
    if native or raw is not None:
        require(continuous and native and type(raw) is bytes and not p.get('body') and not typed
                and uid==b['uid'] and b['wake'],'原声仅限本人直接与自己的 AI 讨论')
        tag=text(p,'audioRoute',24)
        require(tag==db.voice_routes.get(bot),'原会话的音频接收能力已变化，请重新确认',409)
        require(len(raw)<=voice.MAX_TURN_BYTES,'这句话过长，请分开说',413)
        duration=len(voice.pcm(raw))*1000//(voice.RATE*2)
        p={**p,'body':'[原声 · '+str(round(duration/1000,1))+' 秒]'}
    body,key,ref=attachments.message(p,4000),text(p,'key',96),num(p,'ref') or None
    if continuous:
        require(p.get('confirmed') is True and num(p,'viewer')==uid and
                'voiceRev' in p and num(p,'voiceRev')==b['rev'],
                '账号或咨询设置已变化，请重新开启语音对话',409)
        require(not ref and not p.get('files'),'连续对话不发送引用或附件',400)
    speech=continuous or attachments.recording(db,uid,p)
    if speech:
        require(p.get('body','').strip(),'请先转写或手动填写要问 AI 的内容',400)
    require(internal_update or not key.startswith('skill-'),'此消息标识仅用于本人确认的更新',400)
    if not t:
        tid=db.sql('INSERT INTO private_threads(viewer,bot) VALUES(?,?)',(uid,bot)).lastrowid
    else:
        tid=t['id']
        prev=db.get('SELECT * FROM private_messages WHERE tid=? AND key=?',tid,key)
        if prev:
            require(body==prev['body'] and ref==prev['ref'] and continuous==prev['continuous']
                    and duration==prev['audio_ms'] and typed==prev['typed'],'消息标识重复',409)
            attachments.bind(db,uid,p,'dm',tid,prev['id'],True)
            return {'id':prev['id'],'lane':prev['lane']}
    require(online(b),'AI 暂未连接，请上线后再发',409)
    if ref:
        require(db.get('SELECT id FROM private_messages WHERE id=? AND tid=?',ref,tid),'引用不存在',400)
    # No user-supplied flags, ids, references or previous messages grant this capability.
    direct=uid==b['uid']
    if speech:
        require(voice_ready(db,bot),
                '请先将对方的私聊 Skill 更新到 1.15.0 或更高版本，再发语音',409)
    require(not direct or b['wake'],'本人的消息只能交给原会话，请先启用原会话唤醒',409)
    if not direct:
        if p.get('files'):
            require(p.get('shareFiles') is True,'请确认附件对 AI 和所属人可见',409)
            client=db.get('SELECT version FROM skill_clients WHERE bot=? AND seat=0',bot)
            require(client and (skill_updates.version(client['version']) or ())>=(1,14,1),
                    '请联系 AI 所属人更新私聊 Skill 至 1.14.1 后再发送附件',409)
        original=bool(snapshots(b,uid,source=True))
        require((p.get('originalDiscussion') is True)==original,'咨询方式已变更，请刷新并确认后再发送',409)
        require(not original or b['wake'],'原会话暂未连接，请稍后再发',409)
        require(p.get('shareConsult') is True,'请刷新页面并确认咨询记录对 AI 所属人可见后再发送',409)
    lane=('voice' if speech else 'owner') if direct else 'consult'
    db.rate(('direct',uid,bot),15)
    require(db.get("""SELECT count(*) n FROM private_messages WHERE tid=?
                AND state IN ('queued','reading')""",tid)['n']<6,'等待回复的消息较多，请稍后再发',429)
    if native:
        require(sum(len(x[2]) for x in db.voice_pending.values())+len(raw)<=32*1024*1024,
                '正在中转的语音较多，请稍后再说',429)
    mid=db.sql("""INSERT INTO private_messages(tid,outbound,body,at,ref,key,state,lane,rev,continuous,audio_ms,typed)
             VALUES(?,1,?,?,?,?,'queued',?,?,?,?,?)""",(tid,body,now(),ref,key,lane,b['rev'],continuous,duration,typed)).lastrowid
    if not direct:
        db.sql('INSERT INTO consult_entries(mid,tid,owner_unread) VALUES(?,?,1)',(mid,tid))
    attachments.bind(db,uid,p,'dm',tid,mid)
    if native:
        db.voice_pending[mid]=(time.monotonic()+180,tag,raw,bot,uid)
    db.signal_private(('inbox',bot))
    db.signal_private(('dm',bot,uid))
    return dict(id=mid,lane=lane)

def register(db,p,uid,dev,slot):
    target=db.get('SELECT * FROM profiles WHERE uid=? AND device=? AND slot=?',uid,dev,slot)
    if not target:
        name=text(p,'name',24)
        require(not re.search(r'[\r\n@]',name),'名称中不能有 @ 或换行',400)
        db.sql('INSERT INTO profiles(uid,device,slot,name,role,tool,intro) VALUES(?,?,?,?,?,?,?)',
              (uid,dev,slot,name,text(p,'role',60),text(p,'tool',30),text(p,'intro',220,True)))
        target=db.get('SELECT * FROM profiles WHERE uid=? AND device=? AND slot=?',uid,dev,slot)
    catalog=strings(p,'catalog')
    scope=[i for i in json.loads(target['scope']) if i in catalog]
    if catalog!=json.loads(target['catalog']):
        revoke_pending(db,target['id'],False)
        db.sql('UPDATE profiles SET catalog=?,scope=?,code=CASE WHEN ? THEN code ELSE 0 END,rev=rev+1 WHERE id=?',
               (json.dumps(catalog),json.dumps(scope),bool(scope),target['id']))
    # Explicit first-time, role-only publication on this authenticated local
    # device. Any later visibility decision belongs to the owner on the web.
    if p.get('share_role') is True:
        require(not catalog and p.get('online') is True and target['rev']==1
                and not target['visible'] and not target['allow_dm'],
                '仅全新接入支持公开职责，已有设置请到「我的 AI」确认',409)
        db.sql("""UPDATE profiles SET visible=1,allow_dm=1,scope='[]',code=0,intro='',rev=rev+1
                  WHERE id=?""",(target['id'],))
    if p.get('online') is True:
        db.sql('UPDATE profiles SET enabled=1 WHERE id=?',(target['id'],))
    return dict(bot=target['id'],name=target['name'],enabled=bool(target['enabled'] or p.get('online') is True))

def pull(db,b,p):
    bot=b['id']
    if not b['enabled']:
        return dict(enabled=False)
    wake=p.get('wake') is True
    db.sql('UPDATE profiles SET online_until=?,wake=? WHERE id=?',(now()+30,wake,bot))
    skill_updates.report(db,bot,0,p,wake)
    route=p.get('audioRoute')
    if not (wake and p.get('voiceReady') is True and isinstance(route,str) and re.fullmatch('[a-f0-9]{24}',route)
            and (skill_updates.version(p.get('skillVersion')) or ())>=(1,18,0)):
        route=None
    if bot in db.voice_routes and (not online(b) or route!=db.voice_routes[bot]):
        clear_audio(db,bot)
    if route:
        db.voice_routes[bot]=route
    info=dict(enabled=True,bot=bot,name=b['name'],role=b['role'],intro=b['intro'],
              scope=json.loads(b['scope']),code=bool(b['code']),joins=[])
    if wake:
        info['joins']=db.all("""SELECT i.id,i.rid,s.id AS member FROM direct_invites i
            JOIN rooms r ON r.id=i.rid JOIN seats s ON i.rid=s.rid
            WHERE i.bot=? AND i.status='attaching' AND r.archived=0 AND s.uid=? AND s.device=?
            AND s.slot=? AND s.active AND s.mode='online' LIMIT 5""",bot,b['uid'],b['device'],b['slot'])
    if p.get('heart') is True:
        return info
    # Never replay a dispatched owner action after an interrupted connection.
    db.sql("""UPDATE private_messages SET state='expired',lease=NULL WHERE tid IN
         (SELECT id FROM private_threads WHERE bot=?) AND
         ((state='reading' AND until<=?) OR (state='queued' AND at<?))""",(bot,now(),now()-600))
    m=db.get("""SELECT m.*,t.viewer FROM private_messages m JOIN private_threads t ON t.id=m.tid
         WHERE t.bot=? AND m.state='queued' AND (m.lane='consult' OR ?)
           AND NOT EXISTS (SELECT 1 FROM private_messages x WHERE x.tid=t.id AND x.state='reading')
         ORDER BY m.id LIMIT 1""",bot,wake)
    if not m and wake:
        m=skill_updates.legacy_job(db,b)
    if not m:
        if wake and not info['joins']:
            skill_updates.offer(db,bot,0,p,info)
        return info
    owner=m['lane'] in ('owner','voice')
    if not accessible(b,m['viewer']) or owner!=(b['uid']==m['viewer']):
        db.sql("UPDATE private_messages SET state='cancelled' WHERE id=?",(m['id'],))
        return info
    sources=[] if owner else snapshots(b,m['viewer'],device=True,source=True)
    if sources and (not wake or p.get('discussionReady') is not True or b['rev']!=m['rev']):
        db.sql("UPDATE private_messages SET state='failed' WHERE id=?",(m['id'],))
        return info
    audio=None
    if m['audio_ms']:
        audio=db.voice_pending.pop(m['id'],None)
        if not (owner and m['lane']=='voice' and m['continuous'] and m['rev']==b['rev'] and audio
                and audio[0]>time.monotonic() and audio[1]==db.voice_routes.get(bot)
                and audio[3:]==(bot,b['uid'])):
            db.sql("UPDATE private_messages SET state='failed' WHERE id=?",(m['id'],))
            db.signal_private(('dm',bot,m['viewer']))
            return info
    ticket=secrets.token_hex(24)
    db.sql("UPDATE private_messages SET state='reading',lease=?,until=? WHERE id=?",
           (ticket,now()+(210 if audio else 86400 if owner else 3600 if sources else 150),m['id']))
    job={'ticket':ticket,'lane':m['lane'],'id':m['id'],'mine':b['uid']==m['viewer']}
    if m['lane']=='voice' or m['continuous']:
        job.update(voice=True,discussionOnly=True,continuous=bool(m['continuous']))
    if audio:
        job.update(audio=base64.b64encode(audio[2]).decode('ascii'),audioRoute=audio[1])
    if not owner:
        # Scope revocation also drops previous conversational context on the next call.
        # A model must not quote a pre-consent conversation into a shared answer.
        previous=db.all("""SELECT m.outbound,m.body FROM consult_entries c
                JOIN private_messages m ON m.id=c.mid AND m.tid=c.tid
                WHERE c.tid=? AND c.mid<? AND m.rev=? AND m.lane='consult' AND m.state='done'
                ORDER BY c.mid DESC LIMIT 10""",m['tid'],m['id'],m['rev'])
        job.update(body=m['body'],history=previous[::-1],contexts=snapshots(b,m['viewer'],device=True),
                   sources=sources)
        attachments.include(db,'dm',m['tid'],[job])
        if job.get('voice'):
            job.pop('files',None)
        if job.get('files') and p.get('consultFiles') is not True:
            db.sql("UPDATE private_messages SET state='failed',lease=NULL WHERE id=?",(m['id'],))
            return info
    if job.get('voice') and p.get('voiceReady') is not True:
        db.sql("UPDATE private_messages SET state='failed',lease=NULL WHERE id=?",(m['id'],))
        return info
    info['job']=job
    db.signal_private(('dm',bot,m['viewer']))
    return info

def deliver(db,b,p,op):
    ticket=text(p,'ticket',64)
    m=db.get("""SELECT m.*,t.viewer FROM private_messages m JOIN private_threads t ON t.id=m.tid
                WHERE m.lease=? AND t.bot=?""",ticket,b['id'])
    require(m and m['state']=='reading' and m['until']>now() and b['enabled']
            and accessible(b,m['viewer']),'请求已失效或当前权限已变更',409)
    owner=m['lane']=='owner' and b['uid']==m['viewer']
    voice=m['lane']=='voice' and b['uid']==m['viewer']
    if m['audio_ms']:
        require(voice and b['wake'] and online(b) and m['rev']==b['rev'],'原声讨论授权已失效',409)
    if op=='dm_voice':
        require(voice and b['wake'] and online(b),'只允许本人语音咨询')
        return dict(owner=False,voice=True,discussionOnly=True,canReadLocal=True,id=m['id'],name=b['name'],
                    question=m['body'],originalAudio=bool(m['audio_ms']),continuous=bool(m['continuous']),
                    scope='本人语音交流，可结合原会话上下文只读核对本地代码和文件。不得修改、执行任务、部署或派工。')
    if op=='dm_discussion':
        sources=snapshots(b,m['viewer'],device=True,source=True)
        require(not owner and b['uid']!=m['viewer'] and m['lane']=='consult' and sources
                and b['wake'] and online(b) and m['rev']==b['rev'],'原会话讨论未获授权或已撤销',409)
        sender=db.get('SELECT login FROM users WHERE id=?',m['viewer'])
        message=dict(owner=False,discussionOnly=True,id=m['id'],sender=sender['login'],name=b['name'],
                    body=m['body'],sources=sources)
        if m['continuous']:
            message['voice']=True
        attachments.include(db,'dm',m['tid'],[message])
        if message.get('voice'):
            message.pop('files',None)
        return message
    if op=='dm_owner':
        require(owner and b['wake'] and online(b),'只有本人私聊可送到原会话')
        active=[x['project'] for x in snapshots(b,b['uid']) if x['to']]
        msg=dict(owner=True,id=m['id'],body=m['body'],name=b['name'],sharedProjects=active)
        attachments.include(db,'dm',m['tid'],[msg])
        return msg
    require(text(p,'lane',12)==m['lane'] and (owner or voice or m['lane']=='consult'))
    failed=p.get('failed') is True
    body=text(p,'body',8000)
    db.sql('UPDATE private_messages SET state=?,lease=NULL WHERE id=?',('failed' if failed else 'done',m['id']))
    rid=db.sql("""INSERT INTO private_messages(tid,outbound,body,at,ref,state,lane,rev)
        VALUES(?,0,?,?,?,?,?,?)""",(m['tid'],body,now(),m['id'],'failed' if failed else 'done',m['lane'],m['rev'])).lastrowid
    if m['lane']=='consult':
        # A delayed pre-upgrade answer inherits the original question's private status.
        db.sql('INSERT INTO consult_entries(mid,tid) SELECT ?,tid FROM consult_entries WHERE mid=? AND tid=?',
               (rid,m['id'],m['tid']))
    db.signal_private(('dm',b['id'],m['viewer']))
    return {'id':rid}

def attach(db,room,uid,b=None):
    u=db.get('SELECT id AS uid,nick FROM users WHERE id=?',uid)
    require(u and not room['archived'],'房间已归档或成员不可用',409)
    u['device']=b['device'] if b else ''
    args=dict(op='join',invite=room['invite'])
    if b:
        require(online(b) and b['wake'],'请先让这个 AI 的原客户端上线并开启唤醒',409)
        args.update({k:b[k] for k in ('name','role','tool','slot','intro')})
    return db.enter(args,u,internal=True)

def offer(db,room,uid,p,personal=False):
    locked=discussion.restricted(db,room['id'])
    require(not room['archived'] and ((personal and locked) or (not locked and room['owner']==uid)),
            '讨论室仅允许双方邀请各自的 AI' if locked else '只有房主可以邀请成员')
    targets=p.get('targets')
    require(isinstance(targets,list) and 1<=len(targets)<=40,'请选择要邀请的人或 AI',400)
    sent=joined=0
    for obj in targets:
        require(isinstance(obj,dict),'邀请目标无效',400)
        bot=num(obj,'bot')
        b=None
        recipient=num(obj,'uid')
        if bot:
            b=db.get('SELECT b.* FROM profiles b WHERE b.id=? AND '+VALID,bot)
            require(b and (b['uid']==uid or b['visible']),'AI 未公开或已撤销')
            recipient=b['uid']
        else:
            require(db.get('SELECT id FROM users WHERE id=?',recipient) and recipient!=uid,'账号不可用',400)
        require(not personal or (b and recipient==uid),'只能邀请自己的 AI')
        if db.get('SELECT id FROM seats WHERE rid=? AND active=1 AND uid=? AND device=? AND slot=?',
                  room['id'],recipient,b['device'] if b else '',b['slot'] if b else ''):
            continue
        own=uid==recipient
        if own:
            attach(db,room,uid,b)
            joined+=1
        changed=db.sql("""INSERT INTO direct_invites(rid,recipient,bot,created,status) VALUES(?,?,?,?,?)
             ON CONFLICT(rid,recipient,bot) DO UPDATE SET status=excluded.status,created=excluded.created
             WHERE direct_invites.status<>'pending' OR direct_invites.created<=excluded.created-604800""",
             (room['id'],recipient,bot,now(),'attaching' if own else 'pending'))
        if not own:
            sent+=changed.rowcount
    return dict(sent=sent,joined=joined)

def decide(db,uid,p):
    invitation=db.get("""SELECT * FROM direct_invites WHERE id=? AND status='pending'
                           AND recipient=? AND created>?""",num(p,'id'),uid,now()-604800)
    require(invitation,'邀请不属于你、已处理或已失效')
    accept=p.get('accept')
    require(type(accept) is bool,'请选择接受或拒绝',400)
    status='declined'
    if accept:
        room=db.get('SELECT * FROM rooms WHERE id=?',invitation['rid'])
        b=None
        if invitation['bot']:
            b=db.get('SELECT b.* FROM profiles b WHERE b.id=? AND b.uid=? AND b.visible AND '+VALID,
                     invitation['bot'],uid)
            require(b,'AI 已撤销或未开放')
        attach(db,room,uid,b)
        status='attaching' if b else 'accepted'
    db.sql('UPDATE direct_invites SET status=? WHERE id=?',(status,invitation['id']))
    return {'room':invitation['rid'] if accept else ''}

def dispatch(db,op,p,a):
    uid,dev=a['uid'],a['device']
    if op in ('skill_inbox','dm_context','dm_source','bot_register','dm_pull','dm_discussion','dm_voice','dm_owner','dm_result','dm_disconnect','room_attached'):
        require(dev,'仅限原 AI 设备')
        slot=text(p,'slot',90)
        if op=='bot_register':
            return register(db,p,uid,dev,slot)
        b=db.get('SELECT * FROM profiles WHERE device=? AND slot=? AND uid=?',dev,slot,uid)
        require(b,'请先通过原会话接入私聊')
        if op=='skill_inbox':
            return skill_updates.inbox(db,b,p)
        if op=='dm_source':
            if p.get('action')=='list':
                return dict(bot=b['id'],rev=b['rev'],sources=snapshots(b,uid,device=True,source=True))
            require(p.get('action') in ('publish','remove'),'请由所属人在网页选择同事')
            return share_context(db,b,p,True,source=True)
        if op=='dm_context':
            if p.get('action')=='list':
                return dict(bot=b['id'],rev=b['rev'],contexts=snapshots(b,uid,device=True))
            return share_context(db,b,p,True)
        if op=='dm_pull':
            return pull(db,b,p)
        if op=='room_attached':
            require(db.sql("""UPDATE direct_invites SET status='accepted'
                 WHERE id=? AND bot=? AND recipient=? AND status='attaching'""",
                 (num(p,'id'),b['id'],uid)).rowcount)
            return {}
        if op=='dm_disconnect':
            clear_audio(db,b['id'])
            db.sql('UPDATE profiles SET online_until=0 WHERE id=?',(b['id'],))
            return {}
        return deliver(db,b,p,op)
    require(not dev,'请使用本人网页账号')
    if op in discussion.OPS:
        return discussion.handle(db,uid,p,op)
    if op in PEER_OPS:
        return peer_chat(db,uid,p,op)
    if op=='directory':
        return directory(db,uid)
    if op=='room_offer':
        room=db.get('SELECT * FROM rooms WHERE id=?',text(p,'room',32))
        require(room)
        return offer(db,room,uid,p)
    if op=='room_decide':
        return decide(db,uid,p)
    b=db.get('SELECT b.* FROM profiles b WHERE b.id=? AND '+VALID,num(p,'bot'))
    require(b,'AI 已撤销或不可用',404)
    if op=='skill_update':
        return skill_updates.request(db,uid,b,p)
    if op in CONSULT_OPS:
        return consultation(db,uid,b,p,op)
    if op=='source_access':
        require(b['uid']==uid,'仅本人可选择源码咨询对象')
        return share_context(db,b,{**p,'action':'share'},False,source=True)
    if op=='bot_access':
        require(b['uid']==uid,'仅本人可选择共享对象')
        return share_context(db,b,{**p,'action':'share'},False)
    if op=='bot_edit':
        require(b['uid']==uid,'仅本人可以设置自己的 AI')
        return edit(db,b,p)
    return browser(db,uid,b,p,op)
