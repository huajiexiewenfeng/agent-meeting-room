"""Two-account approval, independent AI access and file scope regression tests."""
import unittest
import test_direct
import attachments
from rooms import Problem,token,now


class Discussion(unittest.TestCase):
    ask=test_direct.Private.ask
    pull=test_direct.Private.pull
    edit=test_direct.Private.edit

    def setUp(self):
        test_direct.Private.setUp(self)
        self.second=(self.s.issue(2,'second')['_credential'],'two')
        self.bot2=self.ask(self.second,'bot_register',name='对接助手',role='接口',tool='Test',
                           online=True,catalog=[])['bot']
        self.ask(self.second,'dm_pull',wake=True,heart=True)
        self.file=self.upload(1)
        self.hidden=self.say('不要共享')
        self.shared=self.say('@接口助手 Bot 部署测试',ref=self.hidden,files=[self.file])
        self.extra=self.ask(self.peer,'peer_send',peer=1,key=token(),body='还有一条')['id']

    def upload(self,u=1,name='测试.txt',content=b'test'):
        with self.s.db:return attachments.upload(self.s,u,name,content)['id']

    def get(self,who,code,ticket=''):
        ai=isinstance(who,tuple)
        with self.s.db:
            a=self.s.auth(who[0] if ai else who,ai)
            return attachments.fetch(self.s,a,code,who[1] if ai else '',ticket)['payload']

    def say(self,body,**opts):
        return self.ask(self.owner,'peer_send',peer=2,key=token(),body=body,**opts)['id']

    def propose(self,**changes):
        return self.ask(self.owner,'discuss_start',**{'peer':2,'title':'讨论室','picks':[self.shared],
                        'bots':[self.bot],'key':'draft',**changes})['id']

    def agree(self,tid,**changes):
        return self.ask(self.peer,'discuss_review',**{'peer':1,'id':tid,'rev':1,
                        'picks':[self.shared],'bots':[self.bot2],**changes})

    def test_approval_two_bots_and_no_implicit_work(self):
        did=self.propose()
        self.assertEqual(did,self.propose())
        self.assertEqual([],self.ask(self.owner,'list')['rooms'])
        self.assertEqual([],self.pull(heart=True)['joins'])
        self.assertEqual(did,self.ask(self.peer,'directory')['reviews'][0]['id'])
        with self.assertRaises(Problem):
            self.ask(self.owner,'discuss_review',peer=2,id=did,rev=1,picks=[self.shared])
        with self.assertRaises(Problem):
            self.ask(self.other,'discuss_info',peer=2,id=did)
        rid=self.agree(did)['room']
        with self.assertRaises(Problem):self.agree(did)
        self.assertEqual(rid,self.pull(heart=True)['joins'][0]['rid'])
        self.assertEqual(rid,self.ask(self.second,'dm_pull',heart=True,wake=True)['joins'][0]['rid'])
        x=self.ask(self.agent,'sync',room=rid,inbox=True)
        self.assertEqual(4,len(x['people']))
        self.assertFalse(x['mentioned'] or x['ownerMentions'])
        self.assertTrue(x['room']['discussion'])
        self.assertNotIn('不要共享',str(x))
        row,=[m for m in x['events'] if m['kind']=='excerpt']
        self.assertFalse(row['author'] or row['ref'])
        code=row['files'][0]['id']
        for actor in [self.owner,self.peer,self.agent,self.second]:
            self.assertEqual(b'test',self.get(actor,code))
        for actor in [self.other,self.sibling]:
            with self.assertRaises(Problem):self.get(actor,code)
        self.ask(self.peer,'leave',room=rid)
        for actor in [self.peer,self.second]:
            with self.assertRaises(Problem):self.get(actor,code)

    def test_review_changes_reconfirmed_and_own_ai_only(self):
        with self.assertRaises(Problem):self.propose(bots=[self.bot2])
        did=self.propose(bots=[])
        with self.assertRaises(Problem):self.agree(did,bots=[self.bot])
        self.assertEqual('pending',self.agree(did,picks=[self.extra],bots=[])['state'])
        with self.assertRaises(Problem):self.agree(did)
        invited=self.ask(self.owner,'discuss_info',id=did,peer=2)
        self.assertEqual(2,invited['rev'])
        rid=self.ask(self.owner,'discuss_review',id=did,peer=2,rev=2,picks=[self.extra])['room']
        self.assertNotIn('部署测试',str(self.ask(self.peer,'sync',room=rid)))
        for actor,bot in [(self.owner,self.bot2),(self.peer,self.bot),(self.other,self.bot),
                          (self.agent,self.bot)]:
            with self.assertRaises(Problem):self.ask(actor,'discuss_add',room=rid,bots=[bot])
        for actor,bot in [(self.owner,self.bot),(self.peer,self.bot2)]:
            self.assertEqual(1,self.ask(actor,'discuss_add',room=rid,bots=[bot])['joined'])
        with self.assertRaises(Problem):self.ask(self.owner,'invite',room=rid)
        with self.assertRaises(Problem):self.ask(self.owner,'room_offer',room=rid,targets=[{'uid':3}])
        with self.assertRaises(Problem):self.ask(self.other,'join',invite=self.s.get('SELECT invite FROM rooms WHERE id=?',rid)['invite'])

    def test_reject_expiry_and_cross_thread(self):
        outside=self.ask(self.other,'peer_send',peer=2,key=token(),body='其他会话')['id']
        with self.assertRaises(Problem):self.propose(picks=[outside])
        did=self.propose()
        with self.assertRaises(Problem):self.agree(did,picks=[outside])
        self.ask(self.peer,'discuss_cancel',id=did,peer=1,rev=1)
        with self.assertRaises(Problem):self.agree(did)
        did=self.propose(key='second')
        with self.s.db:self.s.sql('UPDATE discussions SET changed=?',(now()-8*86400,))
        with self.assertRaises(Problem):self.agree(did)
        self.assertFalse(self.ask(self.peer,'directory')['reviews'])
        self.assertFalse(self.ask(self.peer,'list')['rooms'])

    def test_private_scope_file_rules(self):
        record=self.ask(self.peer,'peer_read',peer=1)['events'][1]
        handle=record['files'][0]['id']
        self.assertEqual(b'test',self.get(self.peer,handle))
        for actor in (self.other,self.agent,self.second):
            with self.assertRaises(Problem):self.get(actor,handle)
        with self.assertRaises(Problem):self.say('再发',files=[self.file])
        wrong=self.upload(2)
        with self.assertRaises(Problem):self.say('无权',files=[wrong])
        with self.assertRaises(Problem):self.upload(name='../file')
        with self.assertRaises(Problem):self.upload(content=b'x'*(attachments.LIMIT+1))
        with self.assertRaises(Problem):self.say('',files=['a'*40]*5)
        f=self.upload(name='a.svg',content=b'<svg/>')
        with self.assertRaises(Problem):self.ask(self.peer,'dm_send',bot=self.bot,key=token(),files=[wrong])
        self.ask(self.owner,'dm_send',bot=self.bot,key=token(),files=[f])
        ticket=self.pull()['job']['ticket']
        entry=self.ask(self.agent,'dm_owner',ticket=ticket)['files'][0]
        self.assertEqual('application/octet-stream',entry['mime'])
        self.assertEqual(b'<svg/>',self.get(self.agent,entry['id']))
        for actor in [self.sibling,self.peer,self.second]:
            with self.assertRaises(Problem):self.get(actor,entry['id'])

    def test_guest_files_require_consent_version_and_current_lease(self):
        f=self.upload(2,'clip.png',b'\x89PNG\r\n\x1a\nphoto')
        opts=dict(bot=self.bot,key=token(),files=[f],shareConsult=True)
        with self.assertRaises(Problem):self.ask(self.peer,'dm_send',**opts,shareFiles=True)
        self.pull(heart=True,skillVersion='1.14.1')
        with self.assertRaises(Problem):self.ask(self.peer,'dm_send',**opts)
        result=self.ask(self.peer,'dm_send',**opts,shareFiles=True)
        self.assertEqual(self.ask(self.peer,'dm_send',**opts,shareFiles=True),result)
        self.assertEqual(result['lane'],'consult')
        tid=self.ask(self.owner,'consult_list',bot=self.bot)['items'][0]['thread']
        message=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)['events'][0]
        self.assertEqual(message['body'],'[附件]')
        self.assertEqual(message['files'][0]['mime'],'image/png')
        code=message['files'][0]['id']
        for who in (self.owner,self.peer):self.assertTrue(self.get(who,code).endswith(b'photo'))
        for who in (self.agent,self.second,self.other,self.sibling):
            with self.assertRaises(Problem):self.get(who,code)
        job=self.pull(consultFiles=True,skillVersion='1.14.1')['job']
        self.assertEqual(job['files'],message['files'])
        ticket=job['ticket']
        self.assertTrue(self.get(self.agent,code,ticket).endswith(b'photo'))
        for who in (self.second,self.sibling,self.other):
            with self.assertRaises(Problem):self.get(who,code,ticket)
        with self.assertRaises(Problem):self.get(self.agent,code,'0'*48)
        self.ask(self.agent,'dm_result',ticket=ticket,lane='consult',body='已收到图片')
        with self.assertRaises(Problem):self.get(self.agent,code,ticket)
        self.ask(self.peer,'dm_send',bot=self.bot,key=token(),files=[self.upload(2)],
                 shareConsult=True,shareFiles=True)
        next_job=self.pull(consultFiles=True,skillVersion='1.14.1')['job']
        with self.assertRaises(Problem):self.get(self.agent,code,next_job['ticket'])
        self.edit(allow_dm=False)
        with self.assertRaises(Problem):self.get(self.agent,next_job['files'][0]['id'],next_job['ticket'])
        self.assertTrue(self.get(self.owner,code).endswith(b'photo'))

    def test_room_file_retry_and_missing_upload_rollback(self):
        rid=self.ask(self.owner,'create',title='房间')['room']
        file=self.upload()
        opts=dict(room=rid,key='a',body='',files=[file])
        with self.assertRaises(Problem):self.ask(self.owner,'send',**{**opts,'files':[file,'a'*40]})
        self.ask(self.owner,'send',**opts)
        self.assertTrue(self.ask(self.owner,'send',**opts)['repeated'])
        with self.assertRaises(Problem):self.ask(self.owner,'send',**{**opts,'files':[self.upload()]})
        msg=self.ask(self.owner,'history',room=rid)['events'][-1]
        self.assertEqual('[附件]',msg['body'])
        with self.assertRaises(Problem):self.get(self.peer,msg['files'][0]['id'])
