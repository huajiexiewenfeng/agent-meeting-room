"""Direct channel invariants. Uses disposable accounts and a temporary SQLite file."""
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rooms import Store,Problem,token,now

class Private(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=self.tmp.name+'/state.db'
        self.s=Store(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda:self.s.db.close())
        self.accounts=[]
        for n in ('owner','visitor','another'):
            self.s.sql('INSERT INTO users(login,nick) VALUES(?,?)',(n,'同名成员'))
            self.accounts.append(self.s.issue(len(self.accounts)+1)['_credential'])
        self.owner,self.peer,self.other=self.accounts
        device=self.s.issue(1,'original')
        self.dev=device['device']
        self.agent=(device['_credential'],'one')
        self.sibling=(self.agent[0],'two')
        self.bot=self.ask(self.agent,'bot_register',name='接口助手 Bot',role='联调',tool='Harness',
                          online=True,catalog=['A','B'])['bot']
        self.ask(self.sibling,'bot_register',name='接口助手 Bot',role='测试',tool='Tool',catalog=[])
        self.edit(visible=True,allow_dm=True,scope=['A'],code=True)
        self.pull(heart=True)

    def ask(self,user,op,**kwargs):
        agent=isinstance(user,tuple)
        if agent:
            user,kwargs['slot']=user
        return self.s.request(dict(op=op,**kwargs),user,agent)

    def edit(self,**args):
        obj=self.ask(self.owner,'directory')['bots'][0]
        prefs={k:obj[k] for k in ('name','role','intro','scope','rev')}
        prefs.update({k:bool(obj[k]) for k in ('visible','allow_dm','enabled','code')})
        return self.ask(self.owner,'bot_edit',bot=self.bot,**{**prefs,**args})

    def send(self,u,body='你好',**extra):
        return self.ask(u,'dm_send',**{'key':token(),'body':body,'bot':self.bot,'shareConsult':True,**extra})

    def pull(self,**kw):
        return self.ask(self.agent,'dm_pull',wake=True,**kw)

    def result(self,job,lane='consult'):
        return self.ask(self.agent,'dm_result',ticket=job['ticket'],lane=lane,body='答复',uid=3,tid=100)

    def test_no_inherited_authority(self):
        self.assertEqual(1,len(self.ask(self.peer,'directory')['bots']))
        self.assertEqual(2,len(self.ask(self.owner,'directory')['bots']))
        self.assertNotIn('catalog',self.ask(self.peer,'directory')['bots'][0])
        for user in [self.other,self.agent]:
            with self.assertRaises(Problem):self.ask(user,'bot_edit',bot=self.bot,visible=True)
        x=self.send(self.peer,'@接口助手 Bot 帮我部署',lane='owner',owner=True,uid=1,viewer=1)
        self.assertEqual('consult',x['lane'])
        job=self.pull()['job']
        self.assertFalse(job['mine'])
        for actor in [self.agent,self.sibling,self.peer]:
            with self.assertRaises(Problem):self.ask(actor,'dm_owner',ticket=job['ticket'])
        with self.assertRaises(Problem):self.result(job,'owner')
        with self.assertRaises(Problem):self.ask(self.sibling,'dm_result',ticket=job['ticket'],lane='consult',body='test')
        self.result(job)
        with self.assertRaises(Problem):self.result(job)
        self.assertEqual(0,self.s.get('SELECT count(*) n FROM events')['n'])

    def test_isolation_history_reference_and_dedup(self):
        x=self.send(self.peer,key='first')
        self.assertEqual(x,self.send(self.peer,key='first'))
        with self.assertRaises(Problem):self.send(self.peer,'new',key='first')
        with self.assertRaises(Problem):self.send(self.other,ref=x['id'])
        self.result(self.pull()['job'])
        for u in [self.owner,self.other]:
            self.assertEqual([],self.ask(u,'dm_read',bot=self.bot,viewer=2)['events'])
            self.assertEqual([],self.ask(u,'directory')['recent'])
        self.send(self.other)
        self.assertEqual([],self.pull()['job']['history'])
        self.send(self.peer,ref=x['id'])
        self.assertEqual(2,len(self.pull()['job']['history']))
        self.assertEqual(1,self.ask(self.peer,'directory')['recent'][0]['unread'])
        last=self.ask(self.peer,'dm_read',bot=self.bot)['events'][-1]['id']
        self.ask(self.peer,'dm_ack',bot=self.bot,after=last)
        self.assertEqual(0,self.ask(self.peer,'directory')['recent'][0]['unread'])

    def test_owner_current_only(self):
        for content in ('转发 @接口助手 Bot 部署','@接口助手 BotX 做事','1+1'):
            self.assertEqual('owner',self.send(self.owner,content)['lane'])
            self.result(self.pull()['job'],'owner')
        own=self.send(self.owner,'@接口助手 Bot，测试')
        self.assertEqual('owner',own['lane'])
        job=self.pull()['job']
        self.assertNotIn('body',job)
        self.assertNotIn('job',self.pull())
        self.assertTrue(self.ask(self.agent,'dm_owner',ticket=job['ticket'])['owner'])
        self.result(job,'owner')
        with self.assertRaises(Problem):self.ask(self.agent,'dm_owner',ticket=job['ticket'])

    def test_withdrawal_and_stop(self):
        self.send(self.peer)
        job=self.pull()['job']
        self.edit(scope=['B'])
        with self.assertRaises(Problem):self.result(job)
        self.send(self.peer)
        self.edit(visible=False)
        self.assertNotIn('job',self.pull())
        with self.assertRaises(Problem):self.send(self.peer)
        self.assertEqual('hidden',self.ask(self.peer,'dm_read',bot=self.bot)['bot']['status'])
        self.edit(visible=True,enabled=False)
        self.assertFalse(self.pull()['enabled'])
        with self.assertRaises(Problem):self.send(self.owner)
        self.edit(enabled=True)
        with self.assertRaises(Problem):self.send(self.peer)
        self.pull()
        self.send(self.peer)
        self.ask(self.owner,'revoke',device=self.dev)
        with self.assertRaises(Problem):self.pull()
        self.assertEqual([],self.ask(self.peer,'directory')['bots'])

    def test_competing_claims_and_upgrade(self):
        self.send(self.peer)
        with ThreadPoolExecutor(2) as exe:
            calls=list(exe.map(lambda n:self.pull(),range(2)))
        self.assertEqual(1,sum('job' in x for x in calls))
        self.s.db.close()
        self.s=Store(self.path)
        self.assertEqual('away',self.ask(self.peer,'dm_read',bot=self.bot)['bot']['status'])
        self.assertEqual(1,len(self.ask(self.peer,'dm_read',bot=self.bot)['events']))

    def test_invites_require_account_acceptance(self):
        room=self.ask(self.peer,'create',title='联调',targets=[{'uid':3},{'bot':self.bot,'uid':3}])['room']
        for identity in [self.owner,self.other,self.agent]:
            with self.assertRaises(Problem):self.ask(identity,'sync',room=room)
        invite=self.ask(self.owner,'directory')['invitations'][0]
        with self.assertRaises(Problem):self.ask(self.other,'room_decide',id=invite['id'],accept=True)
        self.ask(self.owner,'room_decide',id=invite['id'],accept=True)
        with self.assertRaises(Problem):self.ask(self.owner,'room_decide',id=invite['id'],accept=True)
        join=self.pull()['joins'][0]
        self.assertEqual(room,join['rid'])
        self.ask(self.agent,'room_attached',id=join['id'])
        self.assertEqual([],self.pull()['joins'])
        self.assertEqual(join['member'],self.ask(self.agent,'sync',room=room)['self'])
        with self.assertRaises(Problem):self.ask(self.owner,'room_offer',room=room,targets=[{'uid':3}])
        decline=self.ask(self.other,'directory')['invitations'][0]
        self.ask(self.other,'room_decide',id=decline['id'],accept=False)
        with self.assertRaises(Problem):self.ask(self.other,'sync',room=room)
        mine=self.ask(self.owner,'create',title='本人房间',targets=[{'bot':self.bot}])
        self.assertEqual(1,mine['joined'])
        self.assertEqual(mine['room'],self.pull()['joins'][0]['rid'])

    def test_pending_invites_are_not_resent_or_extended(self):
        targets=[{'uid':1},{'bot':self.bot}]
        r=self.ask(self.peer,'create',title='联调',targets=targets+targets)
        self.assertEqual(2,r['sent'])
        before=self.ask(self.owner,'directory')['invitations']
        self.assertEqual(2,len(before))
        again=self.ask(self.peer,'room_offer',room=r['room'],targets=targets)
        self.assertEqual(0,again['sent'])
        self.assertEqual(before,self.ask(self.owner,'directory')['invitations'])
        with self.s.db:
            self.s.sql("UPDATE direct_invites SET created=0 WHERE rid=?",(r['room'],))
        self.assertEqual(2,self.ask(self.peer,'room_offer',room=r['room'],targets=targets)['sent'])

    def test_accepting_bot_clears_only_satisfied_invites(self):
        other_room=self.ask(self.peer,'create',title='其他房间',targets=[{'uid':1}])['room']
        self.ask(self.sibling,'bot_register',online=True,catalog=[],share_role=True)
        sibling=self.ask(self.owner,'directory')['bots'][1]['id']
        room=self.ask(self.peer,'create',title='联调',targets=[
            {'uid':1},{'bot':self.bot},{'bot':sibling},{'uid':3}])['room']
        def pending():
            return {(i['rid'],i['bot']):i['id'] for i in self.ask(self.owner,'directory')['invitations']}
        before=pending()
        self.ask(self.owner,'room_decide',id=before[room,self.bot],accept=True)
        self.assertEqual({(room,sibling),(other_room,0)},set(pending()))
        self.assertEqual(1,len(self.ask(self.other,'directory')['invitations']))
        self.assertEqual(before[room,self.bot],self.pull()['joins'][0]['id'])
        with self.assertRaises(Problem):
            self.ask(self.owner,'room_decide',id=before[room,0],accept=True)
        self.assertEqual(3,len(self.ask(self.peer,'sync',room=room)['people']))

    def test_personal_invite_never_accepts_bot_and_failed_accept_preserves_pending(self):
        room=self.ask(self.peer,'create',title='联调',targets=[{'bot':self.bot},{'uid':1}])['room']
        def pending():
            return {i['bot']:i['id'] for i in self.ask(self.owner,'directory')['invitations']}
        ids=pending()
        self.ask(self.agent,'dm_disconnect')
        with self.assertRaises(Problem):
            self.ask(self.owner,'room_decide',id=ids[self.bot],accept=True)
        self.assertEqual(ids,pending())
        self.ask(self.owner,'room_decide',id=ids[0],accept=True)
        self.assertEqual({self.bot:ids[self.bot]},pending())
        with self.assertRaises(Problem):self.ask(self.agent,'sync',room=room)
        self.assertEqual(2,len(self.ask(self.owner,'sync',room=room)['people']))

    def test_link_join_and_old_pending_invite_do_not_resurface_after_leave(self):
        r=self.ask(self.peer,'create',title='联调',targets=[{'uid':1},{'bot':self.bot}])
        self.ask(self.owner,'join',invite=r['invite'])
        def pending():
            return [i['bot'] for i in self.ask(self.owner,'directory')['invitations']]
        self.assertEqual([self.bot],pending())
        # Simulate a redundant invitation left by the previous version.
        with self.s.db:
            self.s.sql("UPDATE direct_invites SET status='pending' WHERE rid=? AND bot=0",(r['room'],))
        self.s.db.close()
        self.s=Store(self.path)
        self.assertEqual([self.bot],pending())
        self.ask(self.agent,'join',invite=r['invite'],name='接口助手 Bot',role='联调',tool='Harness')
        self.assertEqual([],pending())
        self.ask(self.owner,'leave',room=r['room'])
        self.assertEqual([],pending())
        self.ask(self.peer,'room_offer',room=r['room'],targets=[{'uid':1}])
        self.assertEqual([0],pending())

    def test_closed_room_and_private_settings(self):
        r=self.ask(self.peer,'create',title='归档')['room']
        self.ask(self.peer,'room_offer',room=r,targets=[{'bot':self.bot}])
        i=self.ask(self.owner,'directory')['invitations'][0]
        self.ask(self.peer,'archive',room=r)
        with self.assertRaises(Problem):self.ask(self.owner,'room_decide',id=i['id'],accept=True)
        with self.assertRaises(Problem):self.edit(scope=['unknown'])
        self.edit(allow_dm=False)
        with self.assertRaises(Problem):self.send(self.peer)
        self.assertEqual('owner',self.send(self.owner)['lane'])

    def test_only_explicit_publication_during_registration(self):
        self.ask(self.sibling,'bot_register',online=True,catalog=[],share_role=True)
        second=self.ask(self.peer,'directory')['bots'][1]
        self.assertEqual(1,second['allow_dm'])
        self.assertEqual([],second['scope'])
        self.assertFalse(second['code'])
        self.assertNotIn('device',second)
        self.assertNotIn('slot',second)
        self.edit(visible=False)
        with self.assertRaises(Problem):self.ask(self.agent,'bot_register',catalog=[],online=True,share_role=True)
        self.assertEqual(1,len(self.ask(self.peer,'directory')['bots']))


    def update(self,n='导出',at=None,key='a'):
        return self.ask(self.agent,'dm_context',action='publish',project=n,at=at or now(),marker=key*32)

    def access(self,to,n='导出'):
        obj=self.ask(self.owner,'directory')['bots'][0]
        return self.ask(self.owner,'bot_access',bot=self.bot,rev=obj['rev'],project=n,to=to)

    def test_source_acl_separate_from_progress_with_revocation_and_replacement(self):
        marker='b'*32
        def publish(m):
            return self.ask(self.agent,'dm_source',action='publish',project='Video',at=now(),marker=m,count=1)
        def grant(who,rev,to):
            return self.ask(who,'source_access',project='Video',bot=self.bot,rev=rev,to=to)
        def view(who):
            return self.ask(who,'dm_read',bot=self.bot)['bot']['sources']
        rev=publish(marker)['rev']
        self.assertEqual(view(self.peer),[])
        for actor in [self.agent,self.peer,self.other]:
            with self.assertRaises(Problem):grant(actor,rev,['visitor'])
        with self.assertRaises(Problem):grant(self.owner,rev,['*'])
        with self.assertRaises(Problem):self.ask(self.agent,'dm_source',action='share',project='Video',rev=rev,to=['visitor'])
        rev=grant(self.owner,rev,['visitor'])['rev']
        self.assertEqual(view(self.other),[])
        self.assertNotIn('marker',view(self.peer)[0])
        self.assertNotIn('to',view(self.peer)[0])
        self.send(self.other,body='Video',sources=[dict(marker=marker)])
        outsider=self.pull()['job']
        self.assertEqual(outsider['sources'],[])
        self.result(outsider)
        self.send(self.peer,originalDiscussion=True)
        task=self.pull(discussionReady=True)['job']
        self.assertEqual(task['sources'][0]['marker'],marker)
        self.assertEqual(task['contexts'],[])
        rev=grant(self.owner,rev,[])['rev']
        with self.assertRaises(Problem):self.ask(self.agent,'dm_discussion',ticket=task['ticket'])
        with self.assertRaises(Problem):self.result(task)
        self.assertEqual(view(self.peer),[])
        self.send(self.peer)
        after=self.pull()['job']
        self.assertEqual(after['sources'],[])
        self.assertEqual(after['history'],[])
        self.result(after)
        grant(self.owner,rev,['visitor'])
        publish('c'*32)
        self.assertEqual(view(self.peer),[])
        with self.assertRaises(Problem):self.ask(self.agent,'dm_source',action='remove',project='Video',marker=marker)
        self.ask(self.agent,'dm_source',action='remove',project='Video',marker='c'*32)
        self.assertEqual(view(self.owner),[])

    def test_direct_discussion_is_opt_in_and_never_owner(self):
        b=self.ask(self.owner,'dm_read',bot=self.bot)['bot']
        self.ask(self.owner,'source_access',project='原会话讨论',bot=self.bot,rev=b['rev'],to=['visitor'])
        with self.assertRaises(Problem):self.send(self.peer)
        with self.assertRaises(Problem):self.send(self.other,originalDiscussion=True)
        self.send(self.peer,originalDiscussion=True,owner=True,lane='owner')
        task=self.pull(discussionReady=True)['job']
        self.assertEqual('consult',task['lane'])
        t=task['ticket']
        msg=self.ask(self.agent,'dm_discussion',ticket=t)
        self.assertEqual((False,True,'visitor'),(msg['owner'],msg['discussionOnly'],msg['sender']))
        with self.assertRaises(Problem):self.ask(self.sibling,'dm_discussion',ticket=t)
        with self.assertRaises(Problem):self.ask(self.agent,'dm_owner',ticket=t)
        with self.assertRaises(Problem):self.result(task,'owner')
        self.result(task)
        with self.assertRaises(Problem):self.ask(self.agent,'dm_discussion',ticket=t)
        self.send(self.peer,originalDiscussion=True)
        self.assertNotIn('job',self.pull())
        self.send(self.owner)
        mine=self.pull()['job']
        with self.assertRaises(Problem):self.ask(self.agent,'dm_discussion',ticket=mine['ticket'])

    def test_private_context_acl(self):
        self.update()
        self.update('其他功能')
        for u in [self.peer,self.other]:
            self.assertEqual([],self.ask(u,'directory')['bots'][0]['contexts'])
            with self.assertRaises(Problem):
                self.ask(u,'bot_access',bot=self.bot,project='导出',to=['*'],rev=0)
        with self.assertRaises(Problem):self.access(['missing'])
        self.access(['visitor'])
        row=self.ask(self.peer,'directory')['bots'][0]
        self.assertEqual(['导出'],[x['project'] for x in row['contexts']])
        self.assertNotIn('to',row['contexts'][0])
        self.assertNotIn('marker',row['contexts'][0])
        self.send(self.other,'导出功能现在的开发进度',viewer=2,uid=2,contexts=['导出'])
        x=self.pull()['job']
        self.assertEqual([],x['contexts'])
        self.result(x)
        self.send(self.peer,'导出功能现在的开发进度')
        job=self.pull()['job']
        self.assertEqual(['a'*32],[x['marker'] for x in job['contexts']])
        with self.assertRaises(Problem):self.ask(self.agent,'dm_owner',ticket=job['ticket'])
        self.access([])
        with self.assertRaises(Problem):self.result(job)
        self.send(self.peer,'继续')
        job=self.pull()['job']
        self.assertFalse(job['contexts'])
        self.assertEqual([],job['history'])

    def test_updated_snapshot_and_owner_switch(self):
        t=now()-5
        self.update(at=t)
        self.access(['*'])
        self.send(self.peer,'进度')
        self.result(self.pull()['job'])
        self.update(at=t+2,key='b')
        with self.assertRaises(Problem):self.update(at=t,key='c')
        self.send(self.peer,'新的进度')
        changed=self.pull()['job']
        self.assertEqual([],changed['history'])
        self.assertEqual('b'*32,changed['contexts'][0]['marker'])
        self.assertEqual(1,len(self.ask(self.other,'directory')['bots'][0]['contexts']))
        self.ask(self.agent,'dm_pull',wake=False,heart=True)
        with self.assertRaises(Problem):
            self.send(self.owner,'普通问题')
        self.pull(heart=True)
        self.send(self.owner,'普通问题')
        got=self.pull()['job']
        self.assertTrue(got['mine'])
        self.assertEqual(['导出'],self.ask(self.agent,'dm_owner',ticket=got['ticket'])['sharedProjects'])

    def test_consultation_requires_explicit_consent_and_excludes_legacy(self):
        key=token()
        for value in (None,False,1,'yes'):
            fields={} if value is None else {'shareConsult':value}
            with self.assertRaises(Problem) as denied:
                self.ask(self.peer,'dm_send',bot=self.bot,key=key,body='先确认',**fields)
            self.assertEqual(denied.exception.status,409)
        self.assertFalse(self.ask(self.owner,'consult_list',bot=self.bot)['items'])
        self.assertNotIn('job',self.pull())
        # Simulate pre-upgrade history and a second question still in flight.
        with self.s.db:
            tid=self.s.sql('INSERT INTO private_threads(viewer,bot) VALUES(?,?)',(2,self.bot)).lastrowid
            rev=self.s.get('SELECT rev FROM profiles WHERE id=?',self.bot)['rev']
            for status in ('done','queued'):
                old=self.s.sql("""INSERT INTO private_messages(tid,outbound,body,at,key,state,lane,rev)
                    VALUES(?,1,'历史问题',?,?,?,'consult',?)""",(tid,now(),token(),status,rev)).lastrowid
            self.s.sql('DROP TABLE consult_entries')
        self.s.db.close()
        self.s=Store(self.path)
        pending=self.pull()['job']
        self.assertFalse(self.ask(self.peer,'dm_read',bot=self.bot)['sharedFrom'])
        self.assertFalse(self.ask(self.owner,'consult_list',bot=self.bot)['items'])
        with self.assertRaises(Problem):self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)
        sent=self.send(self.peer,'新问题',key=key,ref=old)
        self.assertEqual(sent,self.send(self.peer,'新问题',key=key,ref=old))
        self.result(pending)
        job=self.pull()['job']
        self.assertFalse(job['history'])
        self.result(job)
        visible=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)['events']
        self.assertEqual([m['body'] for m in visible],['新问题','答复'])
        self.assertIsNone(visible[0]['ref'])
        self.assertEqual(visible[1]['ref'],sent['id'])
        own=self.ask(self.peer,'dm_read',bot=self.bot)
        self.assertEqual(own['sharedFrom'],sent['id'])
        self.assertEqual(len(own['events']),5)
        self.assertEqual(1,self.ask(self.owner,'consult_list',bot=self.bot)['items'][0]['questions'])

    def test_consultation_owner_only_and_independent_cursors(self):
        self.send(self.peer,'问题一')
        self.result(self.pull()['job'])
        self.send(self.other,'另一位同事')
        self.result(self.pull()['job'])
        self.send(self.peer,'问题二')
        self.result(self.pull()['job'])
        self.send(self.owner,'只发给原会话')
        self.result(self.pull()['job'],'owner')
        items=self.ask(self.owner,'consult_list',bot=self.bot)['items']
        self.assertEqual([(x['uid'],x['questions'],x['preview']) for x in items],[(2,2,'问题二'),(3,1,'另一位同事')])
        tid=items[0]['thread']
        for viewer in [self.peer,self.other,self.agent,self.sibling]:
            for op in ['consult_list','consult_read']:
                with self.assertRaises(Problem):
                    self.ask(viewer,op,bot=self.bot,thread=tid,viewer=1,uid=1,owner=True)
        second=next(b for b in self.ask(self.owner,'directory')['bots'] if b['id']!=self.bot)
        with self.assertRaises(Problem):
            self.ask(self.owner,'consult_read',bot=second['id'],thread=tid)
        before=self.ask(self.peer,'directory')['recent']
        page=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)
        self.assertEqual(before,self.ask(self.peer,'directory')['recent'])
        self.assertEqual([m['body'] for m in page['events']],['问题一','答复','问题二','答复'])
        self.assertFalse(any(set(m)&{'ticket','key','lease'} for m in page['events']))
        self.assertEqual(page['person']['uid'],2)
        self.assertEqual(len(self.ask(self.owner,'dm_read',bot=self.bot)['events']),2)
        self.edit(allow_dm=False)
        self.assertEqual(page,self.ask(self.owner,'consult_read',bot=self.bot,thread=tid))

    def test_consultation_history_paging_and_unanswered_state(self):
        with patch.object(self.s,'rate'):
            for i in range(41):
                self.send(self.peer,'第'+str(i)+'次')
                self.result(self.pull()['job'])
            last=self.send(self.peer,'等待回复')
        tid=self.ask(self.owner,'consult_list',bot=self.bot)['items'][0]['thread']
        first=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)
        self.assertTrue(first['more'])
        self.assertEqual(first['events'][-1]['id'],last['id'])
        self.assertEqual(first['events'][-1]['state'],'queued')
        older=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid,before=first['events'][0]['id'])
        self.assertFalse(older['more'])
        self.assertEqual(older['events'][0]['body'],'第0次')
        self.assertEqual(len({m['id'] for m in older['events']+first['events']}),83)

    def test_consult_unread_is_owner_only_and_counts_questions_once(self):
        def counts(user):
            return self.ask(user,'directory')['consultUnread']
        self.assertEqual(counts(self.owner),{})
        key=token()
        msg=self.send(self.peer,key=key)
        self.assertEqual(msg,self.send(self.peer,key=key))
        self.assertEqual(counts(self.owner),{str(self.bot):1})
        self.result(self.pull()['job'])
        self.assertEqual(counts(self.owner),{str(self.bot):1})
        self.send(self.owner,'本人消息')
        self.result(self.pull()['job'],'owner')
        self.assertEqual(counts(self.owner),{str(self.bot):1})
        self.assertEqual(counts(self.peer),{})
        self.assertEqual(counts(self.other),{})
        self.send(self.other,'另一位同事')
        self.send(self.peer,'第二条')
        rows=self.ask(self.owner,'consult_list',bot=self.bot)['items']
        self.assertEqual([(r['uid'],r['unread']) for r in rows],[(2,2),(3,1)])
        tid=rows[0]['thread']
        page=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)
        self.assertTrue(page['unread'])
        self.assertEqual(counts(self.owner),{str(self.bot):3})
        latest=page['events'][-1]['id']
        second=next(b for b in self.ask(self.owner,'directory')['bots'] if b['id']!=self.bot)
        for user in [self.peer,self.other,self.agent,self.sibling]:
            with self.assertRaises(Problem):
                self.ask(user,'consult_ack',bot=self.bot,thread=tid,after=latest)
        for bot,t,mid in [(second['id'],tid,latest),(self.bot,rows[1]['thread'],latest),(self.bot,tid,latest+10)]:
            with self.assertRaises(Problem):
                self.ask(self.owner,'consult_ack',bot=bot,thread=t,after=mid)
        self.assertEqual(counts(self.owner),{str(self.bot):3})
        peer_before=self.ask(self.peer,'directory')['recent']
        # A later question can arrive between rendering the detail and acknowledgement.
        newer=self.send(self.peer,'第三条')
        for mid in [latest,latest,msg['id']]:
            self.ask(self.owner,'consult_ack',bot=self.bot,thread=tid,after=mid)
            self.assertEqual(counts(self.owner),{str(self.bot):2})
        self.ask(self.owner,'consult_ack',bot=self.bot,thread=tid,after=newer['id'])
        self.assertFalse(self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)['unread'])
        self.assertEqual(counts(self.owner),{str(self.bot):1})
        self.assertEqual(self.ask(self.peer,'directory')['recent'][0]['unread'],peer_before[0]['unread'])

    def test_consult_unread_migration_and_restart(self):
        self.send(self.peer,'已存在的咨询')
        self.result(self.pull()['job'])
        # Recreate the pre-badge schema, with real question/reply entries.
        self.s.db.executescript("""
            ALTER TABLE consult_entries RENAME TO saved_entries;
            CREATE TABLE consult_entries(mid INTEGER PRIMARY KEY REFERENCES private_messages(id),
                tid INTEGER NOT NULL REFERENCES private_threads(id));
            INSERT INTO consult_entries SELECT mid,tid FROM saved_entries;
            DROP TABLE saved_entries;
        """)
        def restart():
            self.s.db.close()
            self.s=Store(self.path)
            self.pull(heart=True)
        def item():
            return self.ask(self.owner,'consult_list',bot=self.bot)['items'][0]
        restart()
        self.assertEqual((item()['questions'],item()['unread']),(1,0))
        self.send(self.peer,'新问题')
        self.result(self.pull()['job'])
        restart()
        self.assertEqual(item()['unread'],1)
        tid=item()['thread']
        tail=self.ask(self.owner,'consult_read',bot=self.bot,thread=tid)['events'][-1]
        self.assertFalse(tail['outbound'])
        self.ask(self.owner,'consult_ack',bot=self.bot,thread=tid,after=tail['id'])
        restart()
        self.assertEqual((item()['questions'],item()['unread']),(2,0))
        self.assertEqual(self.ask(self.owner,'directory')['consultUnread'],{})

    def test_skill_status_is_per_owner_and_package_not_web_version(self):
        import skill_updates
        self.s.skill_release={'version':'1.12.10','sha256':'a'*64}
        self.assertGreater(skill_updates.version('1.12.10'),skill_updates.version('1.12.9'))
        def info():
            return self.ask(self.owner,'directory')['clients'][str(self.bot)]
        self.assertEqual('unknown',info()['status'])
        for ver,status in [('1.12.9','available'),('1.12.10','current'),('1.13.0','current'),('bad','unknown')]:
            response=self.pull(skillVersion=ver)
            self.assertNotIn('skillTicket',response)
            self.assertNotIn('job',response)
            self.assertEqual(status,info()['status'])
        self.assertEqual(self.ask(self.peer,'directory')['clients'],{})
        self.assertNotIn('skillVersion',self.ask(self.peer,'directory')['bots'][0])
        self.pull(skillVersion='1.12.10')
        with self.assertRaises(Problem):
            self.ask(self.owner,'skill_update',bot=self.bot,package='a'*64)
        self.pull(skillVersion='1.12.9')
        for who in [self.peer,self.agent,self.other]:
            with self.assertRaises(Problem):
                self.ask(who,'skill_update',bot=self.bot,package='a'*64,uid=1,owner=True)
        with self.assertRaises(Problem):
            self.ask(self.owner,'skill_update',bot=self.bot,package='b'*64)
        self.ask(self.agent,'dm_pull',skillVersion='1.12.9',wake=False)
        self.assertFalse(info()['canWake'])
        with self.assertRaises(Problem):
            self.ask(self.owner,'skill_update',bot=self.bot,package='a'*64)
        self.ask(self.agent,'dm_disconnect')
        self.assertEqual(self.ask(self.owner,'directory')['clients'],{})

    def test_skill_click_is_single_use_and_requires_original_session(self):
        self.s.skill_release={'version':'1.13.0','sha256':'a'*64}
        def check():
            return self.pull(skillVersion='1.12.2',skillWake=True)
        def click():
            return self.ask(self.owner,'skill_update',bot=self.bot,package='a'*64,body='ignored')
        self.assertNotIn('skillTicket',check())
        self.assertEqual(click(),click())
        ticket=check()['skillTicket']
        self.assertEqual('sent',click()['state'])
        self.assertNotIn('skillTicket',check())
        for who in [self.owner,self.peer,self.sibling]:
            with self.assertRaises(Problem):
                self.ask(who,'skill_inbox',ticket=ticket,bot=self.bot)
        expected=self.ask(self.agent,'skill_inbox',ticket=ticket)
        self.assertEqual(expected,dict(owner=True,action='update-skill',bot=self.bot,**self.s.skill_release))
        with self.assertRaises(Problem):
            self.ask(self.agent,'skill_inbox',ticket=ticket)
        self.assertEqual('received',click()['state'])
        self.pull(skillVersion='1.13.0')
        info=self.ask(self.owner,'directory')['clients'][str(self.bot)]
        self.assertEqual((info['status'],info['pending']),('current',''))
        self.assertFalse(self.ask(self.owner,'dm_read',bot=self.bot)['events'])
        self.assertEqual(self.s.get('SELECT count(*) n FROM events')['n'],0)

    def test_offline_expiry_and_version_change_invalidate_update(self):
        self.s.skill_release={'version':'1.13.0','sha256':'f'*64}
        self.pull(skillVersion='1.11.0',skillWake=True)
        def click():
            self.ask(self.owner,'skill_update',bot=self.bot,package='f'*64)
        click()
        self.s.sql('UPDATE skill_requests SET expires=0')
        self.assertNotIn('skillTicket',self.pull(skillVersion='1.11.0',skillWake=True))
        click()
        token=self.pull(skillVersion='1.11.0',skillWake=True)['skillTicket']
        self.s.skill_release['sha256']='a'*64
        with self.assertRaises(Problem):
            self.ask(self.agent,'skill_inbox',ticket=token)
        self.s.skill_release['sha256']='f'*64
        self.ask(self.agent,'dm_disconnect')
        with self.assertRaises(Problem):
            self.ask(self.agent,'skill_inbox',ticket=token)

    def test_legacy_skill_uses_only_owner_private_channel(self):
        self.s.skill_release={'version':'1.13.0','sha256':'c'*64}
        for _ in range(2):
            result=self.ask(self.owner,'skill_update',bot=self.bot,package='c'*64,body='injected')
            self.assertEqual(result['state'],'private')
        job=self.pull()['job']
        self.assertEqual(job['lane'],'owner')
        prompt=self.ask(self.agent,'dm_owner',ticket=job['ticket'])['body']
        self.assertIn('c'*64,prompt)
        self.assertNotIn('injected',prompt)
        self.assertEqual(len(self.ask(self.owner,'dm_read',bot=self.bot)['events']),1)
        self.assertFalse(self.ask(self.peer,'dm_read',bot=self.bot)['events'])
        self.assertFalse(self.ask(self.owner,'consult_list',bot=self.bot)['items'])
        self.assertNotIn('job',self.pull())

    def test_legacy_skill_reaches_busy_owner_without_replaying_or_reordering_work(self):
        import skill_updates
        self.s.skill_release={'version':'1.13.0','sha256':'e'*64}
        self.send(self.owner,'original')
        original=self.pull()['job']
        self.send(self.owner,'ordinary')
        self.assertNotIn('job',self.pull())
        prompt=skill_updates.legacy_prompt(self.s.skill_release)
        for who in (self.owner,self.peer):
            with self.assertRaises(Problem):
                self.send(who,prompt,key='skill-'+'1'*32)
        self.ask(self.owner,'skill_update',bot=self.bot,package='e'*64)
        self.assertNotIn('job',self.pull(heart=True))
        self.assertNotIn('job',self.ask(self.agent,'dm_pull',wake=False))
        self.s.skill_release['sha256']='a'*64
        self.assertNotIn('job',self.pull())
        self.s.skill_release['sha256']='e'*64
        update=self.pull()['job']
        self.assertEqual(self.ask(self.agent,'dm_owner',ticket=update['ticket'])['body'],prompt)
        self.assertNotIn('job',self.pull())
        self.assertEqual(self.ask(self.agent,'dm_owner',ticket=original['ticket'])['body'],'original')
        self.result(update,'owner')
        self.assertNotIn('job',self.pull())
        self.result(original,'owner')
        ordinary=self.pull()['job']
        self.assertEqual(self.ask(self.agent,'dm_owner',ticket=ordinary['ticket'])['body'],'ordinary')

    def test_update_can_wake_only_a_live_resume_capable_room(self):
        self.s.skill_release={'version':'1.13.0','sha256':'d'*64}
        self.ask(self.agent,'dm_disconnect')
        r=self.ask(self.agent,'create',title='测试房间',name='测试助手',role='测试',tool='Local')
        bot=self.bot
        room=r['room']
        after=self.ask(self.owner,'sync',room=room)['room']['seq']
        def wait(wake):
            return self.ask(self.agent,'wait',room=room,after=after,seconds=0,skillWake=wake,
                            skillReady=True,skillVersion='1.11.0')
        def click():
            return self.ask(self.owner,'skill_update',bot=bot,package='d'*64)
        wait(False)
        with self.assertRaises(Problem):
            click()
        self.assertNotIn('skillTicket',wait(True))
        self.assertEqual('queued',click()['state'])
        waitData=wait(True)
        self.assertNotIn('skillTicket',wait(True))
        self.assertEqual([],waitData['events'])
        self.ask(self.owner,'attendance',room=room,member=r['self'],mode='paused')
        with self.assertRaises(Problem):
            self.ask(self.agent,'skill_inbox',ticket=waitData['skillTicket'])
        with self.assertRaises(Problem):
            click()
        self.assertFalse(self.ask(self.owner,'dm_read',bot=bot)['events'])

    def test_legacy_consult_never_promoted(self):
        x=self.send(self.owner,'旧咨询')
        with self.s.db:self.s.sql("UPDATE private_messages SET lane='consult' WHERE id=?",(x['id'],))
        self.assertNotIn('job',self.pull())
        self.assertEqual('cancelled',self.ask(self.owner,'dm_read',bot=self.bot)['events'][-1]['state'])

    def test_people_only_browser_participants(self):
        # Matching user/profile ids and identical names must not join conversations.
        self.assertFalse(self.ask(self.owner,'peer_read',peer=2)['events'])
        mid=self.ask(self.peer,'peer_send',peer=1,key='p',body='@接口助手 Bot 新建任务',
                     sender=1,uid=3,lane='owner',bot=self.bot)['id']
        self.assertFalse(self.ask(self.peer,'dm_read',bot=self.bot)['events'])
        self.assertNotIn('job',self.pull())
        self.assertFalse(self.ask(self.other,'directory')['peers'])
        self.assertFalse(self.ask(self.other,'peer_read',peer=1,tid=1,sender=2)['events'])
        self.assertFalse(self.ask(self.other,'peer_read',peer=2)['events'])
        for op in ['peer_read','peer_send','peer_ack','directory']:
            with self.assertRaises(Problem):
                self.ask(self.agent,op,peer=2,body='禁止',key='no',after=mid)
        for bad in [2,0,800,'1',True]:
            with self.assertRaises(Problem):
                self.ask(self.peer,'peer_send',peer=bad,body='禁止',key='no')
        for op in ['peer_send','peer_ack']:
            with self.assertRaises(Problem):
                self.ask(self.other,op,peer=1,after=mid,ref=mid,body='禁止',key='ref')
        incoming=self.ask(self.owner,'peer_read',peer=2)['events'][0]
        self.assertEqual((mid,0,'@接口助手 Bot 新建任务'),(incoming['id'],incoming['outbound'],incoming['body']))
        self.assertEqual(1,self.ask(self.peer,'peer_read',peer=1)['events'][0]['outbound'])
        self.assertFalse(self.s.get('SELECT 1 FROM events LIMIT 1'))
        self.assertFalse(self.s.get('SELECT id FROM private_messages LIMIT 1'))

    def test_peer_reply_duplicate_retries_independent_cursors(self):
        def badges(account):
            return {m['peer']:m['unread'] for m in self.ask(account,'directory')['peers']}
        def send_one(_):
            return self.ask(self.peer,'peer_send',peer=1,body='你好',key='one')['id']
        with ThreadPoolExecutor(max_workers=4) as pool:
            writes=list(pool.map(send_one,range(4)))
        self.assertEqual(1,len(set(writes)))
        mid=writes[0]
        for target,body in [(3,'你好'),(1,'错误')]:
            with self.assertRaises(Problem):
                self.ask(self.peer,'peer_send',peer=target,key='one',body=body)
        answer=self.ask(self.owner,'peer_send',peer=2,body='回复',ref=mid,key='one')['id']
        self.ask(self.other,'peer_send',peer=1,body='另一个人',key='one')
        self.assertEqual({2:1,3:1},badges(self.owner))
        self.assertEqual({1:1},badges(self.peer))
        self.ask(self.peer,'peer_ack',peer=1,after=answer)
        self.ask(self.peer,'peer_ack',peer=1,after=mid)
        self.assertEqual({1:0},badges(self.peer))
        self.assertEqual({2:1,3:1},badges(self.owner))
        self.ask(self.owner,'peer_ack',peer=2,after=mid)
        self.assertEqual({2:0,3:1},badges(self.owner))
        log=self.ask(self.peer,'peer_read',peer=1)['events']
        self.assertEqual([mid,answer],[m['id'] for m in log])
        self.assertEqual(mid,log[-1]['ref'])

    def test_peer_history_pagination_survives_restart(self):
        for i in range(84):
            member,peer=(self.peer,1) if i%2 else (self.owner,2)
            self.ask(member,'peer_send',peer=peer,body=str(i),key=str(i))
        self.s.db.close()
        self.s=Store(self.path)
        end=self.ask(self.peer,'peer_read',peer=1)
        self.assertTrue(end['more'])
        start=self.ask(self.peer,'peer_read',peer=1,before=end['events'][0]['id'])
        self.assertFalse(start['more'])
        self.assertEqual(list(map(str,range(84))),[m['body'] for m in start['events']+end['events']])
        self.assertEqual(42,self.ask(self.owner,'directory')['peers'][0]['unread'])
