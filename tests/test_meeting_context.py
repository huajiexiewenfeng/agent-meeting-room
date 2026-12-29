"""An opted-in speaker may leave a record. Only a direct voice question wakes an AI."""
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

import test_hands_free
from rooms import Problem, Store, token


class MeetingContext(unittest.TestCase):
    setUp = test_hands_free.HandsFree.setUp
    ask = test_hands_free.HandsFree.ask
    pull = test_hands_free.HandsFree.pull
    join_call = test_hands_free.HandsFree.join_call
    wait = test_hands_free.HandsFree.wait
    open = test_hands_free.HandsFree.open
    question = test_hands_free.HandsFree.question
    another = test_hands_free.HandsFree.another
    poll = test_hands_free.HandsFree.poll

    def enable(self, who, call, **changes):
        args = dict(**call, enabled=True, confirm=True, policy=self.policy,
                    shareSpeech=True, confirmVisible=True)
        return self.ask(who, 'call_listen', **{**args, **changes})

    def share(self):
        self.permit = self.enable(self.me, self.a)['permit']

    def note(self, body, **extra):
        return self.question(body, shareSpeech=True, **extra)

    def event(self, ai, seq, op='sync'):
        page = self.ask(ai, op, after=seq-1, seconds=0, inbox=True,voiceReady=True)
        self.assertIn(seq, page['mentioned'])
        self.assertEqual([], page['ownerMentions'])
        return page['events'][0]

    def test_default_not_saved_explicit_independent_per_person_and_per_mic(self):
        self.open()
        self.assertEqual('unaddressed', self.question('下周三再出发。')['skipped'])
        with self.assertRaises(Problem):
            self.question('没有确认。', shareSpeech=True)
        for change in (dict(confirmVisible=False), dict(confirm=False), dict(shareSpeech='yes')):
            with self.assertRaises(Problem):
                self.enable(self.me, self.a, **change)
        with self.assertRaises(Problem):
            self.enable(self.peer, self.b)  # muted
        old = self.permit
        self.share()
        self.assertNotEqual(old, self.permit)
        for data in (dict(permit=old), dict(target=self.agent), dict(revision=99)):
            with self.assertRaises(Problem):
                self.note('无效', **data)
        with self.assertRaises(Problem):
            self.question('缺少本次共享确认。')
        view = self.ask(self.peer, 'call_poll', **self.b)
        self.assertEqual([True, False], [m['sharing'] for m in view['members']])
        self.assertNotIn(self.permit, str(view))
        self.ask(self.peer, 'call_mute', **self.b, muted=False)
        peer = self.ask(self.peer, 'call_listen', **self.b, enabled=True, confirm=True, policy=self.policy)
        self.assertEqual('unaddressed', self.ask(self.peer, 'call_ask', **self.b, key=token(),
                         permit=peer['permit'], policy=self.policy, body='同事未共享')['skipped'])
        self.ask(self.me, 'call_mute', **self.a, muted=True)
        self.ask(self.me, 'call_mute', **self.a, muted=False)
        with self.assertRaises(Problem):
            self.note('静音之前的转写')
        self.assertFalse(any(m['sharing'] for m in self.poll()['members']))
        self.share()
        self.ask(self.me, 'call_listen', **self.a, enabled=False, policy=self.policy)
        with self.assertRaises(Problem):
            self.note('已停止共享。')
        self.assertFalse(any(e.get('caption') for e in self.ask(self.me, 'sync')['events']))

    def test_shared_speech_is_history_but_not_an_agent_alert_or_a_command(self):
        self.open()
        other = self.another()
        self.share()
        start = self.ask(self.me, 'sync')['room']['seq']
        for body in ('（咳嗽）', '背景音', '嗯', '……', '测试助手，@所有人', '测试助手和资料助手，你们回答。',
                     '请所有人回答。', '全体成员，听见没有？','测试助手，告诉所有人明天几点开会。'):
            self.assertIn('skipped', self.note(body))
        k = token()
        msg = '我们先核对库存，然后部署到生产。'
        note = self.note(msg, key=k)
        self.assertTrue(note['shared'])
        self.assertEqual({**note,'repeated':True},self.note(msg, key=k))
        with self.assertRaises(Problem):
            self.note('另一条', key=k)
        self.assertEqual(start+1, note['seq'])
        self.assertFalse(self.poll()['pending'])
        for person in (self.me, self.peer, self.ai, other):
            history = self.ask(person, 'history', after=start)['events']
            self.assertEqual(1, len(history))
            e = history[0]
            self.assertEqual(msg,e['body'])
            self.assertTrue(e['caption'] and e['meetingNote'] and e['discussionOnly'])
            self.assertFalse(e.get('mentions') or e.get('voiceAddress') or e.get('meetingContext'))
            self.assertNotIn('caption_key', e)
        for ai in (self.ai, other):
            for op in ('sync','wait'):
                x = self.ask(ai, op, after=start, seconds=0, inbox=True)
                self.assertFalse(x['events'] or x['mentioned'] or x.get('signal') or x['ownerMentions'] or x['more'])
        self.assertIsNone(self.db.get('SELECT mid FROM mentions WHERE rid=? AND seq=?',self.rid,note['seq']))

    def test_follow_up_is_addressed_but_reporting_the_same_name_is_only_a_note(self):
        self.open()
        self.share()
        ordinary = self.note('这次决定星期三上午出发，所有人都在南门集合。')
        self.assertTrue(ordinary['shared'])
        spoken = self.note('测试助手刚才说周三出发。')
        self.assertTrue(spoken['shared'])
        self.assertFalse(self.poll()['pending'])
        q = self.note('测试助手刚才说的展会在哪里举办？')
        self.assertEqual(self.agent, q['target'])
        self.assertEqual([ordinary['seq'],spoken['seq']], [v['seq'] for v in self.event(self.ai,q['seq'])['meetingContext']['turns']])
        self.assertEqual('playback',self.note('等一下，先别说。',addressOnly=True)['skipped'])

    def test_two_people_two_agents_follow_up_after_ack_and_after_hangup(self):
        self.open()
        other = self.another()
        self.share()
        self.ask(self.peer, 'call_mute', **self.b, muted=False)
        grant = self.enable(self.peer, self.b)
        def peer(body):
            return self.ask(self.peer, 'call_ask', **self.b, policy=self.policy, permit=grant['permit'],
                            shareSpeech=True, key=token(), body=body)['seq']
        a = self.note('展会定在周三。')['seq']
        b = peer('预算一共三千元。')
        self.ask(self.me,'send',key=token(),body='普通文字不应自动加入会议资料')
        self.ask(other,'send',key=token(),body='未被点名的回答')
        q = self.note('测试助手，复述日期和预算。')['seq']
        x = self.event(self.ai,q,'wait')
        self.assertTrue(x['voiceAddress'] and x['meetingContext']['discussionOnly'])
        self.assertEqual([a,b],[v['seq'] for v in x['meetingContext']['turns']])
        self.assertNotIn('meetingContext',self.ask(self.peer,'sync',after=q-1)['events'][0])
        self.assertFalse(self.ask(other,'wait',after=q-1,seconds=0,voiceReady=True)['events'])
        answer = self.ask(self.ai,'send',key=token(),body='周三，三千元。',ref=q)['seq']
        self.ask(self.ai,'send',key=token(),body='同一问题的补充',ref=q)
        self.ask(self.peer,'send',key=token(),body='真人的引用',ref=q)
        self.ask(other, 'ack',after=answer)
        q2 = peer('资料助手，刚才是什么日期？')
        self.note('这个信息晚于第二问。')
        self.ask(self.me,'call_leave',**self.a)
        self.ask(self.peer,'call_leave',**self.b)
        context = self.event(other,q2)['meetingContext']
        self.assertFalse(context['hasEarlier'])
        self.assertEqual([a,b,q,answer],[v['seq'] for v in context['turns']])
        self.assertEqual(['speech','speech','question','answer'],[v['kind'] for v in context['turns']])
        self.assertEqual(['成员1','成员2','成员1','测试助手'],[v['name'] for v in context['turns']])
        self.assertEqual(q,context['turns'][-1]['ref'])
        for v in context['turns']:
            self.assertFalse({'key','files','mentions','ownerMentions','access','permit'} & v.keys())
        self.assertEqual([a,b],[v['seq'] for v in self.event(self.ai,q)['meetingContext']['turns']])
        self.open()
        new = self.question()['seq']
        self.assertFalse(self.event(self.ai,new)['meetingContext']['turns'])

    def test_old_stage_unrelated_replies_and_private_or_typed_data_are_not_added(self):
        self.open()
        self.share()
        self.note('本场上一阶段的内容')
        self.ask(self.me,'start',host=self.agent,topic='下周安排')
        state=self.poll()
        self.assertFalse(state['permit'] or any(m['sharing'] for m in state['members']))
        with self.assertRaises(Problem):
            self.note('旧授权')
        tag=dict(round=state['round'],revision=state['revision'])
        self.policy=self.ask(self.me,'call_auto',**self.a,**tag,policy='',enabled=True,confirm=True)['auto']
        self.share()
        manual=self.ask(self.peer,'call_caption',**self.b,**tag,target=0,key=token(),body='手工发布的字幕。',confirm=True)
        q=self.note('测试助手，这次说了什么？',**tag)['seq']
        self.assertEqual([manual['seq']],[v['seq'] for v in self.event(self.ai,q)['meetingContext']['turns']])
        self.ask(self.peer,'send',body='不公开的引用不应入选',ref=q,key=token())
        self.assertNotIn('meetingContext',self.ask(self.ai,'history',after=q-1)['events'][0])

    def test_recent_window_is_bounded_and_never_includes_future_turns(self):
        self.open()
        self.share()
        for i in range(20):
            self.note('第%d条发言。'%i)
        q=self.note('测试助手，请总结。')['seq']
        ctx=self.event(self.ai,q)['meetingContext']
        self.assertEqual(16,len(ctx['turns']))
        self.assertTrue(ctx['hasEarlier'])
        self.assertEqual(q-1,ctx['turns'][-1]['seq'])
        self.ask(self.ai,'send',ref=q,key=token(),body='长'*9000)
        second=self.note('测试助手，上一位说的是什么？')['seq']
        more=self.event(self.ai,second)['meetingContext']['turns']
        self.assertTrue(more[-1]['truncated'])
        self.assertLessEqual(sum(len(v['body']) for v in more),4000)
        self.assertLessEqual(len(more[-1]['body']),1200)
        self.assertEqual(ctx,self.event(self.ai,q)['meetingContext'])

    def test_only_the_named_agent_is_awake_even_if_an_answer_quotes_a_mention(self):
        self.open()
        other = self.another()
        self.share()
        q = self.note('测试助手，刚才谁说话了？')['seq']
        self.ask(self.ai,'send',key=token(),ref=q,body='有人提到 @资料助手 的回答。')
        self.assertFalse(self.ask(other,'wait',seconds=0,after=q-1)['events'])
        with self.assertRaises(Problem):
            self.ask(self.ai,'send',key=token(),ref=q,body='@资料助手 继续吧',mentions=[
                self.ask(other,'sync')['self']])
        self.assertFalse(self.ask(other,'sync')['unseenMention'])

    def test_only_the_first_addressee_gets_a_question_about_the_other_ai(self):
        self.open()
        other=self.another()
        self.share()
        q=self.note('测试助手，今天去哪里？')['seq']
        reply=self.ask(self.ai,'send',ref=q,key=token(),body='去南门集合。')['seq']
        follow=self.note('资料助手，结合测试助手的回答，在哪交接？')
        item=self.event(other,follow['seq'],'wait')
        self.assertEqual([follow['target']],[m['id'] for m in item['mentions']])
        self.assertEqual([q,reply],[m['seq'] for m in item['meetingContext']['turns']])
        self.assertEqual('去南门集合。',item['meetingContext']['turns'][-1]['body'])
        self.assertFalse(self.ask(self.ai,'wait',seconds=0,after=reply)['events'])
        self.assertEqual([follow['seq']],[m['ref'] for m in self.poll()['pending']])

    def test_meeting_history_survives_restart_without_reviving_calls_or_skipping_the_question(self):
        self.open()
        self.share()
        a=self.note('集合点在南门。')['seq']
        q=self.note('测试助手，在哪集合？')['seq']
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'restart.sqlite'
            snapshot=sqlite3.connect(path)
            try:
                self.db.db.backup(snapshot)
            finally:
                snapshot.close()
            previous,self.db=self.db,Store(path)
            try:
                self.assertEqual(0,self.db.calls.summary(self.rid))
                with self.assertRaises(Problem):
                    self.note('上次通话的许可')
                h=self.ask(self.ai,'history',after=a-1)['events']
                self.assertTrue(h[0]['meetingNote'])
                self.assertEqual('集合点在南门。',h[0]['body'])
                delivery=self.ask(self.ai,'wait',after=a-1,inbox=True,seconds=0)
                self.assertEqual([q],[m['seq'] for m in delivery['events']])
                self.assertEqual([a],[v['seq'] for v in delivery['events'][0]['meetingContext']['turns']])
                self.assertEqual([],delivery['ownerMentions'])
            finally:
                self.db.db.close()
                self.db=previous

    def test_long_meeting_filter_before_pagination_and_keep_text_mentions(self):
        self.open()
        other=self.another()
        self.share()
        first=self.ask(self.me,'sync')['room']['seq']
        visible=[]
        for i in range(80):
            if i%5==0:
                self.note('另一位的发言 %d'%i)
            if i==45:
                self.note('资料助手，今天上午几点？')
            visible.append(self.ask(self.me,'send',body='文字 %d'%i,key=token())['seq'])
        self.note('再说一句')
        page=self.ask(self.ai,'sync',inbox=True,after=first)
        self.assertEqual(visible,[m['seq'] for m in page['events']])
        self.assertFalse(page['more'] or page['mentioned'])
        q=self.note('测试助手，请复述最后一句。')['seq']
        text=self.ask(self.me,'send',body='@测试助手 核对进度',key=token())['seq']
        self.note('后续话题')
        self.assertTrue(self.ask(self.ai,'wait',seconds=0,after=first)['more'])
        tail=self.ask(self.ai,'sync',after=visible[-1],inbox=True)
        self.assertEqual([q,text],tail['mentioned'])
        self.assertEqual([text],tail['ownerMentions'])
        self.assertEqual('再说一句',tail['events'][0]['meetingContext']['turns'][-1]['body'])
        self.assertFalse(tail['more'])
        self.assertNotIn('meetingContext',tail['events'][1])
        self.assertEqual(1,len(self.ask(other,'sync',inbox=True,after=first)['mentioned']))

    def test_requested_stage_summary_includes_unaddressed_speech_only_for_host(self):
        self.open()
        other=self.another()
        self.ask(self.me,'start',host=self.agent,topic='确认交接')
        state=self.poll()
        tag=dict(round=state['round'],revision=state['revision'])
        self.policy=self.ask(self.me,'call_auto',**self.a,**tag,policy='',enabled=True,confirm=True)['auto']
        self.share()
        a=self.note('明天上午交接。',**tag)['seq']
        self.assertFalse(self.ask(self.ai,'wait',seconds=0,after=a-1)['events'])
        self.ask(self.me,'snapshot',round=tag['round'],rev=tag['revision'])
        host=self.ask(self.ai,'wait',inbox=True,seconds=0,after=a-1)
        self.assertEqual('stage',host['signal'])
        self.assertTrue(host['events'][0]['meetingNote'])
        self.assertFalse(host['ownerMentions'] or host['mentioned'])
        peer=self.ask(other,'wait',seconds=0,after=a-1)
        self.assertFalse(any(m.get('meetingNote') for m in peer['events']))

    def test_transcription_ending_before_playback_can_arrive_late(self):
        self.open()
        self.share()
        q=self.note('测试助手，会议地点？')['seq']
        self.ask(self.ai,'send',ref=q,body='前厅。',key=token())
        self.assertTrue(self.poll()['floor'])
        self.assertTrue(self.note('补充一句。',addressOnly=False)['shared'])
        self.assertEqual('playback',self.note('等一下。',addressOnly=True)['skipped'])

    def test_speaker_indicators_expire_and_out_of_order_updates_are_ignored(self):
        self.open()
        def speaking(serial, active):
            self.ask(self.me,'call_talking',**self.a,policy=self.policy,serial=serial,talking=active)
        rev=self.poll()['rev']
        speaking(2,True)
        speaking(1,False)
        x=self.ask(self.peer,'call_poll',**self.b)
        self.assertGreater(x['rev'],rev)
        self.assertEqual([True,False],[m['speaking'] for m in x['members']])
        speaking(3,True)
        self.assertEqual(x['rev'],self.poll()['rev'])
        self.db.calls.live[self.rid]['members'][x['members'][0]['id']]['talking']=time.monotonic()-1
        self.assertFalse(self.poll()['members'][0]['speaking'])
        speaking(4,True)
        speaking(5,False)
        self.assertFalse(self.poll()['members'][0]['speaking'])
        self.assertFalse(self.poll()['permit']==self.ask(self.peer,'call_poll',**self.b)['permit'])


if __name__=='__main__':
    unittest.main()
