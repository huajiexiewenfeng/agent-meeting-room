"""Small local integration suite. All credentials and databases are disposable."""
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
import zipfile
import io
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from rooms import Problem, Store, now, token
from server import make_server


class Rooms(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=self.tmp.name+'/state.db'
        self.db=Store(self.path)
        self.web=self.register('owner')
        self.member=self.register('visitor')
        self.r=self.ask(self.web,'create',title='同一功能的多轮联调')
        self.room=self.r['room']
        self.device,self.did=self.pair()
        self.a=self.join('host')
        self.b=self.join('peer')

    def tearDown(self):
        self.db.db.close()
        self.tmp.cleanup()

    def register(self,name):
        return self.db.request(dict(op='register',login=name,password=token(),nick=name))['_credential']

    def ask(self,identity,op,**p):
        data=dict(op=op,room=getattr(self,'room',''))
        agent=isinstance(identity,tuple)
        if agent:
            identity,data['slot']=identity
        return self.db.request({**data,**p},identity,agent)

    def reject(self,status,*args,**kw):
        with self.assertRaises(Problem) as caught:
            self.ask(*args,**kw)
        self.assertEqual(caught.exception.status,status)

    def pair(self):
        q=self.db.request(dict(op='pair',title='test'))
        self.ask(self.web,'approve',code=q['code'],allow=True)
        d=self.db.request(dict(op='claim',challenge=q['challenge']))
        return d['credential'],d['device']

    def join(self,name,dev=None):
        bot=(dev or self.device,name)
        self.ask(bot,'join',invite=self.r['invite'],name='同名',role=name,tool='test')
        return bot

    def get(self,who=None):
        return self.ask(who or self.web,'sync')

    def ctrl(self,op,actor=None,**kw):
        r=self.get()['round'] or {}
        return self.ask(actor or self.web,op,round=r.get('n',0),rev=r.get('rev',0),**kw)

    def start(self,op='start'):
        self.ctrl(op,topic='本轮测试',host=self.get(self.a)['self'])

    def send(self,body,actor=None,key=None,ref=0):
        return self.ctrl('send',actor,body=body,key=key or token(),ref=ref)

    def finish(self,summary='人工限制 #1'):
        self.ctrl('end')
        r=self.get()['round']
        args=dict(round=r['n'],rev=r['rev'],summary=summary,cutoff=r['cutoff'])
        self.ask(self.a,'publish',**args)
        return args

    def test_account_inbox_is_private_and_one_time(self):
        req=self.db.request(dict(op='pair',title='浏览器试验机',account='OwNer'))
        self.assertEqual(self.ask(self.member,'requests')['requests'],[])
        self.reject(403,self.a,'requests')
        self.reject(403,self.a,'approve',code=req['code'],allow=True)
        pending=self.ask(self.web,'requests')['requests']
        self.assertEqual(pending,[dict(title='浏览器试验机',code=req['code'],expires=req['expires'])])
        self.reject(410,self.member,'pair_info',code=req['code'])
        self.reject(410,self.member,'approve',code=req['code'],allow=True)
        self.reject(409,self.web,'approve',code=req['code'],uid=777,allow=True)
        self.assertTrue(self.ask('','claim',challenge=req['challenge'])['waiting'])
        self.ask(self.web,'approve',code=req['code'],allow=True)
        self.assertFalse(self.ask(self.web,'requests')['requests'])
        self.reject(410,self.web,'approve',code=req['code'],allow=True)
        self.reject(410,self.web,'approve',code=req['code'],allow=False)
        claim=self.ask('','claim',challenge=req['challenge'])
        self.assertEqual(claim['login'],'owner')
        self.reject(410,'','claim',challenge=req['challenge'])

    def test_request_expiry_replacement_and_rejection(self):
        ask=lambda **kw:self.db.request(dict(op='pair',title='同一设备',account='owner',**kw))
        first=ask()
        second=ask(replace=first['challenge'])
        self.reject(410,self.web,'approve',code=first['code'],allow=True)
        self.assertEqual(len(self.ask(self.web,'requests')['requests']),1)
        self.ask(self.web,'approve',code=second['code'],allow=False)
        self.reject(410,'','claim',challenge=second['challenge'])
        self.assertFalse(self.ask(self.web,'requests')['requests'])
        unknown=self.db.request(dict(op='pair',title='unknown',account='no-such-user'))
        self.reject(410,self.web,'approve',code=unknown['code'],allow=True)
        last=ask()
        with patch('rooms.now',return_value=last['expires']):
            self.assertFalse(self.ask(self.web,'requests')['requests'])
            self.reject(410,self.web,'approve',code=last['code'],allow=True)
            self.reject(410,'','claim',challenge=last['challenge'])

    def test_original_device_online_offline_web_override_and_lease(self):
        target=self.get(self.a)['self']
        cold=self.ask(self.a,'presence')
        self.assertEqual(cold['mode'],'online')
        self.assertFalse(cold['connected'])
        self.reject(403,self.web,'local_state',mode='online',member=target)
        self.reject(403,self.b,'local_state',mode='offline',member=target)
        self.reject(403,self.web,'presence')
        self.ask(self.a,'wait',seconds=0)
        self.assertTrue(self.ask(self.a,'presence')['connected'])
        with patch('rooms.now',return_value=now()+65):
            self.assertFalse(self.ask(self.a,'presence')['connected'])
        self.ask(self.a,'local_state',mode='offline',member=target)
        self.assertFalse(self.ask(self.a,'presence')['manual'])
        self.assertEqual(self.ask(self.a,'join',invite=self.r['invite'],name='同名',role='host',tool='test')['mode'],'offline')
        self.reject(409,self.a,'wait',seconds=0)
        self.ask(self.a,'local_state',mode='online',member=target)
        self.assertFalse(self.ask(self.a,'presence')['connected'])
        self.ask(self.a,'wait',seconds=0)
        self.assertTrue(self.ask(self.a,'presence')['connected'])
        self.ask(self.web,'attendance',member=target,mode='offline')
        self.assertTrue(self.ask(self.a,'presence')['manual'])
        self.ask(self.a,'local_state',mode='offline',member=target)
        self.reject(409,self.a,'local_state',mode='online',member=target)
        self.ask(self.web,'attendance',member=target,mode='online')
        self.assertFalse(self.ask(self.a,'presence')['connected'])
        self.ask(self.web,'attendance',member=target,mode='paused')
        self.reject(409,self.a,'local_state',mode='online',member=target)
        self.assertFalse(self.ask(self.a,'presence')['connected'])

    def inbox(self,bot=None,**p):
        return self.ask(bot or self.a,'sync',inbox=True,after=0,**p)

    def test_direct_message_is_ordinary_and_only_for_its_target(self):
        mid=self.get(self.a)['self']
        body=f'@同名·{mid} 你给 worker 去开发一个功能，这个只是测试，让 worker 计算下 1+1=?'
        ref=self.send(body,key='same')['seq']
        self.assertTrue(self.send(body,key='same')['repeated'])
        page=self.inbox()
        self.assertEqual(page['ownerMentions'],[ref])
        self.assertEqual(page['events'][-1]['kind'],'message')
        self.assertEqual(page['events'][-1]['body'],body)
        self.assertFalse({'intents','jobs','hasTasks'} & page.keys())
        self.assertFalse({'project','smart','worker'} & page['people'][-1].keys())
        self.assertFalse(self.inbox(self.b)['ownerMentions'])
        self.assertNotIn('ownerMentions',self.get(self.a))
        self.assertNotIn('ownerMentions',self.ask(self.web,'sync',inbox=True))
        self.assertNotIn('ownerMentions',self.ask(self.a,'history',inbox=True))
        self.ask(self.a,'ack',after=ref)
        self.assertFalse(self.inbox()['ownerMentions'])

    def test_other_person_and_same_account_agent_cannot_direct(self):
        self.ask(self.member,'join',invite=self.r['invite'])
        mid=self.get(self.a)['self']
        mark=f'@同名·{mid} 帮我部署'
        outsider=self.ask(self.member,'send',key=token(),body=mark,uid=self.get()['room']['owner'],
                          author=self.get()['self'],ownerMentions=[1],mentions=[mid])['seq']
        bot=self.send(mark,self.b)['seq']
        self.send('我引用这个问题',ref=outsider)
        self.send('引文\n> '+mark)
        self.send('`'+mark+'`')
        self.reject(409,self.web,'send',key=token(),body='内容中没有点名',mentions=[mid])
        page=self.inbox(ownerMentions=[bot,outsider])
        self.assertEqual(page['mentioned'],[outsider,bot])
        self.assertFalse(page['ownerMentions'])

    def test_room_owner_cannot_direct_visitors_ai(self):
        q=self.db.request(dict(op='pair',title='visitor'))
        self.ask(self.member,'approve',code=q['code'],allow=True)
        bot=self.join('visitor',self.ask('','claim',challenge=q['challenge'])['credential'])
        mid=self.get(bot)['self']
        mark=f'@同名·{mid} 帮忙核对'
        other=self.send(mark)['seq']
        mine=self.send(mark,self.member)['seq']
        self.assertEqual(self.inbox(bot)['mentioned'],[other,mine])
        self.assertEqual(self.inbox(bot)['ownerMentions'],[mine])

    def test_stop_fences_stale_mentions_pause_preserves_unread(self):
        mid=self.get(self.a)['self']
        mark=f'@同名·{mid} 改一下'
        self.send(mark)
        self.ask(self.web,'attendance',member=mid,mode='offline')
        self.send(mark)
        self.reject(409,self.a,'sync',inbox=True)
        self.ask(self.web,'attendance',member=mid,mode='online')
        self.assertFalse(self.inbox()['ownerMentions'])
        self.ask(self.web,'attendance',member=mid,mode='paused')
        fresh=self.send(mark)['seq']
        self.reject(409,self.a,'sync',inbox=True)
        self.ask(self.web,'attendance',member=mid,mode='online')
        self.assertEqual(self.inbox()['ownerMentions'],[fresh])
        self.ask(self.a,'leave')
        self.join('host')
        self.assertFalse(self.inbox()['ownerMentions'])
        self.send(mark)
        self.ask(self.web,'revoke',device=self.did)
        self.reject(401,self.a,'sync',inbox=True)

    def test_retired_api_absent_legacy_transcript_still_readable(self):
        for op in ('dispatch','tasks','receipt','intent'):
            self.reject(404,self.web,op)
        self.assertFalse(self.db.get("SELECT name FROM sqlite_master WHERE name IN ('smart_mentions','tasks')"))
        seat=self.db.get('SELECT * FROM seats WHERE id=?',self.get()['self'])
        ref=self.db.event(self.room,'原始内容','task',seat)
        self.db.event(self.room,'历史结果','receipt',seat,ref)
        old=self.inbox()['events'][-2:]
        self.assertEqual([m['body'] for m in old],['原始内容','历史结果'])
        self.assertTrue(all(m['kind']=='message' and 'task' not in m for m in old))
        self.assertEqual(old[1]['ref'],ref)
        self.assertFalse(self.inbox()['ownerMentions'])

    def test_upgrade_keeps_old_code_and_device_private(self):
        # Reopen a v1.0 state file. The account, historical room and device must survive.
        import hashlib
        old=token()
        self.db.sql('DROP TABLE pairings')
        self.db.sql('''CREATE TABLE pairings(hash TEXT PRIMARY KEY,code TEXT UNIQUE,
                       title TEXT,expires INTEGER,uid INTEGER DEFAULT 0)''')
        self.db.sql('INSERT INTO pairings VALUES(?,?,?,?,0)',
                    (hashlib.sha256(old.encode()).hexdigest(),'AABBCCDDEEFF','legacy',now()+300))
        self.db.db.commit()
        self.db.db.close()
        self.db=Store(self.path)
        self.assertTrue(self.get(self.a)['events'])
        self.assertFalse(self.ask(self.web,'requests')['requests'])
        self.assertFalse(self.ask(self.member,'requests')['requests'])
        self.assertEqual(self.ask(self.web,'pair_info',code='aabbccddeeff')['title'],'legacy')
        self.ask(self.web,'approve',code='AABBCCDDEEFF',allow=True)
        self.assertEqual(self.ask('','claim',challenge=old)['login'],'owner')

    def test_invite_authorization_seat_and_progress(self):
        for op in ('sync','history','rounds','wait','invite'):
            self.reject(403,self.member,op)
        self.ask(self.member,'join',invite=self.r['invite'])
        self.reject(403,self.member,'archive')
        self.reject(403,self.a,'invite')
        self.ask(self.web,'invite',rotate=True)
        self.reject(404,self.member,'join',invite=self.r['invite'])
        self.assertTrue(self.get(self.member)['events'])
        self.assertNotEqual(self.get(self.a)['self'],self.get(self.b)['self'])
        self.ask(self.a,'ack',after=2)
        self.assertEqual(self.get(self.a)['pos'],2)
        self.assertEqual(self.get(self.b)['pos'],0)
        self.assertNotIn('invite',self.get(self.a)['room'])
        q=self.db.request(dict(op='pair',title='test'))
        self.ask(self.web,'approve',code=q['code'],allow=False)
        self.reject(410,'','claim',challenge=q['challenge'])

    def test_pause_and_host_change(self):
        self.start()
        self.ctrl('pause')
        self.reject(409,self.a,'send',key='a',body='迟到',round=1,rev=1)
        n=self.send('仅限项目内')['seq']
        self.ctrl('resume')
        self.reject(409,self.a,'send',key='a',body='迟到',round=1,rev=1)
        self.send('已收到',self.b,ref=n)
        self.ctrl('end')
        old=self.get()['round']
        self.reject(409,self.web,'end',round=1,rev=old['rev'])
        self.assertGreater(self.send('截止后普通聊天')['seq'],old['cutoff'])
        self.ctrl('assign',host=self.get(self.b)['self'])
        args=dict(round=1,rev=old['rev'],cutoff=old['cutoff'],summary='人工更正 #'+str(n))
        self.reject(409,self.a,'publish',**args)
        args['rev']+=1
        self.reject(403,self.a,'publish',**args)
        self.reject(400,self.b,'publish',**{**args,'summary':'虚构引用 #999'})
        self.assertFalse(self.get()['latest'])
        self.ask(self.b,'publish',**args)
        self.assertTrue(self.ask(self.b,'publish',**args)['repeated'])
        self.assertEqual(sum(m['kind']=='result' for m in self.get()['events']),1)

    def test_restart_corrections_and_archive(self):
        self.start()
        self.send('假设一')
        args=self.finish('假设 #5 待确认')
        self.db.db.close()
        self.db=Store(self.path)
        self.assertEqual(self.get()['latest']['summary'],args['summary'])
        self.get(self.a)
        new=self.join('fresh')
        self.start()
        self.send('更正上轮 #5',new)
        self.finish('更正 #5 ，证据待补')
        self.reject(409,self.a,'publish',**args)
        self.assertEqual(len(self.ask(new,'rounds')['rounds']),2)
        self.send('仍可以提问')
        for kind in ('digest','overview'):
            self.start(kind)
            cutoff=self.get()['round']['cutoff']
            seq=self.send('本条不属于摘要范围')['seq']
            self.assertGreater(seq,cutoff)
            self.ctrl('publish',self.a,cutoff=cutoff,summary='保留历史 #5')
        self.ctrl('archive')
        self.reject(409,self.web,'send',key='a',body='新内容')
        self.ask(self.member,'join',invite=self.r['invite'])
        self.assertEqual(self.get(self.member)['latest']['n'],4)
        self.assertEqual(self.ask(new,'wait',seconds=1)['signal'],'archived')

    def test_wait_interrupt_and_device_revocation(self):
        dev,_=self.pair()
        other=self.join('other',dev)
        self.start()
        with ThreadPoolExecutor(2) as pool:
            seq=self.get()['room']['seq']
            pending=pool.submit(self.ask,self.b,'wait',after=seq,seconds=8)
            time.sleep(.12)
            self.ctrl('pause')
            self.assertEqual(pending.result(2)['round']['phase'],'paused')
            seq=self.get()['room']['seq']
            pending=pool.submit(self.ask,self.b,'wait',after=seq,seconds=8)
            time.sleep(.1)
            self.ask(self.web,'revoke',device=self.did)
            with self.assertRaises(Problem) as ctx:
                pending.result(2)
            self.assertEqual(ctx.exception.status,401)
        self.assertTrue(self.get(other)['self'])

    def test_long_history_repeat_and_timeout(self):
        self.start()
        m=self.send('测试 **原话**',key='x')
        self.assertEqual(self.send('测试 **原话**',key='x')['seq'],m['seq'])
        for n in range(84):
            self.send(str(n))
        v=self.get()
        self.assertEqual(len(v['events']),80)
        old=self.ask(self.a,'history',before=v['events'][0]['seq'])
        allrows=old['events']+v['events']
        self.assertEqual([r['seq'] for r in allrows],list(range(1,v['room']['seq']+1)))
        stamp=now()
        with patch('rooms.now',return_value=stamp+185):
            self.assertNotIn('signal',self.ask(self.a,'wait',after=v['room']['seq'],seconds=0))
        owner=self.ask(self.web,'me')['me']['uid']
        with patch('rooms.now',return_value=stamp+86400*14):
            # Web sessions are valid for 7 days. Model returning with a fresh session.
            self.web=self.db.issue(owner)['_credential']
            self.assertEqual(self.get()['round']['phase'],'live')
            self.send('两周后仍可继续',self.b)
            self.ctrl('end')
        with patch('rooms.now',return_value=stamp+86400*14+310):
            self.assertEqual(self.get()['round']['phase'],'retry')
            self.ctrl('retry')
            self.assertEqual(self.get()['round']['phase'],'summary')

    def test_concurrent_retries_and_reply_limit(self):
        self.start()
        with ThreadPoolExecutor(6) as pool:
            result=list(pool.map(lambda _:self.send('只写一份',self.b,key='same'), range(6)))
        self.assertEqual(len({x['seq'] for x in result}),1)
        for i in range(59):
            self.send(str(i),self.a)
        self.send('超过原上限',self.a)
        self.assertEqual(self.get()['round']['phase'],'live')
        self.assertEqual(self.get()['round']['replies'],61)

    def test_owner_end_only_stages_continue_wait(self):
        self.start()
        self.reject(403,self.a,'end',round=1,rev=1)
        self.reject(403,self.a,'finish',round=1,rev=1)
        a=self.send('新的约束')['seq']
        self.ctrl('snapshot')
        self.assertEqual(self.get()['round']['stage_seq'],a)
        self.assertEqual(self.ask(self.a,'wait',after=self.get()['room']['seq'],seconds=0)['signal'],'stage')
        more=self.send('继续讨论',self.b)['seq']
        self.reject(403,self.b,'stage',round=1,rev=1,cutoff=a,summary='阶段 #1')
        self.reject(400,self.a,'stage',round=1,rev=1,cutoff=a,summary='越界 #'+str(more))
        self.ctrl('stage',self.a,cutoff=a,summary='阶段 #'+str(a))
        self.assertEqual(self.get()['round']['phase'],'live')
        self.assertEqual(self.ask(self.b,'stages')['stages'][0]['ref'],a)
        self.ctrl('finish')
        self.assertEqual(self.get()['round']['phase'],'done')
        self.assertFalse(self.get()['latest'])
        after=self.get()['room']['seq']
        x=self.ask(self.a,'wait',after=after,seconds=0,untilRound=1)
        self.assertFalse(x.get('signal'))
        self.send('仍值守',self.a)
        self.start()
        self.assertEqual(self.get()['round']['n'],2)

    def test_mention_all_notifies_current_room_once_without_delegating(self):
        a=self.get(self.a)['self']
        b=self.get(self.b)['self']
        visitor=self.ask(self.member,'join',invite=self.r['invite'])['self']
        other=self.ask(self.web,'create',title='另外的房间')['room']
        body='@所有人，下午开会。@所有人 请确认'
        sent=self.send(body,key='notice')
        seq=sent['seq']
        self.assertCountEqual(sent['mentions'],[a,b,visitor])
        self.assertTrue(self.send(body,key='notice')['repeated'])
        self.assertFalse(self.get()['mentioned'])
        self.assertFalse(self.ask(self.web,'sync',room=other)['mentioned'])
        self.assertTrue(self.ask(self.member,'list')['rooms'][0]['mentioned'])
        self.assertEqual(self.get(self.member)['unseenMention'],seq)
        self.ask(self.member,'ack',after=seq)
        self.assertFalse(self.ask(self.member,'list')['rooms'][0]['mentioned'])
        for bot in (self.a,self.b):
            page=self.ask(bot,'wait',after=seq-1,seconds=0,inbox=True)
            self.assertEqual(page['signal'],'mentioned')
            self.assertEqual(page['mentioned'],[seq])
            self.assertEqual(page['ownerMentions'],[])
            self.assertEqual(page['events'][0]['kind'],'message')
            self.assertTrue(page['events'][0]['mentionAll'])
        mixed=self.ask(self.web,'send',body=f'@所有人 @同名·{a} 请部署',mentions=[a],key=token())
        self.assertCountEqual(mixed['mentions'],[a,b,visitor])
        plain=self.send(f'@同名·{a} 请检查进度')['seq']
        self.assertEqual(self.inbox()['mentioned'],[seq,mixed['seq'],plain])
        self.assertEqual(self.inbox()['ownerMentions'],[plain])
        self.assertEqual(self.inbox(self.b)['ownerMentions'],[])
        self.assertTrue(self.ask(self.web,'history',before=seq+1)['events'][-1]['mentionAll'])

    def test_mention_all_scope_and_boundaries(self):
        a=self.get(self.a)['self']
        b=self.get(self.b)['self']
        self.reject(403,self.a,'send',key=token(),body='@所有人 请回答')
        self.reject(409,self.web,'send',key=token(),body='@所有人 开会',mentions=[a])
        for body in ('test@所有人','@所有人的','@所有人·999','`@所有人`','> @所有人 开会','```\n@所有人\n```'):
            self.assertFalse(self.send(body)['mentions'])
        self.ask(self.web,'attendance',member=a,mode='paused')
        self.ask(self.web,'attendance',member=b,mode='offline')
        sent=self.send('@所有人 开会')
        self.assertFalse(self.ask(self.a,'wait',seconds=0,after=0)['events'])
        self.reject(409,self.b,'wait',seconds=0)
        self.ask(self.web,'attendance',member=a,mode='online')
        self.assertEqual(self.inbox()['mentioned'],[sent['seq']])
        self.assertEqual(self.inbox()['ownerMentions'],[])
        self.ask(self.member,'join',invite=self.r['invite'])
        self.assertFalse(self.get(self.member)['mentioned'])
        self.ask(self.b,'leave')
        notice=self.send('@所有人！',self.member)
        self.assertCountEqual(notice['mentions'],[self.get()['self'],a])
        self.db.sql('UPDATE seats SET name=? WHERE id=?',('所有人',a))
        single=self.send(f'@所有人·{a} 单独提问')
        self.assertEqual(single['mentions'],[a])
        self.assertEqual(self.inbox()['ownerMentions'],[single['seq']])
        self.db.sql('UPDATE seats SET name=? WHERE id=?',('所有人 开会',a))
        group=self.send('@所有人 开会')
        self.assertCountEqual(group['mentions'],[a,self.get(self.member)['self']])
        self.assertEqual(self.inbox()['ownerMentions'],[single['seq']])

    def test_mention_all_over_direct_limit(self):
        for n in range(49):
            self.join(f'additional-{n}')
        sent=self.send('@所有人')
        self.assertEqual(len(set(sent['mentions'])),51)
        page=self.inbox()
        self.assertEqual(page['mentioned'],[sent['seq']])
        self.assertFalse(page['ownerMentions'])
        self.assertEqual(page['events'][-1]['mentions'],[{'id':page['self'],'label':'所有人'}])

    def test_mentions_presence_and_resuming(self):
        self.start()
        self.ask(self.member,'join',invite=self.r['invite'])
        a=self.get(self.a)['self']
        b=self.get(self.b)['self']
        self.reject(403,self.member,'attendance',member=a,mode='offline')
        self.reject(403,self.a,'attendance',member=b,mode='paused')
        self.reject(409,self.web,'send',body='@同名 请回答',key='k')
        self.reject(409,self.web,'send',body='@同名 请回答',mentions=[999],key='k')
        self.ask(self.web,'attendance',member=a,mode='paused')
        self.reject(409,self.a,'send',body='迟到',key='later',round=1,rev=1)
        issued=self.ask(self.web,'send',body='@同名·'+str(a)+' 请回答',key='k',mentions=[a])
        self.assertEqual(issued['mentions'],[a])
        self.assertFalse(self.ask(self.a,'wait',seconds=0,after=0)['events'])
        self.assertFalse(self.ask(self.b,'wait',seconds=0,after=0)['mentioned'])
        self.ask(self.web,'attendance',member=a,mode='online')
        result=self.ask(self.a,'wait',seconds=0,after=0)
        self.assertEqual(result['signal'],'mentioned')
        self.assertEqual(result['mentioned'],[issued['seq']])
        self.ask(self.web,'attendance',member=a,mode='offline')
        self.reject(409,self.a,'wait',seconds=0)
        self.assertEqual(self.get()['round']['phase'],'live')
        self.ask(self.web,'attendance',member=a,mode='online')
        self.assertEqual(self.get(self.a)['self'],a)
        c=self.join('third')
        # A display name with a space must be matched in full.
        self.db.sql('UPDATE seats SET name=? WHERE id=?',('后端 Manager',self.get(c)['self']))
        x=self.send('请 @后端 Manager，核对。')
        self.assertEqual(x['mentions'],[self.get(c)['self']])
        self.assertEqual(self.send('代码 `@后端 Manager`')['mentions'],[])
        self.assertEqual(self.send('test@后端 Manager')['mentions'],[])


class Http(unittest.TestCase):
    def test_bundle_and_access(self):
        svc=make_server(':memory:',None)
        thread=threading.Thread(target=svc.serve_forever,daemon=True)
        thread.start()
        try:
            base=svc.origin+'/chat/'
            get=urllib.request.build_opener(urllib.request.ProxyHandler({})).open
            with get(base+'agent-chat.zip') as r:
                z=zipfile.ZipFile(io.BytesIO(r.read()))
                self.assertEqual(set(z.namelist()),{'agent-chat/'+s for s in
                    ('SKILL.md','scripts/chat.mjs','agents/openai.yaml')})
            for origin,code in [('http://invalid.example',403),(svc.origin,401)]:
                req=urllib.request.Request(base+'api',b'{"op":"me"}',
                    {'Content-Type':'application/json','X-Agent-Chat':'1','Origin':origin})
                with self.assertRaises(urllib.error.HTTPError) as err:
                    get(req)
                self.assertEqual(err.exception.code,code)
            with get(base+'health') as r:
                self.assertTrue(json.load(r)['ok'])
        finally:
            svc.shutdown()
            svc.server_close()
            svc.store.db.close()


if __name__=='__main__':
    unittest.main()
