"""Private uploads. Every attachment is joined to a specific message on send."""
import re
import secrets
import voice
from rooms import now, text, require

LIMIT=10*1024*1024
DDL="""
CREATE TABLE IF NOT EXISTS uploads(
 id TEXT PRIMARY KEY,uid INTEGER NOT NULL REFERENCES users,name TEXT NOT NULL,
 mime TEXT NOT NULL,size INTEGER NOT NULL,created INTEGER NOT NULL,used INTEGER NOT NULL DEFAULT 0,
 payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS upload_owner ON uploads(uid,created);
CREATE INDEX IF NOT EXISTS upload_expiry ON uploads(used,created);
CREATE TABLE IF NOT EXISTS attachments(
 code TEXT PRIMARY KEY,file TEXT NOT NULL REFERENCES uploads,scope TEXT NOT NULL,
 parent TEXT NOT NULL,mid INTEGER NOT NULL,ordinal INTEGER NOT NULL,
 UNIQUE(scope,parent,mid,ordinal));
"""

def mime_type(buf):
    # Inline only raster images and the strictly checked voice format below.
    if buf.startswith(b'\x89PNG\r\n\x1a\n'):return 'image/png'
    if buf.startswith(b'\xff\xd8\xff'):return 'image/jpeg'
    if buf[:6] in (b'GIF87a',b'GIF89a'):return 'image/gif'
    if buf[:4]==b'RIFF' and buf[8:12]==b'WEBP':return 'image/webp'
    return 'application/octet-stream'


def upload(db,uid,filename,blob,*,recording=False):
    name=text({'name':filename},'name',180)
    require(name not in ('.','..') and not re.search(r'[/\\:\x00-\x1f\x7f]',name),'文件名不合法',400)
    require(0<len(blob)<=LIMIT,'只能上传非空且不超过 10 MB 的文件',413)
    db.rate(('upload',uid),50)
    db.sql('DELETE FROM uploads WHERE used=0 AND created<?',(now()-3600,))
    used=db.get('SELECT coalesce(sum(size),0) n FROM uploads WHERE uid=? AND created>?',uid,now()-86400)
    require(used['n']+len(blob)<=200*1024*1024,'24 小时内上传量已达到 200 MB，请稍后重试',429)
    file=secrets.token_hex(20)
    mime=mime_type(blob)
    if recording:
        voice.pcm(blob)
        name,mime='语音.wav',voice.MIME
    db.sql('INSERT INTO uploads(id,uid,name,mime,size,created,payload) VALUES(?,?,?,?,?,?,?)',
           (file,uid,name,mime,len(blob),now(),blob))
    return dict(id=file,name=name,mime=mime,size=len(blob))


def message(p,limit,allowed=True):
    ids=p.get('files',[])
    require(isinstance(ids,list) and len(ids)<=4 and all(isinstance(s,str) and re.fullmatch('[0-9a-f]{40}',s)
            for s in ids) and len(set(ids))==len(ids),'每条消息最多 4 个不同附件',400)
    require(not ids or allowed,'当前会话只支持文字咨询')
    return text(p,'body',limit,bool(ids)) or '[附件]'


def recording(db,uid,p):
    # Only validated server-side upload metadata can determine a voice message.
    files=p.get('files',[])
    has_voice=any(db.get('SELECT 1 FROM uploads WHERE id=? AND uid=? AND mime=?',f,uid,voice.MIME)
                  for f in files)
    require(not has_voice or len(files)==1,'一条语音不能和其他附件一起发送',400)
    return has_voice


def bind(db,uid,p,scope,parent,mid,repeat=False):
    files=p.get('files',[])
    if repeat:
        prev=db.all('SELECT file FROM attachments WHERE scope=? AND parent=? AND mid=? ORDER BY ordinal',
                    scope,str(parent),mid)
        require(files==[r['file'] for r in prev],'同一消息不能更换附件',409)
        return
    for i,file in enumerate(files):
        require(db.sql('UPDATE uploads SET used=1 WHERE id=? AND uid=? AND used=0 AND created>=?',
                       (file,uid,now()-3600)).rowcount,'附件无效或已过期，请重新选择',409)
        db.sql('INSERT INTO attachments VALUES(?,?,?,?,?,?)',
               (secrets.token_hex(20),file,scope,str(parent),mid,i))


def publish_copy(db,thread,mid,rid,seq):
    # A new handle for the copy keeps the source chat entirely private.
    for row in db.all("SELECT file,ordinal FROM attachments WHERE scope='peer' AND parent=? AND mid=?",
                      str(thread),mid):
        db.sql("INSERT INTO attachments VALUES(?,?,'room',?,?,?)",
               (secrets.token_hex(20),row['file'],rid,seq,row['ordinal']))


def include(db,scope,parent,rows):
    if not rows:return
    targets={r['seq' if scope=='room' else 'id']:r for r in rows}
    placeholders=','.join('?' for _ in targets)
    for item in db.all(f"""SELECT a.mid,a.code AS id,u.name,u.mime,u.size
            FROM attachments a JOIN uploads u ON u.id=a.file
            WHERE a.scope=? AND a.parent=? AND a.mid IN ({placeholders}) ORDER BY a.mid,a.ordinal""",
            scope,str(parent),*targets):
        row=targets[item.pop('mid')]
        if item['mime']==voice.MIME:
            row.update(voice=True,discussionOnly=True)
            item['durationMs']=(item['size']-44)*1000//(voice.RATE*2)
        row.setdefault('files',[]).append(item)


def fetch(db,account,code,slot,ticket=''):
    uid,dev=account['uid'],account['device']
    link=db.get('SELECT scope,parent,file,mid FROM attachments WHERE code=?',code)
    require(link,'附件不存在或无权访问',404)
    scope,parent=link['scope'],link['parent']
    ok=False
    # Consultation tickets are scoped to one live question and its receiving agent.
    if ticket:
        require(dev and scope=='dm' and re.fullmatch('[a-f0-9]{48}',ticket),'附件不存在或无权访问',404)
        ok=db.get("""SELECT 1 FROM private_threads t JOIN profiles b ON t.bot=b.id
            JOIN private_messages m ON m.tid=t.id JOIN consult_entries c ON c.mid=m.id AND c.tid=t.id
            WHERE t.id=? AND m.id=? AND t.viewer<>b.uid AND b.uid=? AND b.device=? AND b.slot=?
            AND b.enabled AND b.visible AND b.allow_dm AND b.online_until>? AND m.rev=b.rev
            AND m.lane='consult' AND m.outbound=1 AND m.state='reading' AND m.lease=? AND m.until>?""",
            parent,link['mid'],uid,dev,slot,now(),ticket,now())
    elif scope=='peer':
        ok=not dev and db.get('SELECT 1 FROM peer_threads WHERE id=? AND ? IN (a,b)',parent,uid)
    elif scope=='room':
        ok=db.get("""SELECT 1 FROM seats WHERE rid=? AND uid=? AND device=? AND slot=? AND active=1
                     AND (device='' OR mode='online')""",parent,uid,dev or '',slot if dev else '')
    elif scope=='dm':
        if dev:
            ok=db.get("""SELECT 1 FROM private_threads t JOIN profiles b ON t.bot=b.id
                    WHERE t.id=? AND t.viewer=? AND b.uid=? AND b.device=? AND b.slot=? AND b.enabled=1""",
                    parent,uid,uid,dev,slot)
        else:
            ok=db.get("""SELECT 1 FROM private_threads t JOIN profiles b ON b.id=t.bot WHERE t.id=?
                AND (t.viewer=? OR (b.uid=? AND EXISTS(
                    SELECT 1 FROM consult_entries WHERE tid=t.id AND mid=?)))""",parent,uid,uid,link['mid'])
    require(ok,'附件不存在或无权访问',404)
    item=db.get('SELECT name,mime,payload FROM uploads WHERE id=?',link['file'])
    require(not dev or item['mime']!=voice.MIME,'附件不存在或无权访问',404)
    return item
