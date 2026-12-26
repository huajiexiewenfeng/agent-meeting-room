"""A shared room exists only after both human participants approve its sources."""
import json
from rooms import now, text, num, require
import attachments

DDL="""
CREATE TABLE IF NOT EXISTS discussions(
 id INTEGER PRIMARY KEY, tid INTEGER NOT NULL REFERENCES peer_threads, creator INTEGER NOT NULL REFERENCES users,
 reviewer INTEGER NOT NULL REFERENCES users,key TEXT NOT NULL,title TEXT NOT NULL,changed INTEGER NOT NULL,
 rev INTEGER NOT NULL DEFAULT 1,state TEXT NOT NULL DEFAULT 'pending',picks TEXT NOT NULL,
 ai_a TEXT NOT NULL DEFAULT '[]',ai_b TEXT NOT NULL DEFAULT '[]',rid TEXT UNIQUE REFERENCES rooms,
 UNIQUE(creator,key));
CREATE UNIQUE INDEX IF NOT EXISTS one_discussion_pending ON discussions(tid) WHERE state='pending';
CREATE INDEX IF NOT EXISTS discussion_review ON discussions(reviewer,state);
CREATE INDEX IF NOT EXISTS discussion_latest ON discussions(tid,id);
"""
OPS={'discuss_start','discuss_review','discuss_cancel','discuss_info','discuss_add'}
WEEK=7*86400


def restricted(db,rid):
    return bool(db.get("SELECT id FROM discussions WHERE rid=?",rid))


def incoming(db,uid):
    return db.all("""SELECT d.id,d.title,d.rev,t.a+t.b-? AS peer FROM discussions d
      JOIN peer_threads t ON t.id=d.tid WHERE d.reviewer=? AND d.state='pending' AND d.changed>?
      ORDER BY d.changed DESC""",uid,uid,now()-WEEK)


def recent(db,uid,tid):
    item=db.get("""SELECT d.id,d.title,d.rev,d.state,d.reviewer,d.rid FROM discussions d
        WHERE d.tid=? AND ((d.state='pending' AND d.changed>?) OR
        EXISTS(SELECT 1 FROM seats s WHERE s.rid=d.rid AND s.uid=? AND s.device='' AND s.active))
        ORDER BY d.id DESC LIMIT 1""",tid,now()-WEEK,uid)
    return item


def ids(p,key,limit):
    data=p.get(key,[])
    require(isinstance(data,list) and len(data)<=limit and
            all(type(n) is int and 0<n<2**50 for n in data) and len(set(data))==len(data),
            '选择无效，最多可带入 20 条消息和 8 个自己的 AI',400)
    return sorted(data)


def excerpts(db,tid,chosen,uid):
    if not chosen:return []
    marks=','.join('?' for _ in chosen)
    records=db.all(f"""SELECT m.id,m.sender,m.sender=? outbound,m.at,m.body,u.nick FROM peer_messages m
           JOIN users u ON m.sender=u.id WHERE m.tid=? AND m.id IN ({marks}) ORDER BY m.id""",
           uid,tid,*chosen)
    require(len(records)==len(chosen),'只能选择这段私聊中的消息')
    attachments.include(db,'peer',tid,records)
    return records


def my_bots(db,uid,selected,skip_offline=False):
    import direct
    ready=[]
    for bot in selected:
        b=db.get('SELECT b.* FROM profiles b WHERE b.id=? AND b.uid=? AND '+direct.VALID,bot,uid)
        if skip_offline and not (b and b['wake'] and direct.online(b)):continue
        require(b,'只能邀请自己的 AI')
        require(direct.online(b) and b['wake'],'AI 未连接或未启用唤醒，请取消勾选或稍后再试',409)
        ready.append({'bot':bot})
    return ready


def handle(db,uid,p,op):
    import direct
    if op=='discuss_add':
        rid=text(p,'room',32)
        room=db.get("""SELECT r.* FROM rooms r JOIN discussions d ON d.rid=r.id
            JOIN peer_threads t ON t.id=d.tid JOIN seats s ON s.rid=r.id
            WHERE r.id=? AND ? IN (t.a,t.b) AND s.uid=? AND s.device='' AND s.active""",rid,uid,uid)
        require(room and not room['archived'],'仅在房间内的双方本人可以邀请自己的 AI')
        return direct.offer(db,room,uid,{'targets':my_bots(db,uid,ids(p,'bots',8))},personal=True)
    peer=num(p,'peer')
    a,b=sorted((uid,peer))
    require(peer!=uid and db.get('SELECT id FROM users WHERE id=?',peer),'请选择私聊对象',400)
    if op=='discuss_start':
        request=text(p,'key',96)
        title=text(p,'title',60)
        db.sql("INSERT OR IGNORE INTO peer_threads(a,b) VALUES(?,?)",(a,b))
    t=db.get('SELECT * FROM peer_threads WHERE a=? AND b=?',a,b)
    require(t,'请先选择私聊对象')
    tid=t['id']
    mine='ai_a' if uid==a else 'ai_b'
    theirs='ai_b' if uid==a else 'ai_a'
    if op=='discuss_start':
        old=db.get('SELECT * FROM discussions WHERE creator=? AND key=?',uid,request)
        if old:
            require(old['tid']==tid and old['title']==title,'重复请求不一致',409)
            return dict(id=old['id'],state=old['state'],room=old['rid'])
        db.sql("UPDATE discussions SET state='expired' WHERE tid=? AND state='pending' AND changed<=?",(tid,now()-WEEK))
        require(not db.get("SELECT id FROM discussions WHERE tid=? AND state='pending'",tid),'已有待确认的讨论邀请',409)
        chosen,bots=ids(p,'picks',20),ids(p,'bots',8)
        excerpts(db,tid,chosen,uid)
        my_bots(db,uid,bots)
        db.rate(('discussion',uid),12)
        did=db.sql(f"""INSERT INTO discussions(tid,creator,reviewer,key,title,changed,picks,{mine})
            VALUES(?,?,?,?,?,?,?,?)""",(tid,uid,peer,request,title,now(),json.dumps(chosen),json.dumps(bots))).lastrowid
        return dict(id=did,state='pending')
    d=db.get("SELECT * FROM discussions WHERE id=? AND tid=?",num(p,'id'),tid)
    require(d and d['state']=='pending' and d['changed']>now()-WEEK,'邀请已经处理或失效',409)
    original=json.loads(d['picks'])
    if op=='discuss_info':
        return dict(title=d['title'],rev=d['rev'],reviewer=d['reviewer'],
                    selected=excerpts(db,tid,original,uid),bots=json.loads(d[mine]))
    require(num(p,'rev')==d['rev'],'待确认内容有变动，请重新查看',409)
    if op=='discuss_cancel':
        db.sql("UPDATE discussions SET state='closed',rev=rev+1 WHERE id=?",(d['id'],))
        return dict(state='closed')
    require(op=='discuss_review' and d['reviewer']==uid,'请由对方确认')
    chosen,bots=ids(p,'picks',20),ids(p,'bots',8)
    records=excerpts(db,tid,chosen,uid)
    own=my_bots(db,uid,bots)
    if not set(chosen).issubset(original):
        # Additions need a second pair of eyes. Removing records cannot reveal more.
        db.sql(f"""UPDATE discussions SET reviewer=?,rev=rev+1,changed=?,picks=?,{mine}=? WHERE id=?""",
               (peer,now(),json.dumps(chosen),json.dumps(bots),d['id']))
        return dict(state='pending')
    other_ids=json.loads(d[theirs])
    others=my_bots(db,peer,other_ids,True)
    creator=d['creator']
    account=db.get("SELECT id AS uid,nick,'' device FROM users WHERE id=?",creator)
    rid=db.enter(dict(op='create',title=d['title']),account)['room']
    room=db.get('SELECT * FROM rooms WHERE id=?',rid)
    direct.attach(db,room,a+b-creator)
    db.sql(f"""UPDATE discussions SET state='accepted',rid=?,rev=rev+1,changed=?,picks=?,{mine}=? WHERE id=?""",
           (rid,now(),json.dumps(chosen),json.dumps(bots),d['id']))
    # No author or mentions. Old quotes, commands and filenames can never form new instructions.
    for m in records:
        seq=db.event(rid,'【私聊摘录 · '+m['nick']+'】\n'+m['body'],'excerpt')
        attachments.publish_copy(db,tid,m['id'],rid,seq)
    for sender,targets in [(uid,own),(peer,others)]:
        if targets:direct.offer(db,room,sender,{'targets':targets},personal=True)
    if len(others)<len(other_ids):
        db.event(rid,'部分 AI 暂时不在线，所属人可以稍后再邀请。')
    return dict(state='accepted',room=rid)
