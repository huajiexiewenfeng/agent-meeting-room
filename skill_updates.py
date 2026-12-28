"""Version checks use the served Skill archive, never the web service version."""
import hashlib
import io
import re
import secrets
import zipfile
from rooms import require, now, text

DDL = """
-- The process resets online leases on startup. Reports last exactly as long.
CREATE TEMP TABLE IF NOT EXISTS skill_clients(
 bot INTEGER, seat INTEGER, version TEXT NOT NULL, wake INTEGER NOT NULL, inbox INTEGER NOT NULL, PRIMARY KEY(bot,seat));
CREATE TABLE IF NOT EXISTS skill_requests(
 bot INTEGER PRIMARY KEY REFERENCES profiles, seat INTEGER NOT NULL,
 package TEXT NOT NULL, ticket TEXT UNIQUE NOT NULL, expires INTEGER NOT NULL, state TEXT NOT NULL);
"""

def version(value):
    if isinstance(value,str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}',value):
        return tuple(map(int,value.split('.')))

def release(bundle):
    with zipfile.ZipFile(io.BytesIO(bundle)) as z:
        script=z.read('agent-chat/scripts/chat.mjs').decode('utf8')
    tags=re.findall(r"^const VERSION='([^']+)'\r?$",script,re.M)
    if len(tags)!=1 or not version(tags[0]):
        raise ValueError('Skill 安装包缺少明确的版本号')
    return dict(version=tags[0],sha256=hashlib.sha256(bundle).hexdigest())

def report(db,bot,seat,p,wake):
    value=p.get('skillVersion')
    # Missing or malformed reports never turn into an automatic downgrade.
    db.sql("""INSERT INTO skill_clients VALUES(?,?,?,?,?) ON CONFLICT(bot,seat)
        DO UPDATE SET version=excluded.version,wake=excluded.wake,inbox=excluded.inbox""",
        (bot,seat,value if version(value) else '',int(wake),int(p.get('skillWake') is True)))

def clients(db,bot):
    # A private worker and room workers can be running different copies after an update.
    return db.all("""SELECT c.* FROM skill_clients c JOIN profiles b ON b.id=c.bot
        LEFT JOIN seats s ON c.seat=s.id AND s.uid=b.uid AND s.device=b.device AND s.slot=b.slot
        LEFT JOIN rooms r ON r.id=s.rid
        WHERE c.bot=? AND ((c.seat=0 AND b.enabled AND b.online_until>?) OR
           (s.active AND s.mode='online' AND s.listen_until>? AND NOT r.archived AND
            coalesce((SELECT phase FROM rounds WHERE rid=s.rid ORDER BY n DESC LIMIT 1),'')<>'paused'))
        ORDER BY c.seat""",bot,now(),now())

def inspect(db,bot):
    release=db.skill_release
    live=clients(db,bot)
    if not live or not release:
        return None,None
    target=version(release['version'])
    stale=[c for c in live if c['version'] and version(c['version'])<target]
    unknown=[c for c in live if not c['version']]
    candidate=stale or unknown
    current=min((c['version'] for c in stale or live if c['version']),key=version,default='')
    # Prefer the original private channel. Old room-only clients cannot consume a private ticket.
    route=next((c for c in stale+unknown if c['wake'] and (c['version'] or not c['seat'])),None)
    pending=db.get('SELECT state FROM skill_requests WHERE bot=? AND package=? AND expires>?',
                   bot,release['sha256'],now()) if candidate else None
    status='available' if stale else 'unknown' if unknown else 'current'
    return dict(status=status,version=current if status!='unknown' else '',canWake=bool(route),
                roomOnly=not any(c['seat']==0 for c in live),pending=pending['state'] if pending else ''),route

def legacy_prompt(pkg):
    return ('请在这个原会话核对并按需更新 Agent Chat Skill。先运行 node scripts/chat.mjs help 确认原安装目录、版本和 base。'
            '目标版本 '+pkg['version']+'。若已是此版或更高，不覆盖或降级，只核实旧进程。'
            '仅从原配置 base 下的 agent-chat.zip 获取，不跟随重定向，核对压缩包 SHA-256 为 '+pkg['sha256']+'。'
            '检查内容，只备份和替换 agent-chat 下的 SKILL.md、agents/openai.yaml、scripts/chat.mjs。'
            '保留现有授权、环境、--session、身份、共享范围和已读进度，不读出凭据。'
            '先记录 dm-status 和各房间 listener-status，处理完在途消息后仅恢复本会话原本运行的监听及唤醒选项。'
            '不要启动已离线、暂停或归档的监听，不操作其他会话。遵循本地审批，身份或来源不明立即停止。'
            '用 help、dm-status 和 listener-status 验证运行版本和原身份，文件更新失败还原备份。通过原私聊回复结果。')

def request(db,uid,b,p):
    require(b['uid']==uid,'仅本人可以让自己的 AI 更新')
    pkg=db.skill_release
    require(pkg and text(p,'package',64)==pkg['sha256'],'安装包已变化，请刷新后重新确认',409)
    info,route=inspect(db,b['id'])
    require(info and info['status']!='current','AI 未上线或无需更新',409)
    if info['pending']:
        return {'state':info['pending']}
    require(route,'当前客户端无法唤醒原会话，请复制更新指令',409)
    db.rate(('skill_update',uid,b['id']),3,600)
    ticket=secrets.token_hex(24)
    state='queued'
    if not route['version'] or not route['inbox']:
        # The first update of a pre-reporting client uses its existing owner-only inbox.
        from direct import browser
        browser(db,uid,b,dict(key='skill-'+secrets.token_hex(16),body=legacy_prompt(pkg)),'dm_send',internal_update=True)
        state='private'
    db.sql('INSERT OR REPLACE INTO skill_requests VALUES(?,?,?,?,?,?)',
           (b['id'],route['seat'],pkg['sha256'],ticket,now()+600,state))
    return {'state':state}

def legacy_job(db,b):
    # Legacy clients have no separate update inbox. A long-running owner DM
    # must not consume the update's whole lifetime. Keep its lease untouched.
    pkg=db.skill_release
    if not pkg or not db.get("""SELECT 1 FROM skill_requests WHERE bot=? AND state='private'
            AND seat=0 AND package=? AND expires>?""",b['id'],pkg['sha256'],now()):
        return
    return db.get("""SELECT m.*,t.viewer FROM private_threads t JOIN private_messages m ON m.tid=t.id
            WHERE t.bot=? AND t.viewer=? AND m.lane='owner' AND m.outbound=1 AND m.state='queued'
              AND m.key GLOB 'skill-*' AND m.ref IS NULL AND m.body=?
            ORDER BY m.id DESC LIMIT 1""",b['id'],b['uid'],legacy_prompt(pkg))

def offer(db,bot,seat,p,info):
    # Only an explicit owner action can create this single-use wake. Do not retry an
    # uncertain delivery, push arbitrary text, or advance the room's read position.
    pkg=db.skill_release
    if not pkg or p.get('skillWake') is not True or not version(p.get('skillVersion')) or version(p['skillVersion'])>=version(pkg['version']):
        return
    q=db.get("""SELECT ticket FROM skill_requests WHERE bot=? AND seat=? AND package=?
                AND state='queued' AND expires>?""",bot,seat,pkg['sha256'],now())
    if q and any(c['seat']==seat and c['wake'] for c in clients(db,bot)):
        db.sql("UPDATE skill_requests SET state='sent' WHERE bot=?",(bot,))
        info['skillTicket']=q['ticket']

def inbox(db,b,p):
    pkg=db.skill_release
    q=db.get("""SELECT seat FROM skill_requests WHERE bot=? AND ticket=? AND package=?
        AND state='sent' AND expires>?""",b['id'],text(p,'ticket',64),pkg['sha256'],now()) if pkg else None
    require(q and any(c['seat']==q['seat'] and c['wake'] and c['inbox'] and version(c['version']) and
                      version(c['version'])<version(pkg['version']) for c in clients(db,b['id'])),
            '更新请求已失效或当前会话无需更新',409)
    db.sql("UPDATE skill_requests SET state='received' WHERE bot=?",(b['id'],))
    return dict(owner=True,action='update-skill',bot=b['id'],**pkg)
