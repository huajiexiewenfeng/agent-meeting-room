"""Synthetic audio only. No microphone, network accounts or model required."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import pathlib
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import attachments
from rooms import Problem, token
from server import make_server, VERSION
import voice


def recording(seconds=1):
    size=int(16000*seconds)*2
    return struct.pack('<4sI8sIHHIIHH4sI',b'RIFF',size+36,b'WAVEfmt ',16,1,1,16000,32000,2,16,b'data',size)+bytes(size)


class Voice(unittest.TestCase):
    def setUp(self):
        self.service=make_server(':memory:',None,speech=voice.Speech(lambda pcm:'你好',lambda text:recording()))
        self.db=self.service.store
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.db.db.close)
        accounts=[]
        for i in (1,2,3):
            self.db.sql('INSERT INTO users(login,nick) VALUES(?,?)',('local'+str(i),'成员'+str(i)))
            accounts.append(self.db.issue(i)['_credential'])
        self.me,self.peer,self.other=accounts
        self.ai=(self.db.issue(1,'voice')['_credential'],'a')
        self.db.db.commit()
        r=self.ask(self.me,'create',title='测试房间')
        self.rid=r['room']
        self.ask(self.peer,'join',invite=r['invite'])
        profile=dict(name='测试助手',role='测试',tool='Local')
        self.agent=self.ask(self.ai,'join',invite=r['invite'],**profile)['self']
        self.bot=self.ask(self.ai,'bot_register',catalog=[],online=True,**profile)['bot']
        b=self.ask(self.me,'directory')['bots'][0]
        b.update(visible=True,enabled=True,bot=self.bot,allow_dm=True,scope=[],code=False)
        self.ask(self.me,'bot_edit',**b)
        self.pull(heart=True)

    def ask(self,account,op,**args):
        agent=isinstance(account,tuple)
        if agent:
            account,args['slot']=account
        return self.db.request(dict(op=op,room=getattr(self,'rid',''),**args),account,agent)

    def pull(self,**args):
        return self.ask(self.ai,'dm_pull',**dict({'skillVersion':VERSION,'wake':True,'voiceReady':True},**args))

    def file(self,uid=1):
        with self.db.cv,self.db.db:
            return attachments.upload(self.db,uid,'record.wav',recording(),recording=True)['id']

    def http(self,route,body=None,uid=None,kind='audio/wav',origin=True):
        connection=HTTPConnection('127.0.0.1',self.service.server_port,timeout=5)
        headers={'X-Agent-Chat':'1','Content-Type':kind}
        if uid:headers['Cookie']='achat='+uid
        if origin:headers['Origin']=self.service.origin
        if isinstance(body,dict):
            headers['Content-Type']='application/json'
            body=json.dumps(body).encode()
        connection.request('GET' if body is None else 'POST','/chat/'+route,body,headers)
        response=connection.getresponse()
        result=(response.status,response.getheader('Content-Type'),response.read())
        connection.close()
        return result

    def start(self):
        t=threading.Thread(target=self.service.serve_forever,kwargs={'poll_interval':0.02},daemon=True)
        t.start()
        self.addCleanup(self.service.shutdown)

    def test_wav_validation_and_no_implicit_external_service(self):
        for bad in [recording(.2),recording(61),b'RIFF'+b'a'*12000,recording()+b'extra',recording()[1:],
                    recording().replace(b'fmt ',b'XMP '),recording().replace(b'data',b'junk')]:
            with self.assertRaises(Problem):voice.pcm(bad)
        self.assertEqual(16000*2*60,len(voice.pcm(recording(60))))
        s=voice.local()
        self.assertFalse(s.capabilities()['asr'])
        with self.assertRaises(Problem):s.transcribe(recording())
        with self.assertRaises(Problem):s.speak('hello')
        with self.assertRaises(Problem):voice.Speech(lambda _: '...').transcribe(recording())
        self.assertEqual('application/octet-stream',attachments.mime_type(recording()))

    def test_first_speech_chunk_is_short_and_complete(self):
        self.assertEqual(['两个结果差九条。','请检查时间范围。'],voice.sentences('两个结果差九条。请检查时间范围。'))
        intro='两份报告的统计时间不同，'
        explanation='列表统计了六月底之前的所有数据，而报表只统计到前一天。'
        self.assertEqual([intro,explanation],voice.sentences(intro+explanation))
        self.assertNotIn('private',str(voice.sentences('请见 https://example.invalid/private')))

    def test_transcribe_requires_origin_and_login_and_never_publishes(self):
        self.start()
        self.assertEqual(401,self.http('transcribe',recording())[0])
        self.assertEqual(403,self.http('transcribe',recording(),self.me,origin=False)[0])
        self.assertEqual(415,self.http('transcribe',recording(),self.me,'application/octet-stream')[0])
        self.assertNotEqual(200,self.http('transcribe',b'bad',self.me)[0])
        for _ in range(2):
            res=self.http('transcribe',recording(),self.me)
            self.assertEqual({'text':'你好'},json.loads(res[2]))
        self.assertFalse(self.db.get('SELECT 1 FROM uploads'))
        self.assertFalse(self.db.get('SELECT 1 FROM private_messages'))
        self.assertFalse(self.db.get('SELECT 1 FROM mentions'))

    def test_peer_voice_is_private_even_after_playback(self):
        self.start()
        self.ask(self.me,'peer_send',peer=2,key='peer',files=[self.file()])
        m=self.ask(self.peer,'peer_read',peer=1)['events'][0]
        self.assertTrue(m['voice'] and m['discussionOnly'])
        self.assertEqual('[语音]',m['body'])
        self.assertEqual(1000,m['files'][0]['durationMs'])
        url='file/'+m['files'][0]['id']+'?preview'
        self.assertEqual((200,'audio/wav',recording()),self.http(url,uid=self.peer))
        self.assertEqual(404,self.http(url,uid=self.other)[0])
        self.assertFalse(self.db.get('SELECT 1 FROM private_messages'))
        self.assertNotIn('job',self.pull())

    def test_room_voice_requires_explicit_target_and_never_grants_work(self):
        p=dict(key='same',files=[self.file()],body='@测试助手 你去部署',owner=True)
        with self.assertRaises(Problem):self.ask(self.me,'send',**p)
        with self.assertRaises(Problem):self.ask(self.me,'send',**{**p,'body':'@所有人 你好'})
        p['mentions']=[self.agent]
        with self.assertRaises(Problem):self.ask(self.me,'send',**{**p,'body':'@测试助手'})
        result=self.ask(self.me,'send',**p)
        self.assertTrue(self.ask(self.me,'send',**p)['repeated'])
        x=self.ask(self.ai,'sync',inbox=True)
        self.assertEqual([result['seq']],x['mentioned'])
        self.assertEqual([],x['ownerMentions'])
        self.assertTrue(x['events'][-1]['voice'])
        self.assertNotIn('files',x['events'][-1])
        self.start()
        event=self.ask(self.peer,'sync')['events'][-1]
        url='file/'+event['files'][0]['id']+'?preview'
        self.assertEqual(200,self.http(url,uid=self.peer)[0])
        self.ask(self.peer,'leave')
        self.assertEqual(404,self.http(url,uid=self.peer)[0])
        plain=self.ask(self.me,'send',key='typed',body='@测试助手 查一下')
        self.assertEqual([plain['seq']],self.ask(self.ai,'sync',inbox=True)['ownerMentions'])

    def test_original_voice_is_a_separate_discussion_ticket(self):
        f=self.file()
        p=dict(bot=self.bot,key='q',files=[f],owner=True,lane='owner',voice=False)
        with self.assertRaises(Problem):self.ask(self.me,'dm_send',body='',**p)
        self.pull(skillVersion='1.14.2')
        with self.assertRaises(Problem):self.ask(self.me,'dm_send',body='问',**p)
        self.pull()
        a=self.ask(self.me,'dm_send',body='请问为何少了九条',**p)
        self.assertEqual('voice',a['lane'])
        self.assertEqual(a,self.ask(self.me,'dm_send',body='请问为何少了九条',**p))
        job=self.pull()['job']
        self.assertTrue(job['discussionOnly'] and job['voice'])
        ticket=job['ticket']
        for op in ['dm_owner','dm_discussion']:
            with self.assertRaises(Problem):self.ask(self.ai,op,ticket=ticket)
        claim=self.ask(self.ai,'dm_voice',ticket=ticket)
        self.assertFalse(claim['owner'])
        self.assertTrue(claim['discussionOnly'])
        with self.assertRaises(Problem):self.ask(self.ai,'dm_result',ticket=ticket,lane='owner',body='执行')
        self.ask(self.ai,'dm_result',ticket=ticket,lane='voice',body='讨论')
        self.assertFalse(self.db.get('SELECT 1 FROM consult_entries'))
        self.assertNotIn('job',self.pull())
        with self.assertRaises(Problem):self.ask(self.ai,'dm_voice',ticket=ticket)

    def turn(self,account,**extra):
        rev=self.ask(account,'dm_read',bot=self.bot)['voiceRev']
        return self.ask(account,'dm_turn',**dict(dict(bot=self.bot,viewer=1 if account==self.me else 2,
            body='能帮我部署吗',key='v1',confirmed=True,voiceRev=rev),**extra))

    def test_continuous_voice_is_discussion_only_even_for_the_owner(self):
        for fields in [dict(confirmed=False),dict(viewer=2),dict(voiceRev=9999),dict(ref=1),
                       dict(files=[self.file()]),dict(body='  ')]:
            with self.assertRaises(Problem):self.turn(self.me,**fields)
        self.pull(skillVersion='1.14.1')
        with self.assertRaises(Problem):self.turn(self.me)
        self.pull()
        sent=self.turn(self.me,lane='owner',voice=False)
        self.assertEqual('voice',sent['lane'])
        self.assertEqual(sent,self.turn(self.me))
        with self.assertRaises(Problem):
            self.ask(self.me,'dm_send',bot=self.bot,key='v1',body='能帮我部署吗')
        job=self.pull()['job']
        self.assertTrue(job['voice'] and job['discussionOnly'])
        with self.assertRaises(Problem):self.ask(self.ai,'dm_owner',ticket=job['ticket'])
        claim=self.ask(self.ai,'dm_voice',ticket=job['ticket'])
        self.assertTrue(claim['discussionOnly'])
        self.assertFalse(claim['owner'])
        result=self.ask(self.ai,'dm_result',lane='voice',ticket=job['ticket'],body='只能讨论。')
        events=self.ask(self.me,'dm_read',bot=self.bot)['events']
        self.assertTrue(events[0]['continuous'])
        self.assertFalse(events[0].get('files'))
        self.assertEqual(sent['id'],events[1]['ref'])
        self.start()
        req=dict(scope='dm',bot=self.bot,id=result['id'],question=sent['id'])
        self.assertEqual(200,self.http('speech',req,self.me)[0])
        self.assertEqual(404,self.http('speech',{**req,'question':result['id']},self.me)[0])
        self.assertEqual(404,self.http('speech',req,self.peer)[0])
        # A text message sent after hanging up still follows the normal owner route.
        self.ask(self.me,'dm_send',bot=self.bot,key='later',body='文字')
        normal=self.pull()['job']
        self.assertEqual('owner',normal['lane'])
        reply=self.ask(self.ai,'dm_result',ticket=normal['ticket'],lane='owner',body='文字答复')
        req.update(id=reply['id'],question=normal['id'])
        self.assertEqual(404,self.http('speech',req,self.me)[0])
        self.assertEqual(200,self.http('speech',dict(scope='dm',bot=self.bot,id=reply['id']),self.me)[0])

    def test_continuous_consult_requires_visibility_and_voice_capability(self):
        with self.assertRaises(Problem):self.turn(self.peer)
        with self.assertRaises(Problem):self.turn(self.peer,shareConsult=True,originalDiscussion=True)
        sent=self.turn(self.peer,shareConsult=True)
        self.assertEqual('consult',sent['lane'])
        job=self.pull()['job']
        self.assertTrue(job['voice'] and job['discussionOnly'])
        self.assertFalse(job['mine'] or job.get('files') or job['sources'])
        for op in ('dm_owner','dm_voice','dm_discussion'):
            with self.assertRaises(Problem):self.ask(self.ai,op,ticket=job['ticket'])
        self.ask(self.ai,'dm_result',ticket=job['ticket'],lane='consult',body='只能讨论')
        self.assertEqual(sent['id'],self.ask(self.peer,'dm_read',bot=self.bot)['sharedFrom'])
        self.turn(self.peer,shareConsult=True,key='another')
        self.assertNotIn('job',self.pull(voiceReady=False))
        self.assertEqual('failed',self.ask(self.peer,'dm_read',bot=self.bot)['events'][-1]['state'])

    def test_guest_original_conversation_cannot_survive_permission_change(self):
        def access(to):
            b=self.ask(self.me,'dm_read',bot=self.bot)['bot']
            self.ask(self.me,'source_access',bot=self.bot,project='原会话讨论',rev=b['rev'],to=to)
        before=self.ask(self.peer,'dm_read',bot=self.bot)['voiceRev']
        access(['local2'])
        with self.assertRaises(Problem):self.turn(self.peer,voiceRev=before,shareConsult=True,originalDiscussion=True)
        with self.assertRaises(Problem):self.turn(self.peer,shareConsult=True)
        latest=self.ask(self.peer,'dm_read',bot=self.bot)['voiceRev']
        self.turn(self.peer,shareConsult=True,originalDiscussion=True)
        job=self.pull(discussionReady=True)['job']
        discussion=self.ask(self.ai,'dm_discussion',ticket=job['ticket'])
        self.assertTrue(discussion['voice'] and discussion['discussionOnly'] and not discussion['owner'])
        thread=self.ask(self.me,'consult_list',bot=self.bot)['items'][0]['thread']
        shared=self.ask(self.me,'consult_read',bot=self.bot,thread=thread)['events']
        self.assertTrue(shared[0]['continuous'])
        self.assertFalse(shared[0].get('files'))
        access([])
        with self.assertRaises(Problem):self.ask(self.ai,'dm_discussion',ticket=job['ticket'])
        with self.assertRaises(Problem):
            self.ask(self.ai,'dm_result',ticket=job['ticket'],lane='consult',body='授权撤销后的迟到答复')
        with self.assertRaises(Problem):
            self.turn(self.peer,key='late',voiceRev=latest,shareConsult=True,originalDiscussion=True)

    def test_guest_voice_uses_existing_consent_and_never_forwards_raw_audio(self):
        p=dict(bot=self.bot,key='q',body='什么是音轨',files=[self.file(2)],shareConsult=True)
        with self.assertRaises(Problem):self.ask(self.peer,'dm_send',**p)
        self.ask(self.peer,'dm_send',shareFiles=True,**p)
        job=self.pull()['job']
        self.assertEqual(('consult',False,True), (job['lane'],job['mine'],job['discussionOnly']))
        self.assertNotIn('files',job)
        self.assertEqual([],job['sources'])
        with self.assertRaises(Problem):self.ask(self.ai,'dm_voice',ticket=job['ticket'])
        reply=self.ask(self.ai,'dm_result',lane='consult',ticket=job['ticket'],body='讨论')
        self.start()
        req=dict(scope='dm',bot=self.bot,id=reply['id'])
        self.assertEqual(200,self.http('speech',req,self.peer)[0])
        self.assertEqual(404,self.http('speech',req,self.other)[0])
        self.assertEqual(404,self.http('speech',req,self.me)[0])

    def test_tts_only_reads_accessible_ai_messages_not_request_text(self):
        self.start()
        found=[]
        self.service.speech.synthesize=lambda text:found.append(text) or recording()
        mid=self.ask(self.ai,'send',key=token(),body='你好。')['seq']
        p=dict(scope='room',room=self.rid,id=mid,body='不可信文本')
        self.assertEqual(404,self.http('speech',p,self.other)[0])
        self.assertEqual(200,self.http('speech',p,self.peer)[0])
        self.assertEqual(404,self.http('speech',{**p,'part':200},self.peer)[0])
        self.assertEqual(['你好。'],found)
        mid=self.ask(self.me,'send',key=token(),body='个人资料')['seq']
        self.assertEqual(404,self.http('speech',{**p,'id':mid},self.peer)[0])
        self.assertNotIn('secret',''.join(voice.sentences('结论。\x60\x60\x60\nsecret\n\x60\x60\x60')))

    def wait_registered(self,key):
        stop=time.monotonic()+1
        while time.monotonic()<stop:
            with self.db.cv:
                if self.db.private_waiters.get(key):return
            time.sleep(.002)
        self.fail('wait was never registered')

    def test_watch_wakes_only_for_recipient_and_refreshes_claim_and_reply(self):
        with ThreadPoolExecutor(2) as pool:
            wait=pool.submit(self.pull,watch=True)
            self.wait_registered(('inbox',self.bot))
            msg=self.ask(self.me,'dm_send',bot=self.bot,body='问',key='one')
            self.assertTrue(wait.result(timeout=1)['watched'])
            watch=lambda state:pool.submit(self.ask,self.me,'dm_read',bot=self.bot,
                                           watch=True,after=msg['id'],state=state)
            waiting=watch('queued')
            self.wait_registered(('dm',self.bot,1))
            self.ask(self.peer,'peer_send',peer=3,key=token(),body='无关')
            self.assertFalse(waiting.done())
            job=self.pull()['job']
            self.assertEqual('reading',waiting.result(timeout=1)['events'][-1]['state'])
            waiting=watch('reading')
            self.wait_registered(('dm',self.bot,1))
            self.ask(self.ai,'dm_result',lane='owner',ticket=job['ticket'],body='答')
            self.assertEqual('答',waiting.result(timeout=1)['events'][-1]['body'])
        self.assertFalse(self.db.private_waiters)

    def join_call(self,user):
        state=self.ask(user,'call_join',consent=True)
        return {k:state[k] for k in ('call','access')}

    def caption(self,call):
        return dict(**call,round=0,revision=0,key=token(),body='进度如何',target=self.agent,confirm=True)

    def test_call_consent_membership_session_limit_and_expiry(self):
        for user in [self.other,self.ai]:
            with self.assertRaises(Problem):self.join_call(user)
        with self.assertRaises(Problem):self.ask(self.me,'call_join')
        a=self.join_call(self.me)
        x=self.ask(self.me,'call_poll',**a)
        self.assertTrue(x['members'][0]['muted'])
        self.assertNotIn('access',x['members'][0])
        with self.assertRaises(Problem):self.join_call(self.me)
        second_session=self.db.issue(1)['_credential']
        with self.assertRaises(Problem):self.ask(second_session,'call_poll',**a)
        for user in [self.peer,self.other,second_session]:
            with self.assertRaises(Problem):self.ask(user,'call_mute',muted=False,**a)
        self.join_call(self.peer)
        invite=self.ask(self.me,'invite')['invite']
        for uid in range(3,6):
            self.db.sql('INSERT OR IGNORE INTO users(login,nick) VALUES(?,?)',('local'+str(uid),'成员'+str(uid)))
            account=self.db.issue(uid)['_credential']
            self.ask(account,'join',invite=invite)
            if uid<5:self.join_call(account)
        with self.assertRaises(Problem):self.join_call(account)
        self.assertEqual(4,self.ask(self.me,'sync')['callCount'])
        member=self.db.calls.live[self.rid]['members'][x['host']]
        member['until']=0
        with self.assertRaises(Problem):self.ask(self.me,'call_poll',**a)
        self.join_call(account)
        self.ask(account,'logout')
        self.ask(self.peer,'leave')
        self.assertEqual(2,self.ask(self.me,'sync')['callCount'])
        self.ask(self.me,'archive')
        self.assertFalse(self.db.calls.live)
        with self.assertRaises(Problem):self.join_call(self.me)

    def test_call_signals_are_addressed_audio_only_and_invalidated_on_rejoin(self):
        a,b=self.join_call(self.me),self.join_call(self.peer)
        before=self.ask(self.me,'call_poll',**a)
        host,peer=before['members']
        self.assertEqual(host['id'],before['host'])
        sdp='v=0\r\nm=audio 9 RTP/AVP 0\r\n'
        req=dict(**a,peer=peer['id'],epoch=peer['epoch'],type='offer',sdp=sdp)
        for delta in [dict(type='answer'),dict(sdp=sdp+'m=video 9 UDP/TLS/RTP/SAVPF 1'),
                      dict(sdp=sdp+'m=application 9 DTLS/SCTP 1'),dict(sdp=sdp+'X'*17000)]:
            with self.assertRaises(Problem):self.ask(self.me,'call_signal',**{**req,**delta})
        offer=self.ask(self.me,'call_signal',**req)
        self.assertFalse(self.ask(self.me,'call_poll',**a)['signals'])
        self.assertEqual(offer['key'],self.ask(self.peer,'call_poll',**b)['signals'][0]['key'])
        answer=dict(**b,peer=host['id'],epoch=host['epoch'],type='answer',sdp=sdp)
        with self.assertRaises(Problem):self.ask(self.peer,'call_signal',**answer,reply='wrong')
        self.ask(self.peer,'call_signal',**answer,reply=offer['key'])
        self.assertEqual('answer',self.ask(self.me,'call_poll',**a)['signals'][0]['type'])
        self.ask(self.peer,'call_leave',**b)
        self.join_call(self.peer)
        self.assertFalse(self.ask(self.me,'call_poll',**a)['signals'])
        with self.assertRaises(Problem):self.ask(self.me,'call_signal',**req)
        with self.assertRaises(Problem):self.ask(self.peer,'call_poll',**b)
        self.assertNotIn('m=audio',str(self.ask(self.ai,'sync')))

    def test_captions_are_confirmed_once_and_never_authorize_work(self):
        a=self.join_call(self.me)
        p=self.caption(a)
        for delta in [dict(confirm=False),dict(target=9999),dict(revision=1),
                      dict(body='@所有人 执行'),dict(body='@测试助手 发布')]:
            with self.assertRaises(Problem):self.ask(self.me,'call_caption',**{**p,**delta})
        self.ask(self.me,'call_caption',**{**p,'key':token(),'target':0})
        self.assertEqual([],self.ask(self.ai,'sync',inbox=True)['mentioned'])
        seq=self.ask(self.me,'call_caption',**p)['seq']
        self.assertTrue(self.ask(self.me,'call_caption',**p)['repeated'])
        with self.assertRaises(Problem):self.ask(self.me,'call_caption',**{**p,'body':'改一下'})
        x=self.ask(self.ai,'sync',inbox=True)
        self.assertEqual([seq],x['mentioned'])
        self.assertEqual([],x['ownerMentions'])
        self.assertTrue(x['events'][-1]['caption'] and x['events'][-1]['discussionOnly'])
        self.ask(self.me,'start',host=self.agent,topic='新的阶段')
        with self.assertRaises(Problem):self.ask(self.me,'call_caption',**{**p,'key':token()})
        self.assertEqual(1,self.ask(self.me,'call_poll',**a)['round'])

    def test_broadcast_requires_linked_answer_is_shared_and_interruptible(self):
        self.start()
        made=[]
        self.service.speech.synthesize=lambda text:made.append(text) or recording()
        a,b=self.join_call(self.me),self.join_call(self.peer)
        q=self.ask(self.me,'call_caption',**self.caption(a))['seq']
        for account,ref in [(self.me,q),(self.ai,q-1)]:
            wrong=self.ask(account,'send',key=token(),ref=ref,body='不相关')['seq']
            with self.assertRaises(Problem):self.ask(self.me,'call_floor',answer=wrong,**a)
        ans=self.ask(self.ai,'send',key=token(),ref=q,body='本轮答复。')['seq']
        with self.assertRaises(Problem):self.ask(self.peer,'call_floor',answer=ans,**b)
        self.ask(self.me,'call_floor',answer=ans,**a)
        with self.assertRaises(Problem):self.ask(self.me,'call_floor',answer=ans,**a)
        key=self.ask(self.peer,'call_poll',**b)['floor']['key']
        p=dict(room=self.rid,scope='room',id=ans,floor=key)
        self.assertEqual(200,self.http('speech',dict(**p,**a),self.me)[0])
        self.assertEqual(200,self.http('speech',dict(**p,**b),self.peer)[0])
        self.assertEqual(['本轮答复。'],made)
        self.assertEqual(409,self.http('speech',dict(**p,**a),self.peer)[0])
        self.ask(self.peer,'call_floor',answer=0,key=key,**b)
        self.assertEqual(409,self.http('speech',dict(**p,**a),self.me)[0])
        self.ask(self.me,'call_floor',answer=ans,**a)
        self.ask(self.peer,'call_floor',answer=0,key=key,**b)
        self.assertNotEqual(key,self.ask(self.me,'call_poll',**a)['floor']['key'])
        self.ask(self.me,'start',host=self.agent,topic='切换议题')
        self.assertIsNone(self.ask(self.me,'call_poll',**a)['floor'])
        with self.assertRaises(Problem):self.ask(self.me,'call_floor',answer=ans,**a)

    def test_interrupt_during_synthesis_suppresses_late_audio_and_chat_remains_available(self):
        self.start()
        a,b=self.join_call(self.me),self.join_call(self.peer)
        q=self.ask(self.me,'call_caption',**self.caption(a))['seq']
        ans=self.ask(self.ai,'send',key=token(),ref=q,body='答复。')['seq']
        self.ask(self.me,'call_floor',answer=ans,**a)
        key=self.ask(self.peer,'call_poll',**b)['floor']['key']
        p=dict(**a,room=self.rid,scope='room',id=ans,floor=key)
        entered,release=threading.Event(),threading.Event()
        def synthesize(text):
            entered.set()
            release.wait(3)
            return recording()
        self.service.speech.synthesize=synthesize
        with ThreadPoolExecutor(1) as pool:
            req=pool.submit(self.http,'speech',p,self.me)
            try:
                self.assertTrue(entered.wait(2))
                self.ask(self.peer,'call_floor',key=key,**b)
                self.assertFalse(req.done())
            finally:release.set()
            self.assertEqual(409,req.result(timeout=3)[0])
