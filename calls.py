"""Short-lived signaling for small room calls. Media never traverses this module."""
import re
import secrets
import time
from rooms import now, num, require, text, token
import spoken
import discussion

CAPACITY = 4
LEASE = 20
OPS = {'call_join','call_poll','call_signal','call_mute','call_caption','call_leave','call_floor'}
OPS.update({'call_auto','call_listen','call_ask','call_talking','call_played','call_focus'})
WAIT_FOR_AI = 150
MAX_WAITING = 8
CONTEXT_TURNS = 16
CONTEXT_CHARS = 4000
TURN_CHARS = 1200


def meeting_context(db, rid, seq):
    """Read a bounded prefix of this question's meeting, even after a listener ack.

    first_seq is the room watermark on join or phase change. Room sequence
    numbers never repeat. No live call id, consent token or media is persisted
    in this index. The question is the upper bound, not the time of inbox read.
    """
    rows = db.all("""SELECT e.seq,e.at,e.author,e.name,e.ref,t.kind,
                            substr(e.body,1,?) AS body
                     FROM meeting_turns q JOIN meeting_turns t
                       ON t.rid=q.rid AND t.first_seq=q.first_seq AND t.seq<q.seq
                     JOIN events e ON e.rid=t.rid AND e.seq=t.seq
                     WHERE q.rid=? AND q.seq=? AND q.kind='question'
                     ORDER BY t.seq DESC LIMIT ?""", TURN_CHARS+1, rid, seq, CONTEXT_TURNS+1)
    turns = []
    remaining = CONTEXT_CHARS
    for item in rows[:CONTEXT_TURNS]:
        if remaining<=0:
            break
        limit = min(remaining, TURN_CHARS)
        if len(item['body'])>limit:
            item.update(body=item['body'][:limit],truncated=True)
        remaining -= len(item['body'])
        turns.append(item)
    turns.reverse()
    return dict(discussionOnly=True,turns=turns,hasEarlier=len(turns)<len(rows))


class Calls:
    """All accesses are serialized by Store.cv. No SDP, lease or media in SQLite."""
    def __init__(self):
        self.live = {}
        self.speech_available = False
        self.ready = {}
        self.fast = {}

    @staticmethod
    def host(c):
        return next((mid for mid,m in c['members'].items() if m['owner']), next(iter(c['members'])))

    @staticmethod
    def policy(c, enabled=False):
        # Consent belongs to this call, phase, host and each individual microphone.
        c.update(auto=token() if enabled else '',pending={},queue=[],floor=None,hold=0,rev=c['rev']+1)
        for m in c['members'].values():
            m.update(permit='',focus=0,talking=0,sharing=False)

    @staticmethod
    def drop(c, mid):
        host=Calls.host(c)
        left = c['members'].pop(mid)
        c['solo']=token() if c['discussion'] and len(c['members'])==1 else ''
        for m in c['members'].values():
            m['signals'].pop(left['epoch'],None)
        if mid==host:
            Calls.policy(c)
        else:
            c['pending']={q:a for q,a in c['pending'].items() if a['asker']!=mid}
            c['queue']=[a for a in c['queue'] if a['asker']!=mid]
            floor=c['floor']
            if floor:
                if floor.get('asker')!=mid:
                    floor['listeners'].discard(mid)
                    if not floor['listeners']:
                        c['floor']=None
                else:
                    c['floor']=None
            c['rev']+=1

    def leave(self, rid, mid):
        c = self.live.get(rid)
        if c and mid in c['members']:
            self.drop(c,mid)
            if not c['members']:
                del self.live[rid]

    def prune(self):
        t = time.monotonic()
        for mid,expiry in list(self.ready.items()):
            if expiry<=t:
                del self.ready[mid]
                self.fast.pop(mid,None)
        for rid,c in list(self.live.items()):
            for mid,m in list(c['members'].items()):
                if m['until'] <= t:
                    self.leave(rid,mid)
                elif m['talking'] and m['talking']<=t:
                    m['talking']=0
                    c['rev']+=1
            if c['floor'] and c['floor']['until'] <= t:
                c.update(floor=None,rev=c['rev']+1)
            for seq,a in list(c['pending'].items()):
                if a['until']<=t:
                    del c['pending'][seq]
                    c['rev']+=1
            if c['queue'] and any(a['until']<=t for a in c['queue']):
                c['queue']=[a for a in c['queue'] if a['until']>t]
                c['rev']+=1

    def summary(self,rid):
        self.prune()
        c = self.live.get(rid)
        return len(c['members']) if c else 0

    @staticmethod
    def public(c, me):
        floor = c['floor']
        if floor and me['epoch'] not in floor['audience']:
            floor=None
        def status(a):
            item={k:a[k] for k in ('ref','agent','name')}
            if a.get('grant'):
                item['answering']=True
            return item
        return dict(call=c['id'],rev=c['rev'],host=Calls.host(c),first=c['first'],
                    supportsSharing=True,sharing=me['sharing'],
                    members=[dict(id=i,epoch=m['epoch'],muted=m['muted'],listening=bool(m['permit']),
                                  sharing=m['sharing'],speaking=bool(m['talking']))
                             for i,m in c['members'].items()],
                    signals=list(me['signals'].values()),
                    auto=c['auto'],permit=me['permit'],focus=me['focus'],solo=c['solo'],
                    handsFree=all(m['handsFree'] for m in c['members'].values()),
                    pending=[status(a) for a in c['pending'].values()],
                    queue=[status(a) for a in c['queue']],
                    floor=dict(id=floor['id'],key=floor['key'],auto=bool(floor.get('auto')),
                               name=floor.get('name','')) if floor else None,
                    round=c['round'],revision=c['revision'])

    def playback(self,db,uid,p,session,*,ready=None):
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
                and num(p,'part')<=floor['nextPart'],'播报已停止或已过期',409)
        require(m['epoch'] in floor['audience'] and seat['id'] in floor['listeners'],
                '这段发言已结束',409)
        if ready is not None:
            self.part_ready(c,floor,num(p,'part'),ready)
        return floor

    @staticmethod
    def give_floor(c, answer):
        answer.update(key=token(),until=time.monotonic()+40,nextPart=0,
                      audience={m['epoch'] for m in c['members'].values()},listeners=set(c['members']))
        c.update(floor=answer,rev=c['rev']+1)

    @staticmethod
    def part_ready(c,floor,index,count):
        # Only forward progress extends the lease. Replaying the same part or a
        # late synthesis after interruption cannot hold the room indefinitely.
        if index==floor['nextPart']:
            floor['nextPart']+=1
            if count>1:
                t=time.monotonic()
                floor['until']=t+90
                # Don't discard other answers while an earlier one is still
                # playing normally. Waiting for an AI to answer is unchanged.
                for queued in c['queue']:
                    queued['until']=t+60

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

    def caption(self, db, p, c, rid, seat, ro, *, automatic=False):
        require((num(p,'round'),num(p,'revision'))==(c['round'],c['revision']),
                '讨论状态已变更，请重新确认',409)
        body = text(p,'body',2000)
        uid=seat['id']
        item=text(p,'key',50)
        require(not item.startswith(('auto-','focus-')),'无效的字幕标识',400)
        shared=False
        if automatic:
            member=c['members'][uid]
            require(c['auto'] and c['auto']==p.get('policy') and not member['muted'] and
                    member['permit'] and member['permit']==p.get('permit'),'语音点名已关闭',409)
            require('target' not in p,'自动点名不接受手选对象',400)
            require(num(p,'focus')==member['focus'] and (not member['focus'] or c['solo']),
                    '对话方式已改变，请重新提问',409)
            require(p.get('shareSpeech',False) is member['sharing'],'共享设置已变更，请重新确认',409)
            db.rate(('voice-turn',uid),40)
            # Include offline and paused agents in collision detection. Never silently
            # retarget a name just because the intended listener disconnected.
            agents=db.all("""SELECT id,name,mode,listen_until FROM seats
                             WHERE rid=? AND active AND device<>''""",rid)
            target,question=spoken.address(body,agents,member['focus'],sharing=member['sharing'])
            if target=='unaddressed' and member['sharing']:
                # Only actual, unaddressed speech becomes a note. An ambiguous
                # name, a failed question or a noise label must not be published.
                # A previous speaker's answer can start while ASR is in flight.
                # Only suppress a turn captured during playback.
                if p.get('addressOnly') is True:
                    return dict(skipped='playback')
                shared=True
                target,question=0,body
            elif not question:
                return dict(skipped=target)
            body=question
            item=('auto-focus-' if member['focus'] else 'auto-')+item
        else:
            require(p.get('confirm') is True,'请确认发布字幕',400)
            target=num(p,'target')
        require('@' not in body,'字幕正文不支持 @，请使用旁边的 AI 选择器',400)
        key = 'caption-'+c['id']+'-'+item
        if target:
            require(not ro or ro['phase'] in ('live','done'),'请恢复讨论后再向 AI 提问',409)
            agent = db.get("""SELECT name,listen_until FROM seats WHERE rid=? AND id=? AND device<>''
                              AND active AND mode='online'""",rid,target)
            if automatic and (not agent or agent['listen_until']<=now() or target not in self.ready):
                return dict(skipped='unavailable')
            require(agent,'AI 已离开或暂停参会，请重新选择',409)
            label = agent['name']+'·'+str(target)
            body = '@'+label+' '+body
        old = db.get('SELECT seq,body,kind FROM events WHERE rid=? AND author=? AND key=?',rid,uid,key)
        if old:
            require(old['kind']=='caption' and old['body']==body,'不能替换已发送的字幕',409)
            result=dict(seq=old['seq'],repeated=True)
            if shared:
                result['shared']=True
            elif automatic:
                result['target']=target
            return result
        if automatic and target:
            if len(c['pending'])+len(c['queue'])>=MAX_WAITING or any(
                    a['agent']==target for a in c['pending'].values()):
                return dict(skipped='busy')
        db.rate(('caption',seat['uid']),45)
        seq = db.event(rid,body,'caption',seat,key=key)
        kind='question' if target else 'speech' if shared else 'caption'
        db.sql('INSERT INTO meeting_turns(rid,seq,first_seq,kind) VALUES(?,?,?,?)',
               (rid,seq,c['first'],kind))
        if shared:
            return dict(seq=seq,shared=True)
        if target:
            db.sql('INSERT INTO mentions VALUES(?,?,?,?)',(rid,seq,target,label))
        if automatic:
            direct=self.fast.get(target,0)>time.monotonic()
            if direct:
                # One delivery lane per question, including after a restart. Never
                # replay a live question as a general-purpose inbox notification.
                db.sql("INSERT INTO meeting_routes(rid,seq,state) VALUES(?,?,'waiting')",(rid,seq))
            c['pending'][seq]=dict(ref=seq,agent=target,name=agent['name'],asker=uid,
                                   direct=direct,until=time.monotonic()+WAIT_FOR_AI)
            c['rev']+=1
            return dict(seq=seq,target=target)
        return dict(seq=seq)

    def stop_direct(self,rid,mid):
        self.fast.pop(mid,None)
        c=self.live.get(rid)
        if c:
            for ref,q in list(c['pending'].items()):
                if q.get('direct') and q['agent']==mid:
                    del c['pending'][ref]
                    c['rev']+=1

    def direct_status(self,rid,mid,ro):
        self.prune()
        c=self.live.get(rid)
        if (not c or not c['auto'] or self.fast.get(mid,0)<=time.monotonic() or
                (ro and ro['phase'] not in ('live','done')) or
                (c['round'],c['revision'])!=((ro or {}).get('n',0),(ro or {}).get('rev',0))):
            return None,False
        # Expose only eligibility, never a participant, permit or transcript.
        listening=any(m['permit'] and m['focus'] in (0,mid) for m in c['members'].values())
        turn=next((q for q in c['pending'].values() if q.get('direct') and q['agent']==mid),None)
        return turn,listening

    def respond(self,db,op,p,room,seat,ro):
        """Spend a short-lived reply grant only on the addressee's own live question."""
        rid,mid=room['id'],seat['id']
        ref=num(p,'ref')
        q,_=self.direct_status(rid,mid,ro)
        require(seat['device'] and q and q['ref']==ref and seat['listen_until']>now(),
                '本次语音提问已结束或不属于当前身份',409)
        c=self.live[rid]
        common={'op','room','slot','ref'}
        # A room host, an echoed name or a quote does not identify the speaker.
        own=ref>seat['direct_after'] and bool(db.get(
            "SELECT 1 FROM seats WHERE rid=? AND id=? AND uid=? AND device='' AND active=1",
            rid,q['asker'],seat['uid']))
        if op=='meeting_take':
            require(not q.get('grant') and set(p)<=common,'本题已被接收或参数不符',409)
            row=db.get("""SELECT e.body,m.label FROM events e JOIN mentions m USING(rid,seq)
                JOIN meeting_turns t USING(rid,seq) WHERE e.rid=? AND e.seq=? AND m.mid=?
                AND e.author=? AND e.kind='caption' AND t.kind='question' AND t.first_seq=?""",
                rid,ref,mid,q['asker'],c['first'])
            require(row and row['body'].startswith('@'+row['label']+' '),'点名已变更',409)
            ctx=meeting_context(db,rid,ref)
            db.sql("UPDATE meeting_routes SET state='answering' WHERE rid=? AND seq=?",(rid,ref))
            q['grant']=token()
            c['rev']+=1
            return dict(room=rid,ref=ref,self=mid,name=q['name'],discussionOnly=True,
                        grant=q['grant'],question=row['body'][len(row['label'])+2:],meetingContext=ctx,
                        supportsRoomOnly=True,canReadLocal=own)
        require(q.get('grant') and q['grant']==p.get('grant'),'这次回答的授权已失效',409)
        if op=='meeting_check':
            require(own and set(p)<=common|{'grant'},'本次只读核对已失效',409)
            return dict(ref=ref,self=mid,room=rid,canReadLocal=True,discussionOnly=True)
        if 'decline' in p:
            require(set(p)<=common|{'grant','decline'} and
                    p['decline'] in ('busy','timeout','unavailable','no_answer'),'无效的答复状态',400)
            db.sql("UPDATE meeting_routes SET state=? WHERE rid=? AND seq=?",(p['decline'],rid,ref))
            del c['pending'][ref]
            c['rev']+=1
            return dict(declined=True)
        require(set(p)<=common|{'grant','body','roomOnly'} and
                ('roomOnly' not in p or p['roomOnly'] is True),'只接受当前问题的纯文字回答',400)
        answer=text(p,'body',1200)
        require('@' not in answer and '＠' not in answer,'语音回答不能转点名',400)
        # No addressing, uploads, room selection or actions supplied by the model.
        result=db.send(dict(body=answer,ref=ref,key=token(),round=c['round'],rev=c['revision']),
                       room,seat,ro,live_reply=True)
        state='answered_room' if p.get('roomOnly') else 'answered'
        db.sql('UPDATE meeting_routes SET state=? WHERE rid=? AND seq=?',(state,rid,ref))
        return dict(seq=result['seq'],ref=ref,discussionOnly=True)

    def on_answer(self, db, rid, seq):
        # Run under the store lock, after the Agent reply is committed. Only the
        # first linked answer from the actual addressee may start a broadcast.
        c=self.live.get(rid)
        if not c or not c['pending']:
            return False
        self.prune()
        ans=db.get("SELECT ref,author FROM events WHERE rid=? AND seq=? AND kind='message'",rid,seq)
        q=c['pending'].get(ans['ref']) if ans else None
        if not q or q['agent']!=ans['author']:
            return False
        del c['pending'][ans['ref']]
        q.pop('grant',None)
        c['queue'].append(dict(q,id=seq,until=time.monotonic()+60))
        c['rev']+=1
        return True

    @staticmethod
    def gap(c):
        return max(c['hold'],max(m['talking'] for m in c['members'].values()))-time.monotonic()

    def next_poll(self, rid, timeout):
        c=self.live[rid]
        speaking=[m['talking'] for m in c['members'].values() if m['talking']]
        if speaking:
            timeout=min(timeout,max(.02,min(speaking)-time.monotonic()))
        if c['queue'] and not c['floor']:
            return min(timeout,max(.02,self.gap(c)))
        return timeout

    @staticmethod
    def advance(db, rid, c):
        if not c['auto']:
            return
        if c['pending'] or c['queue'] or c['floor'] and c['floor'].get('auto'):
            available={s['id'] for s in db.all("""SELECT id FROM seats WHERE rid=? AND active
                                                 AND mode='online' AND device<>''""",rid)}
            def missing(a):
                return a['agent'] not in available
            if any(map(missing,c['pending'].values())) or any(map(missing,c['queue'])):
                c['pending']={k:a for k,a in c['pending'].items() if not missing(a)}
                c['queue']=[a for a in c['queue'] if not missing(a)]
                c['rev']+=1
            if c['floor'] and c['floor'].get('auto') and missing(c['floor']):
                c.update(floor=None,rev=c['rev']+1)
        if not c['floor'] and c['queue'] and Calls.gap(c)<=0:
            a=c['queue'].pop(0)
            a['auto']=True
            Calls.give_floor(c,a)

    def focus(self,db,rid,p,c,me,ro):
        # A fresh solo nonce is issued on every transition to one caller. Even
        # someone joining and immediately leaving invalidates a pending dialog.
        require(c['solo'] and c['solo']==p.get('solo') and len(c['members'])==1 and
                p.get('policy')==c['auto'] and not me['muted'] and me['handsFree'],
                '仅限讨论室中独自开麦时使用，请重新确认',409)
        require(p.get('confirm') is True and p.get('confirmVisible') is True,
                '请确认转写文字和回复对全房间可见',400)
        require(self.speech_available and not c['floor'] and
                (num(p,'round'),num(p,'revision'))==(c['round'],c['revision']) and
                (not ro or ro['phase'] in ('live','done')),'当前不能开启免点名',409)
        target=num(p,'target')
        require(target in self.ready and db.get("""SELECT id FROM seats WHERE rid=? AND id=?
                AND active AND device<>'' AND mode='online' AND listen_until>?""",rid,target,now()),
                '请选择本讨论室正在接听的 AI',409)
        self.policy(c,True)
        me.update(focus=target,permit=token())
        return self.public(c,me)

    def hands_free(self, db, op, p, c, mid, me, ro):
        enabled=p.get('enabled')
        require(type(enabled) is bool and p.get('policy')==c['auto'],'通话设置已变更',409)
        if op=='call_auto':
            require(mid==self.host(c),'只有语音主持人可以开启或关闭 AI 自动发言')
            if enabled:
                require(all(m['handsFree'] for m in c['members'].values()),'请所有参会者刷新网页后重新加入',409)
                require(self.speech_available,'需要服务器同时启用转写和朗读',409)
                require(not c['auto'] and not c['floor'] and p.get('confirm') is True,
                        '请确认开启 AI 自动发言',400)
                require((num(p,'round'),num(p,'revision'))==(c['round'],c['revision']) and
                        (not ro or ro['phase'] in ('live','done')),'请先恢复当前讨论',409)
            elif not c['auto']:
                return self.public(c,me)
            self.policy(c,enabled)
        else:
            require(c['auto'],'主持人未开启自动发言',409)
            share=p.get('shareSpeech',False)
            require(type(share) is bool and (not share or (enabled and p.get('confirmVisible') is True)),
                    '请确认本人的发言会自动转写并保存在房间',400)
            if enabled:
                require(not me['muted'] and p.get('confirm') is True,'请先开麦并同意语音点名',400)
            me.update(permit=token() if enabled else '',focus=0,sharing=share)
            c['rev']+=1
        return self.public(c,me)

    def handle(self, db, op, p, room, seat, ro, owner, session):
        require(not room['archived'] and not seat['device'],'只有未归档房间中的真人可加入通话')
        rid,mid = room['id'],seat['id']
        self.prune()
        c = self.live.get(rid)
        state = ((ro or {}).get('n',0),(ro or {}).get('rev',0))
        if c and (c['round'],c['revision'])!=state:
            self.policy(c)
            c.update(round=state[0],revision=state[1],first=room['seq'])
        if op=='call_join':
            require(p.get('consent') is True,'请先确认通话说明',400)
            db.rate(('join_call',seat['uid']),15)
            if not c:
                c = self.live[rid] = dict(id=secrets.token_hex(12),members={},rev=0,first=room['seq'],
                                          round=state[0],revision=state[1],floor=None,
                                          discussion=discussion.restricted(db,rid),solo='')
                self.policy(c)
            require(mid not in c['members'],'本账号已在通话，请先挂断或等待 20 秒',409)
            require(len(c['members'])<CAPACITY,'小型语音通话最多 4 人',409)
            hands_free=p.get('handsFree') is True
            focused=next((m for m in c['members'].values() if m['focus']),None)
            if focused and hands_free:
                # Downgrade under the same lock that admits the newcomer. Drop
                # in-flight transcripts and old broadcasts, even on host transfer.
                self.policy(c,True)
                focused.update(permit=token())
            elif (owner and c['members']) or (not hands_free and c['auto']):
                # Old pages cannot acknowledge playback or display the opt-in notice.
                self.policy(c)
            me = c['members'][mid] = dict(access=token(),session=session,epoch=secrets.token_hex(10),
                                          owner=owner,until=time.monotonic()+LEASE,muted=True,signals={},
                                          permit='',focus=0,talking=0,talk_seq=0,handsFree=hands_free,sharing=False)
            c['solo']=token() if c['discussion'] and len(c['members'])==1 else ''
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
            if me['focus'] and (me['focus'] not in self.ready or not db.get("""SELECT id FROM seats
                    WHERE id=? AND rid=? AND active AND mode='online' AND listen_until>?""",me['focus'],rid,now())):
                self.policy(c)
            self.advance(db,rid,c)
            return self.public(c,me)
        if op=='call_signal':
            return self.signal(db,p,c,mid,me)
        if op=='call_focus':
            return self.focus(db,rid,p,c,me,ro)
        if op in ('call_auto','call_listen'):
            return self.hands_free(db,op,p,c,mid,me,ro)
        if op in ('call_caption','call_ask'):
            return self.caption(db,p,c,rid,seat,ro,automatic=op=='call_ask')
        if op=='call_talking':
            # A short activity lease keeps AI speech out of human turns. This does
            # not opt anyone into ASR and never carries audio or transcript data.
            require(type(p.get('talking')) is bool,'发言状态无效',400)
            if (c['auto'] and c['auto']==p.get('policy') and not me['muted']
                    and num(p,'serial')>me['talk_seq']):
                db.rate(('talking',mid),120)
                if bool(me['talking'])!=p['talking']:
                    c['rev']+=1
                me.update(talk_seq=p['serial'],talking=time.monotonic()+3 if p['talking'] else 0)
                if not p['talking']:
                    c['hold']=max(c['hold'],time.monotonic()+.45)
            return {}
        if op=='call_played':
            f=c['floor']
            if f and f['key']==p.get('key'):
                f['listeners'].discard(mid)
                if not f['listeners']:
                    c.update(floor=None,hold=time.monotonic()+.45,rev=c['rev']+1)
            return {}
        if op=='call_floor':
            seq=num(p,'answer')
            if not seq:
                # Any listener can interrupt the current utterance, never a newer grant.
                if c['floor'] and c['floor']['key']==p.get('key'):
                    c.update(floor=None,hold=time.monotonic()+1,rev=c['rev']+1)
                return {}
            require(mid==self.host(c),'只有语音主持人可以让 AI 发言')
            require(not c['auto'],'自动发言期间不会重复手动播报',409)
            require(not c['floor'],'请等待上一次播报结束',409)
            require(not ro or ro['phase'] in ('live','done'),'当前阶段不支持播报',409)
            require(db.get("""SELECT 1 FROM events ans JOIN events q ON ans.rid=q.rid AND q.seq=ans.ref
                JOIN seats s ON s.id=ans.author AND s.rid=q.rid AND s.device<>'' AND s.active
                JOIN mentions t ON t.rid=q.rid AND t.seq=q.seq AND t.mid=s.id
                WHERE ans.rid=? AND ans.seq=? AND ans.kind='message' AND q.kind='caption' AND q.seq>?
                AND q.key LIKE ?""",rid,seq,c['first'],'caption-'+c['id']+'-%'),
                '只能播报本次通话、本阶段点名的 AI 对应答复',409)
            db.rate(('floor',mid),15)
            self.give_floor(c,dict(id=seq))
            return {}
        require(op=='call_mute' and type(p.get('muted')) is bool,'通话请求无效',400)
        if me['muted']!=p['muted']:
            me['muted']=p['muted']
            if me['muted']:
                me.update(permit='',focus=0,talking=0,sharing=False)
            c['rev']+=1
        return {}
