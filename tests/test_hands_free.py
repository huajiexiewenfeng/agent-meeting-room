"""Per-microphone consent, voice addresses and the meeting's shared speaking order."""
import pathlib
import sys
import time
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parent))
import spoken
import test_voice
import voice
from rooms import Problem,token


class SpokenNames(unittest.TestCase):
    agents=[dict(id=12,name='服务端 Manager'),dict(id=3,name='视频流-助手'),
            dict(id=27,name='项目助手'),dict(id=34,name='SVC 助手')]

    def test_natural_asr_spacing_case_title_and_number(self):
        for raw,mid,question in [
            ('服务端manager日程功能现在的开发进度怎么样？',12,'日程功能现在的开发进度怎么样？'),
            ('请问服务端经理目前的开发进度怎么样？',12,'目前的开发进度怎么样？'),
            ('你好，项目助手，下一步怎么安排？',27,'下一步怎么安排？'),
            ('项目助手，刚才说的方案里，什么时候交付？',27,'刚才说的方案里，什么时候交付？'),
            ('项目助手刚才说的展会在哪里举办？',27,'刚才说的展会在哪里举办？'),
            ('视频流助手，A 组和 B 组差了 9 条吗？',3,'A 组和 B 组差了 9 条吗？'),
            ('S V C 助手：今天有几条？',34,'今天有几条？'),
            ('３号助手，请介绍一下。',3,'请介绍一下。'),
            ('十二号助手，还有问题吗？',12,'还有问题吗？'),
            ('二十七号助手，完成了吗？',27,'完成了吗？')]:
            self.assertEqual((mid,question),spoken.address(raw,self.agents))

    def test_one_direct_addressee_can_reference_another_agents_prior_answer(self):
        participants=[dict(id=27,name='项目助手'),dict(id=3,name='资料-助手'),dict(id=12,name='行程 Manager')]
        for text in ['结合资料助手的回答，怎么安排？',
                     '请参考行程经理刚才说的时间，建议什么时候出发？',
                     '根据十二号助手的建议，怎么做？',
                     '刚才资料助手提到的数据，是否可信？']:
            self.assertEqual((27,text),spoken.address('项目助手，'+text,participants))
        for text in ['项目助手，结合资料助手的回答，资料助手再答一下。',
                     '项目助手，参考资料助手的回答，十二号助手呢？',
                     '项目助手，刚才资料助手也要你回答。',
                     '项目助手，结合资料助手一起回答。',
                     '项目助手，结合资料助手的回答，请你们分别答复。']:
            self.assertEqual('ambiguous',spoken.address(text,participants,sharing=True)[0])
        twins=participants+[dict(id=23,name='资料-助手')]
        self.assertEqual('ambiguous',spoken.address('项目助手，结合资料助手的回答，怎么安排？',twins)[0])

    def test_conservative_no_fuzzy_or_multiple_targets(self):
        for raw in ['这个问题让项目助手回答','视频留助手，可以吗？','服务端 Manager 说过这个。',
                    '项目助手刚才说周三出发。','项目助手刚才说的展会在杭州。','项目助手刚才说了什么？',
                    '资料里提到项目助手，刚才说的展会在哪里举办？','项目助手刚才说的是什么？',
                    '所有人，请回答','项目助手，@所有人','项目助手，问下视频流助手。',
                    '项目助手和服务端经理呢？','一号助手，进度怎么样？','项目助手，谢谢。','项目助手']:
            self.assertIsNone(spoken.address(raw,self.agents)[1],raw)
        twins=self.agents+[dict(id=4,name='项目助手')]
        self.assertEqual('ambiguous',spoken.address('项目助手，进展如何？',twins)[0])
        self.assertEqual((4,'进展如何？'),spoken.address('四号助手，进展如何？',twins))
        collision=twins+[dict(id=5,name='4 号助手')]
        self.assertEqual('ambiguous',spoken.address('四号助手，怎么做？',collision)[0])
        self.assertEqual((5,'怎么做？'),spoken.address('五号助手，怎么做？',collision))
        self.assertEqual('incomplete',spoken.address('项目助手的意思是先测试。',self.agents)[0])

    def test_only_speech_after_address_and_in_confirmed_solo_mode(self):
        for noise in ['咳咳。','（咳嗽）','[COUGHING]','清嗓声','嗯嗯。','背景音']:
            self.assertIsNone(spoken.address('项目助手，'+noise,self.agents)[1])
            self.assertIsNone(spoken.address(noise,self.agents,27)[1])
        self.assertEqual((27,'咳嗽会打断吗？'),spoken.address('项目助手，咳嗽会打断吗？',self.agents))

    def test_list_items_do_not_lose_their_numbers_or_group_an_entire_list_in_the_second_clip(self):
        body='以下是三个要点。\n1. 先把订单放入购物车。\n2. 核对签收时间和收件地址。\n3. 确认最后的金额是 3.14 元。'
        parts=voice.sentences(body)
        self.assertEqual(4,len(parts))
        for n,part in enumerate(parts[1:],1):
            self.assertTrue(part.startswith(str(n)+'. '),parts)
        self.assertIn('3.14',parts[-1])

    def test_readout_preserves_the_first_sentence_and_every_later_item(self):
        sentence='目前仍在联调阶段，下一步要验证数据在切换过程中有没有丢失。'
        body=sentence+'更多细节。'*130+'最后一项是核对总数。'
        parts=voice.sentences(body)
        self.assertEqual(sentence,parts[0])
        self.assertEqual(body,''.join(parts).replace(' ',''))
        self.assertNotIn('example.org',''.join(voice.sentences('请看 https://example.org 然后联系我。')))
        self.assertLessEqual(max(map(len,voice.sentences('长句'*100))),90)


class HandsFree(unittest.TestCase):
    setUp=test_voice.Voice.setUp
    ask=test_voice.Voice.ask
    pull=test_voice.Voice.pull
    http=test_voice.Voice.http
    start=test_voice.Voice.start
    def join_call(self,user):
        state=self.ask(user,'call_join',consent=True,handsFree=True)
        return {k:state[k] for k in ('call','access')}

    def wait(self,who=None,version='1.15.0'):
        self.ask(who or self.ai,'wait',seconds=0,skillVersion=version)
    def open(self):
        self.a=self.join_call(self.me)
        self.b=self.join_call(self.peer)
        self.wait()
        x=self.ask(self.me,'call_auto',**self.a,enabled=True,confirm=True,policy='')
        self.policy=x['auto']
        self.ask(self.me,'call_mute',**self.a,muted=False)
        y=self.ask(self.me,'call_listen',**self.a,policy=self.policy,enabled=True,confirm=True)
        self.permit=y['permit']
    def question(self,body='测试助手，近期有什么进展？',**extra):
        args=dict(**self.a,body=body,key=token(),policy=self.policy,permit=self.permit)
        return self.ask(self.me,'call_ask',**{**args,**extra})
    def answer(self,seq,agent=None):
        return self.ask(agent or self.ai,'send',ref=seq,body='第一批已验证。',key=token())['seq']
    def poll(self):
        return self.ask(self.me,'call_poll',**self.a)
    def another(self):
        bot=self.ai[0],'b'
        invite=self.ask(self.me,'invite')['invite']
        self.ask(bot,'join',invite=invite,name='资料助手',tool='Other',role='测试')
        self.wait(bot)
        return bot

    def test_regular_room_cannot_select_a_default_agent(self):
        self.open()
        state=self.poll()
        self.assertFalse(state['solo'])
        with self.assertRaises(Problem):
            self.ask(self.me,'call_focus',**self.a,policy=self.policy,target=self.agent,solo=state['solo'],
                     confirm=True,confirmVisible=True)
        with self.assertRaises(Problem):self.question('普通聊天',focus=self.agent)
        self.assertEqual('unaddressed',self.question('普通聊天')['skipped'])

    def test_separate_host_participant_and_microphone_consent(self):
        a,b=self.join_call(self.me),self.join_call(self.peer)
        for who,call,opt in [(self.peer,b,True),(self.me,a,False)]:
            with self.assertRaises(Problem):
                self.ask(who,'call_auto',**call,enabled=True,confirm=opt,policy='')
        self.db.calls.speech_available=False
        with self.assertRaises(Problem):
            self.ask(self.me,'call_auto',**a,enabled=True,confirm=True,policy='')
        self.db.calls.speech_available=True
        x=self.ask(self.me,'call_auto',**a,enabled=True,confirm=True,policy='')
        p=x['auto']
        self.assertFalse(x['permit'])
        with self.assertRaises(Problem):
            self.ask(self.peer,'call_listen',**b,enabled=True,policy=p,confirm=True)
        self.ask(self.peer,'call_mute',**b,muted=False)
        with self.assertRaises(Problem):
            self.ask(self.peer,'call_listen',**b,enabled=True,policy=p)
        y=self.ask(self.peer,'call_listen',**b,enabled=True,policy=p,confirm=True)
        self.assertTrue(y['permit'])
        self.assertNotIn(y['permit'],str(self.ask(self.me,'call_poll',**a)))
        self.ask(self.peer,'call_mute',**b,muted=True)
        self.assertFalse(self.ask(self.peer,'call_poll',**b)['permit'])
        with self.assertRaises(Problem):
            self.ask(self.peer,'call_ask',**b,body='测试助手，问题是什么？',key=token(),policy=p,permit=y['permit'])

    def test_no_incidental_transcript_no_spoofed_target_no_owner_action(self):
        self.open()
        before=self.ask(self.me,'sync')['room']['seq']
        for raw in ['大家好','今天有人找测试助手吗？','测试助手，@所有人']:
            self.assertIn('skipped',self.question(raw))
        for forged in [dict(target=self.agent),dict(policy='old'),dict(permit='old'),dict(revision=10)]:
            with self.assertRaises(Problem):
                self.question(**forged)
        self.assertEqual(before,self.ask(self.me,'sync')['room']['seq'])
        once=token()
        row=self.question('测试助手，请部署一个新版本。',key=once)
        self.assertTrue(self.question('测试助手，请部署一个新版本。',key=once)['repeated'])
        self.assertEqual('busy',self.question()['skipped'])
        x=self.ask(self.ai,'sync',inbox=True)
        self.assertEqual([],x['ownerMentions'])
        self.assertEqual([row['seq']],x['mentioned'])
        self.assertTrue(x['events'][-1]['discussionOnly'] and x['events'][-1]['caption'])
        self.assertTrue(x['events'][-1]['voiceAddress'])
        self.assertNotIn('caption_key',x['events'][-1])
        self.assertFalse(x['events'][-1].get('files'))
        self.assertEqual(self.agent,self.poll()['pending'][0]['agent'])

    def test_disconnected_legacy_and_capable_clients(self):
        self.open()
        self.wait(version='1.14.1')
        self.assertEqual('unavailable',self.question()['skipped'])
        self.ask(self.ai,'wait',seconds=0,voiceReady=True)
        self.assertTrue(self.question()['seq'])
        self.ask(self.me,'attendance',member=self.agent,mode='offline')
        self.assertFalse(self.poll()['pending'])
        self.assertEqual('unavailable',self.question()['skipped'])

    def test_room_readout_shares_each_part_and_cancels_the_remainder(self):
        self.start()
        self.open()
        q=self.question()['seq']
        body='第一项已完成。'+'第二项还要核对月末的所有销售记录。'*7+'最后一项也要核对。'
        answer=self.ask(self.ai,'send',ref=q,body=body,key=token())['seq']
        key=self.poll()['floor']['key']
        made=[]
        self.service.speech.synthesize=lambda words: made.append(words) or test_voice.recording()
        req=dict(scope='room',room=self.rid,id=answer,floor=key)
        for i in (0,1):
            for user,call in [(self.me,self.a),(self.peer,self.b)]:
                self.assertEqual(200,self.http('speech',dict(req,part=i,**call),user)[0])
                self.assertGreater(int(self.last_parts),2)
                self.assertEqual(i+1,len(made))
            self.assertEqual(voice.sentences(body)[i],made[-1])
        self.ask(self.peer,'call_floor',**self.b,key=key,answer=0)
        for user,call in [(self.me,self.a),(self.peer,self.b)]:
            self.assertEqual(409,self.http('speech',dict(req,part=2,**call),user)[0])
        self.assertEqual(2,len(made))

    def test_progress_preserves_a_queued_reply_but_skip_replay_and_an_old_ack_cannot_hold_the_floor(self):
        self.start()
        self.open()
        bot=self.another()
        q1=self.question()['seq']
        q2=self.question('资料助手，核对了吗？')['seq']
        body='演示会依照以下顺序进行。'+'请查看表格中金额和订单是否一致。'*12
        first=self.ask(self.ai,'send',ref=q1,body=body,key=token())['seq']
        second=self.answer(q2,bot)
        key=self.poll()['floor']['key']
        req=dict(scope='room',room=self.rid,id=first,floor=key)
        c=self.db.calls.live[self.rid]
        c['queue'][0]['until']=time.monotonic()+10
        self.assertEqual(409,self.http('speech',dict(req,part=1,**self.a),self.me)[0])
        parts=voice.sentences(body)
        self.assertGreater(len(parts),4)
        for i in range(len(parts)):
            self.assertEqual(200,self.http('speech',dict(req,part=i,**self.a),self.me)[0])
            self.assertLessEqual(len(c['floor']['clips']),4)
        self.assertGreater(c['queue'][0]['until'],time.monotonic()+50)
        expiry=c['floor']['until'],c['queue'][0]['until']
        self.assertEqual(200,self.http('speech',dict(req,part=0,**self.b),self.peer)[0])
        self.assertEqual(expiry,(c['floor']['until'],c['queue'][0]['until']))
        self.ask(self.me,'call_played',**self.a,key=key)
        self.assertEqual(first,self.poll()['floor']['id'])
        self.assertEqual(409,self.http('speech',dict(req,part=1,**self.a),self.me)[0])
        self.ask(self.peer,'call_played',**self.b,key=key)
        c['hold']=0
        self.assertEqual(second,self.poll()['floor']['id'])
        self.ask(self.me,'call_played',**self.a,key=key)
        self.assertEqual(second,self.poll()['floor']['id'])

    def test_matching_quoted_answer_only_shared_cache_and_acks(self):
        self.start()
        self.open()
        other=self.another()
        q=self.question()['seq']
        self.answer(q,other)
        self.ask(self.ai,'send',body='未引用',key=token())
        self.ask(self.peer,'send',body='真人引用',ref=q,key=token())
        self.assertIsNone(self.poll()['floor'])
        answer=self.answer(q)
        self.answer(q)
        first=self.poll()
        floor=first['floor']
        self.assertTrue(floor['auto'])
        self.assertEqual(answer,floor['id'])
        self.assertFalse(first['pending'] or first['queue'])
        self.assertEqual(floor,self.ask(self.peer,'call_poll',**self.b)['floor'])
        made=[]
        self.service.speech.synthesize=lambda text: made.append(text) or test_voice.recording()
        p=dict(scope='room',room=self.rid,id=answer,floor=floor['key'])
        for who,call in [(self.me,self.a),(self.peer,self.b)]:
            self.assertEqual(200,self.http('speech',dict(p,**call),who)[0])
        self.assertEqual(['第一批已验证。'],made)
        self.ask(self.me,'call_played',**self.a,key=floor['key'])
        self.assertEqual(self.poll()['floor']['id'],answer)
        self.ask(self.peer,'call_played',**self.b,key=floor['key'])
        self.assertIsNone(self.poll()['floor'])
        self.assertEqual(409,self.http('speech',dict(p,**self.a),self.me)[0])

    def test_human_speaking_holds_two_answers_and_interrupt_keeps_next(self):
        self.open()
        bot=self.another()
        q1=self.question()['seq']
        q2=self.question('资料助手，有问题吗？')['seq']
        self.ask(self.me,'call_talking',**self.a,policy=self.policy,serial=1,talking=True)
        one=self.answer(q1)
        two=self.answer(q2,bot)
        x=self.poll()
        self.assertIsNone(x['floor'])
        self.assertEqual([q1,q2],[q['ref'] for q in x['queue']])
        self.ask(self.me,'call_talking',**self.a,policy=self.policy,serial=3,talking=False)
        self.ask(self.me,'call_talking',**self.a,policy=self.policy,serial=2,talking=True)
        # Listeners see the speaker stop before the end of the hand-off gap.
        x=self.ask(self.peer,'call_poll',rev=x['rev'],**self.b)
        self.assertFalse(x['members'][0]['speaking'])
        with ThreadPoolExecutor(1) as pool:
            new=pool.submit(self.ask,self.peer,'call_poll',rev=x['rev'],**self.b).result(timeout=2)
        self.assertEqual(one,new['floor']['id'])
        old=new['floor']['key']
        self.ask(self.peer,'call_floor',**self.b,key=old,answer=0)
        self.assertIsNone(self.poll()['floor'])
        self.db.calls.live[self.rid]['hold']=0
        self.assertEqual(two,self.poll()['floor']['id'])
        self.ask(self.peer,'call_floor',**self.b,key=old,answer=0)
        self.assertEqual(two,self.poll()['floor']['id'])

    def test_old_answers_and_in_flight_requests_never_cross_boundaries(self):
        self.open()
        q=self.question()['seq']
        self.ask(self.me,'call_auto',**self.a,enabled=False,policy=self.policy)
        self.answer(q)
        x=self.poll()
        self.assertFalse(x['floor'] or x['permit'] or x['auto'])
        with self.assertRaises(Problem):self.question()
        y=self.ask(self.me,'call_auto',**self.a,enabled=True,confirm=True,policy='')
        self.assertNotEqual(y['auto'],self.policy)
        self.policy=y['auto']
        self.permit=self.ask(self.me,'call_listen',**self.a,enabled=True,confirm=True,policy=self.policy)['permit']
        self.question()
        self.ask(self.me,'start',host=self.agent,topic='第二阶段')
        z=self.poll()
        self.assertFalse(z['auto'] or z['permit'] or z['pending'])
        with self.assertRaises(Problem):self.question()

    def test_ttl_and_host_handoff_cancel_auto(self):
        self.open()
        q=self.question()['seq']
        self.db.calls.live[self.rid]['pending'][q]['until']=time.monotonic()-1
        self.answer(q)
        self.assertIsNone(self.poll()['floor'])
        self.question()
        self.ask(self.me,'call_leave',**self.a)
        next_host=self.ask(self.peer,'call_poll',**self.b)
        self.assertFalse(next_host['pending'] or next_host['auto'])
        x=self.ask(self.peer,'call_auto',**self.b,enabled=True,policy='',confirm=True)
        self.assertTrue(x['auto'])
        self.join_call(self.me)
        self.assertFalse(self.ask(self.peer,'call_poll',**self.b)['auto'])

    def test_legacy_browser_reverts_to_manual_and_drops_consent(self):
        self.open()
        self.question()
        self.assertTrue(self.poll()['handsFree'])
        self.ask(self.other,'join',invite=self.ask(self.me,'invite')['invite'])
        test_voice.Voice.join_call(self,self.other)
        x=self.poll()
        self.assertFalse(x['handsFree'] or x['pending'] or x['permit'] or x['auto'])
        with self.assertRaises(Problem):
            self.ask(self.me,'call_auto',**self.a,enabled=True,confirm=True,policy='')

    def test_late_joiner_neither_hears_nor_holds_the_current_reply(self):
        self.start()
        self.open()
        answer=self.answer(self.question()['seq'])
        f=self.poll()['floor']
        self.ask(self.other,'join',invite=self.ask(self.me,'invite')['invite'])
        late=self.join_call(self.other)
        x=self.ask(self.other,'call_poll',**late)
        self.assertIsNone(x['floor'])
        self.assertFalse(x['permit'])
        p=dict(scope='room',room=self.rid,id=answer,floor=f['key'],**late)
        self.assertEqual(409,self.http('speech',p,self.other)[0])
        self.ask(self.peer,'call_leave',**self.b)
        self.ask(self.me,'call_played',**self.a,key=f['key'])
        self.assertIsNone(self.poll()['floor'])

    def test_disable_while_synthesizing_discards_stale_audio(self):
        self.start()
        self.open()
        answer=self.answer(self.question()['seq'])
        f=self.poll()['floor']
        entered=threading.Event()
        release=threading.Event()
        def synthesize(words):
            entered.set()
            release.wait(2)
            return test_voice.recording()
        self.service.speech.synthesize=synthesize
        p=dict(scope='room',room=self.rid,id=answer,floor=f['key'],**self.b)
        with ThreadPoolExecutor(1) as pool:
            response=pool.submit(self.http,'speech',p,self.peer)
            self.assertTrue(entered.wait(1))
            self.ask(self.me,'call_auto',**self.a,enabled=False,policy=self.policy)
            release.set()
            self.assertEqual(409,response.result(timeout=2)[0])
        self.assertIsNone(self.poll()['floor'])

    def test_long_poll_wakes_on_answer(self):
        self.open()
        q=self.question()['seq']
        rev=self.poll()['rev']
        entered=threading.Event()
        original=self.db.call_changed.wait
        def watch(*a,**kw):
            entered.set()
            return original(*a,**kw)
        self.db.call_changed.wait=watch
        with ThreadPoolExecutor(1) as pool:
            waiting=pool.submit(self.ask,self.peer,'call_poll',rev=rev,**self.b)
            self.assertTrue(entered.wait(1))
            expected=self.answer(q)
            self.assertEqual(expected,waiting.result(timeout=1)['floor']['id'])
