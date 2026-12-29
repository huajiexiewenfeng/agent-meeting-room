"""Local HTTP timing probe, no live accounts, models or audio.

Run python tests/voice_latency.py. Both modes use the same in-memory server,
a fixed answer and identical send offsets. Only the polling policy differs.
"""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from statistics import median
import sys
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rooms import token
from server import make_server, VERSION


def sample(service,watch,count=8):
    db=service.store
    with db.cv,db.db:
        uid=db.sql('INSERT INTO users(login,nick) VALUES(?,?)',(token(),'Test')).lastrowid
        browser=db.issue(uid)['_credential']
        agent=db.issue(uid,'test')['_credential']

    def request(device,op,**kw):
        h={'X-Agent-Chat':'1','Content-Type':'application/json','Origin':service.origin}
        if device:
            h['Authorization']='Bearer '+agent
            kw.update(slot='probe')
        else:
            h['Cookie']='achat='+browser
        conn=HTTPConnection('127.0.0.1',service.server_port,timeout=9)
        conn.request('POST','/chat/api',json.dumps(dict(op=op,**kw)),h)
        r=conn.getresponse()
        value=json.loads(r.read())
        conn.close()
        if r.status!=200:raise RuntimeError(value)
        return value

    bot=request(True,'bot_register',name='Local',role='test',tool='test',catalog=[],online=True)['bot']
    pull=lambda watching:request(True,'dm_pull',skillVersion=VERSION,wake=True,watch=watching)
    pull(False)
    timings=[]

    def listen():
        for _ in range(4):
            if not watch:time.sleep(2.7)
            j=pull(watch).get('job')
            if j:
                received=time.perf_counter()
                request(True,'dm_result',ticket=j['ticket'],lane=j['lane'],body='ok')
                return received
        raise RuntimeError('listener timeout')

    with ThreadPoolExecutor(1) as workers:
        for n in range(count):
            future=workers.submit(listen)
            time.sleep((n+.5)*2.7/count)
            start=time.perf_counter()
            mid=request(False,'dm_send',bot=bot,body='test',key=token())['id']
            last=request(False,'dm_read',bot=bot)['events'][-1]
            while last.get('ref')!=mid:
                if not watch:time.sleep(2.6)
                else:time.sleep(.03)
                if time.perf_counter()-start>9:raise RuntimeError('read timeout')
                last=request(False,'dm_read',bot=bot,watch=watch,after=last['id'],state=last['state'])['events'][-1]
            seen=time.perf_counter()
            timings.append([round(1000*(v-start),1) for v in (future.result(),seen)])
    return dict(n=count,samplesMs=timings,medianMs=[round(median(a),1) for a in zip(*timings)])


if __name__=='__main__':
    httpd=make_server(':memory:',None)
    thread=threading.Thread(target=httpd.serve_forever,daemon=True)
    thread.start()
    try:
        for watch in (False,True):
            print(json.dumps(dict(watch=watch,**sample(httpd,watch))),flush=True)
    finally:
        httpd.shutdown()
        thread.join()
        httpd.server_close()
        httpd.store.db.close()
