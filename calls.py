"""Short-lived signaling for small room calls. Media never traverses this module."""
import re
import secrets
import time
from rooms import num, require, text, token

CAPACITY = 4
LEASE = 20
OPS = {'call_join','call_poll','call_signal','call_mute','call_caption','call_leave','call_floor'}


class Calls:
    """All accesses are serialized by Store.cv. No SDP, lease or media in SQLite."""
    def __init__(self):
        self.live = {}

    @staticmethod
    def host(c):
        return next((mid for mid,m in c['members'].items() if m['owner']), next(iter(c['members'])))

    @staticmethod
    def drop(c, mid):
        left = c['members'].pop(mid)
        for m in c['members'].values():
            m['signals'].pop(left['epoch'],None)
        c.update(rev=c['rev']+1,floor=None)

    def leave(self, rid, mid):
        c = self.live.get(rid)
        if c and mid in c['members']:
            self.drop(c,mid)
            if not c['members']:
                del self.live[rid]

    def prune(self):
        t = time.monotonic()
        for rid,c in list(self.live.items()):
            for mid,m in list(c['members'].items()):
                if m['until'] <= t:
                    self.leave(rid,mid)
            if c['floor'] and c['floor']['until'] <= t:
                c.update(floor=None,rev=c['rev']+1)

    def summary(self,rid):
        self.prune()
        c = self.live.get(rid)
        return len(c['members']) if c else 0

    @staticmethod
    def public(c, me):
        floor = c['floor']
        return dict(call=c['id'],rev=c['rev'],host=Calls.host(c),first=c['first'],
                    members=[dict(id=i,epoch=m['epoch'],muted=m['muted']) for i,m in c['members'].items()],
                    signals=list(me['signals'].values()),
                    floor=dict(id=floor['id'],key=floor['key']) if floor else None,
                    round=c['round'],revision=c['revision'])

    def playback(self,db,uid,p,session):
        self.prune()
        rid=text(p,'room',32)
        c=self.live.get(rid)
        ro=db.current(rid) or {}
        seat=db.get("SELECT id FROM seats WHERE rid=? AND uid=? AND active AND device=''",rid,uid)
        require(c and c['id']==p.get('call') and seat and c['round']==ro.get('n',0)
                and c['revision']==ro.get('rev',0),'语音通话或阶段已变更',409)
        m=c['members'].get(seat['id'])
        floor=c['floor']
        require(m and m['session']==session and m['access']==p.get('access') and floor and
                floor['key']==p.get('floor') and floor['id']==num(p,'id') and p.get('scope')=='room'
                and not num(p,'part'),'播报已停止或已过期',409)
        return floor

    @staticmethod
    def signal(db, p, c, mid, me):
        peer = c['members'].get(num(p,'peer'))
        require(peer and peer!=me and peer['epoch']==p.get('epoch'),'对方已离开或重新入会',409)
        kind = 'offer' if mid < p['peer'] else 'answer'
        require(kind==p.get('type'),'通话协商顺序已变更',409)
        sdp = p.get('sdp')
        require(isinstance(sdp,str) and 0<len(sdp)<=16384 and sdp.startswith('v=0')
                and re.findall(r'^m=(\w+)',sdp,re.M)==['audio']
                and not re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]',sdp),'只支持单音轨通话',400)
        if kind=='answer':
            offer = me['signals'].get(peer['epoch'])
            require(offer and offer['key']==p.get('reply'),'通话邀请已过期',409)
        else:
            me['signals'].pop(peer['epoch'],None)
        db.rate(('signal',mid),120)
        key = secrets.token_hex(12)
        peer['signals'][me['epoch']] = dict(id=mid,epoch=me['epoch'],type=kind,
                                          key=key,sdp=sdp,reply=p.get('reply') if kind=='answer' else None)
        c['rev']+=1
        return dict(key=key)

    @staticmethod
    def caption(db, p, c, rid, seat, ro):
        require(p.get('confirm') is True,'请确认发布字幕',400)
        require((num(p,'round'),num(p,'revision'))==(c['round'],c['revision']),
                '讨论状态已变更，请重新确认',409)
        body = text(p,'body',2000)
        target = num(p,'target')
        # A spoken or pasted "@" is just text. Only the explicit chooser can notify an Agent.
        require('@' not in body,'字幕正文不支持 @，请使用旁边的 AI 选择器',400)
        key = 'caption-'+c['id']+'-'+text(p,'key',50)
        if target:
            require(not ro or ro['phase'] in ('live','done'),'请恢复讨论后再向 AI 提问',409)
            agent = db.get("""SELECT name FROM seats WHERE rid=? AND id=? AND device<>''
                              AND active AND mode='online'""",rid,target)
            require(agent,'AI 已离开或暂停参会，请重新选择',409)
            label = agent['name']+'·'+str(target)
            body = '@'+label+' '+body
        old = db.get('SELECT seq,body,kind FROM events WHERE rid=? AND author=? AND key=?',rid,seat['id'],key)
        if old:
            require(old['kind']=='caption' and old['body']==body,'不能替换已发送的字幕',409)
            return dict(seq=old['seq'],repeated=True)
        db.rate(('caption',seat['uid']),45)
        seq = db.event(rid,body,'caption',seat,key=key)
        if target:
            db.sql('INSERT INTO mentions VALUES(?,?,?,?)',(rid,seq,target,label))
        return dict(seq=seq)

    def handle(self, db, op, p, room, seat, ro, owner, session):
        require(not room['archived'] and not seat['device'],'只有未归档房间中的真人可加入通话')
        rid,mid = room['id'],seat['id']
        self.prune()
        c = self.live.get(rid)
        state = ((ro or {}).get('n',0),(ro or {}).get('rev',0))
        if c and (c['round'],c['revision'])!=state:
            c.update(round=state[0],revision=state[1],floor=None,rev=c['rev']+1,first=room['seq'])
        if op=='call_join':
            require(p.get('consent') is True,'请先确认通话说明',400)
            db.rate(('join_call',seat['uid']),15)
            if not c:
                c = self.live[rid] = dict(id=secrets.token_hex(12),members={},rev=0,first=room['seq'],
                                          round=state[0],revision=state[1],floor=None)
            require(mid not in c['members'],'本账号已在通话，请先挂断或等待 20 秒',409)
            require(len(c['members'])<CAPACITY,'小型语音通话最多 4 人',409)
            me = c['members'][mid] = dict(access=token(),session=session,epoch=secrets.token_hex(10),
                                          owner=owner,until=time.monotonic()+LEASE,muted=True,signals={})
            c['rev']+=1
            return dict(self.public(c,me),access=me['access'])
        require(c and c['id']==p.get('call'),'这次通话已结束',409)
        me = c['members'].get(mid)
        require(me and me['session']==session and me['access']==p.get('access'),'通话已断开，请重新加入',409)
        if op=='call_leave':
            self.leave(rid,mid)
            return {}
        if op=='call_poll':
            me['until']=time.monotonic()+LEASE
            return self.public(c,me)
        if op=='call_signal':
            return self.signal(db,p,c,mid,me)
        if op=='call_caption':
            return self.caption(db,p,c,rid,seat,ro)
        if op=='call_floor':
            seq=num(p,'answer')
            if not seq:
                # Any listener can interrupt the current utterance, never a newer grant.
                if c['floor'] and c['floor']['key']==p.get('key'):
                    c.update(floor=None,rev=c['rev']+1)
                return {}
            require(mid==self.host(c),'只有语音主持人可以让 AI 发言')
            require(not c['floor'],'请等待上一次播报结束',409)
            require(not ro or ro['phase'] in ('live','done'),'当前阶段不支持播报',409)
            require(db.get("""SELECT 1 FROM events ans JOIN events q ON ans.rid=q.rid AND q.seq=ans.ref
                JOIN seats s ON s.id=ans.author AND s.rid=q.rid AND s.device<>'' AND s.active
                JOIN mentions t ON t.rid=q.rid AND t.seq=q.seq AND t.mid=s.id
                WHERE ans.rid=? AND ans.seq=? AND ans.kind='message' AND q.kind='caption' AND q.seq>?
                AND q.key LIKE ?""",rid,seq,c['first'],'caption-'+c['id']+'-%'),
                '只能播报本次通话、本阶段点名的 AI 对应答复',409)
            db.rate(('floor',mid),15)
            c.update(floor=dict(id=seq,key=token(),until=time.monotonic()+40),rev=c['rev']+1)
            return {}
        require(op=='call_mute' and type(p.get('muted')) is bool,'通话请求无效',400)
        if me['muted']!=p['muted']:
            me['muted']=p['muted']
            c['rev']+=1
        return {}
