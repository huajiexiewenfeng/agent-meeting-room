"""Agent Chat internal HTTP endpoint. Use behind the /chat/ reverse proxy."""
import argparse
import io
import http.cookies
import http.server
import json
import os
import socket
import socketserver
import threading
import time
import traceback
import zipfile
from pathlib import Path
from urllib.parse import urlsplit, unquote

from rooms import Store, Problem, require, digest
import attachments
import direct
import skill_updates
import voice

BASE=Path(__file__).resolve().parent
VERSION='1.18.0'

def skill_zip():
    bundle=io.BytesIO()
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
        for f in ('SKILL.md','agents/openai.yaml','scripts/chat.mjs'):
            item=zipfile.ZipInfo('agent-chat/'+f,(2026,12,24,0,0,0))
            item.create_system=3  # Unix file metadata, also when building on Windows
            item.external_attr=0o100644 << 16
            z.writestr(item,(BASE/'skill'/'agent-chat'/f).read_bytes(),zipfile.ZIP_DEFLATED)
    return bundle.getvalue()

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    server_version='AgentChat'
    sys_version=''

    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(40)

    def deliver(self,data,kind='application/json; charset=utf-8',status=200,cookie=None,disposition=None,parts=None):
        try:
            if not isinstance(data,bytes):
                data=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('X-Frame-Options','DENY')
            if parts is not None:
                self.send_header('X-Speech-Parts',str(parts))
            self.send_header('Content-Security-Policy',
                "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
            if disposition:
                self.send_header('Content-Disposition',disposition)
                self.send_header('Cross-Origin-Resource-Policy','same-origin')
                self.send_header('Content-Security-Policy',"default-src 'none'; sandbox")
            if kind=='application/zip':
                self.send_header('Content-Disposition','attachment; filename="agent-chat.zip"')
            if cookie is not None:
                flags='; Secure' if self.request_origin.startswith('https:') else ''
                self.send_header('Set-Cookie',self.cookie_name+'='+cookie+'; Path=/chat/; HttpOnly; SameSite=Strict; Max-Age='+('604800' if cookie else '0')+flags)
            self.end_headers()
            if self.command!='HEAD':
                self.wfile.write(data)
        except (ConnectionError,TimeoutError):
            pass

    @property
    def request_origin(self):
        # A second scheme is opt-in and only accepted on the private proxy socket.
        if not self.server.also_https:
            return self.server.origin
        require(len(self.headers.get_all('Host',[]))==1 and len(self.headers.get_all('Origin',[]))<=1,'重复请求头')
        proto=self.headers.get_all('X-Forwarded-Proto',[])
        require(proto in (['https'],['http']),'入口协议无效')
        return self.server.origin.replace('http://','https://',1) if proto==['https'] else self.server.origin

    @property
    def cookie_name(self):
        # Cookies ignore ports. Do not let the legacy HTTP login overwrite the TLS login.
        if self.server.also_https and self.request_origin.startswith('https:'):
            return '__Secure-achat'
        return 'achat'

    def browser_cookie(self):
        jar=http.cookies.SimpleCookie(self.headers.get('Cookie',''))
        name=self.cookie_name
        return jar[name].value if name in jar else ''

    def download(self,path):
        from urllib.parse import quote
        try:
            require(self.headers.get('Host')==urlsplit(self.request_origin).netloc,'来源无效')
            auth=self.headers.get('Authorization','')
            require(not auth or auth.startswith('Bearer '),'授权格式错误',401)
            db=self.server.store
            with db.cv,db.db:
                account=db.auth(auth[7:] if auth else self.browser_cookie(),bool(auth))
                f=attachments.fetch(db,account,path.split('/')[-1],self.headers.get('X-Agent-Slot',''),
                                    self.headers.get('X-Consult-Ticket',''))
            view=self.path==path+'?preview' and (f['mime'].startswith('image/') or f['mime']==voice.MIME)
            name=quote(f['name'],safe='')
            head=('inline' if view else 'attachment')+"; filename*=UTF-8''"+name
            self.deliver(f['payload'],f['mime'] if view else 'application/octet-stream',disposition=head)
        except Problem as e:
            self.deliver({'error':str(e)},status=e.status)

    def upload(self,origin,size):
        require(origin==self.request_origin and self.headers.get('X-Agent-Chat')=='1'
                and not self.headers.get('Authorization'),'请使用本人网页账号')
        require(self.headers.get_content_type()=='application/octet-stream','需要文件流',415)
        require(0<size<=attachments.LIMIT,'单个文件上限 10 MB',413)
        db=self.server.store
        raw=self.browser_cookie()
        with db.cv,db.db:
            uid=db.auth(raw,False)['uid']
        require(self.server.transfers.acquire(False),'上传繁忙，请稍后重试',429)
        try:
            data=self.rfile.read(size)
            require(len(data)==size,'文件传输中断',400)
            name=unquote(self.headers.get('X-File-Name',''),errors='strict')
            with db.cv,db.db:
                require(db.auth(raw,False)['uid']==uid)
                result=attachments.upload(db,uid,name,data,recording=self.headers.get('X-Chat-Voice')=='1')
            self.deliver(result)
        finally:
            self.server.transfers.release()

    def audio_turn(self,origin,size):
        require(origin==self.request_origin and not self.headers.get('Authorization')
                and self.headers.get('X-Agent-Chat')=='1','请使用本人网页账号')
        require(self.headers.get_content_type()==voice.MIME,'需要 WAV 原声',415)
        require(44<size<=voice.MAX_TURN_BYTES,'请将语音控制在 24 秒内',413)
        meta=self.headers.get('X-Voice-Turn','')
        require(0<len(meta)<=640,'语音发送参数无效',400)
        p=json.loads(meta)
        require(isinstance(p,dict) and set(p)=={'bot','viewer','key','voiceRev','originalAudio','audioRoute'}
                and p.get('originalAudio') is True,'请明确确认直发原声',400)
        raw=self.browser_cookie()
        store=self.server.store
        with store.cv,store.db:
            store.auth(raw,False)
        wav=self.rfile.read(size)
        require(len(wav)==size,'语音传输中断',400)
        ip=self.headers.get('X-Real-IP','local') if self.server.unix else self.client_address[0]
        result=store.request(dict(p,op='dm_turn',confirmed=True,_wave=wav),raw,False,ip)
        self.deliver(result)

    def speech(self,origin,size):
        require(origin==self.request_origin and self.headers.get('X-Agent-Chat')=='1'
                and not self.headers.get('Authorization'),'请使用本人网页账号')
        asr=self.path=='/chat/transcribe'
        require(self.headers.get_content_type()==(voice.MIME if asr else 'application/json'),'语音请求格式不正确',415)
        require(0<size<=(voice.MAX_BYTES if asr else 2048),'语音请求过大或为空',413)
        db,raw=self.server.store,self.browser_cookie()
        with db.cv,db.db:
            uid=db.auth(raw,False)['uid']
            db.rate(('speech',asr,uid),30 if asr else 90)
        require(self.server.speech_slots.acquire(False),'语音服务繁忙，请稍后重试',429)
        try:
            data=self.rfile.read(size)
            require(len(data)==size,'语音传输中断',400)
            if asr:
                language=self.headers.get('X-Voice-Language','auto')
                require(language in ('auto','zh'),'不支持这种识别语言',400)
                result={'text':self.server.speech.transcribe(data,language)}
            else:
                p=json.loads(data.decode('utf8'))
                require(isinstance(p,dict),'无效的朗读请求',400)
                with db.cv,db.db:
                    body=voice.answer(db,uid,p)
                    grant=db.calls.playback(db,uid,p,digest(raw)) if 'floor' in p else None
                brief=(grant and grant.get('auto')) or (p.get('scope')=='dm' and 'question' in p)
                parts=[voice.spoken_answer(body)] if brief else voice.sentences(body)
                i=voice.num(p,'part')
                require(i<len(parts),'语音片段不存在',404)
                result=self.server.speech.speak(parts[i],grant)
            # Inference does not hold the chat lock. Recheck after a logout or departure.
            with db.cv,db.db:
                require(db.auth(raw,False)['uid']==uid)
                if not asr:
                    require(voice.answer(db,uid,p)==body)
                    if grant is not None:
                        require(db.calls.playback(db,uid,p,digest(raw)) is grant)
            if asr:self.deliver(result)
            else:self.deliver(result,voice.MIME,parts=len(parts))
        finally:
            self.server.speech_slots.release()

    def do_GET(self):
        path=urlsplit(self.path).path
        if path.startswith('/chat/file/'):
            return self.download(path)
        if path=='/chat/health':
            self.deliver({'service':'agent-chat','version':VERSION,'skill':self.server.store.skill_release,'ok':True,
                          'speech':self.server.speech.capabilities()})
        elif path=='/chat/agent-chat.zip':
            self.deliver(self.server.bundle,'application/zip')
        elif path in ('/chat/','/chat/index.html','/chat/app.js','/chat/ui.css','/chat/logo.svg',
                      '/chat/voice.js','/chat/voice.css','/chat/pcm-worklet.js','/chat/voice-gate.js','/chat/call.js',
                      '/chat/direct-voice.js'):
            file=BASE/'web'/(path[6:] or 'index.html')
            mime={'.js':'text/javascript','.html':'text/html','.css':'text/css','.svg':'image/svg+xml'}
            self.deliver(file.read_bytes(),mime[file.suffix]+'; charset=utf-8')
        else:
            self.deliver({'error':'页面不存在'},status=404)

    do_HEAD=do_GET

    def do_POST(self):
        try:
            require(self.path in ('/chat/api','/chat/upload','/chat/transcribe','/chat/speech','/chat/audio-turn'),'接口不存在',404)
            require(self.headers.get('Host')==urlsplit(self.request_origin).netloc,'无效来源')
            origin=self.headers.get('Origin')
            require(not origin or origin==self.request_origin,'无效操作来源')
            if self.path=='/chat/audio-turn':
                return self.audio_turn(origin,int(self.headers.get('Content-Length','0')))
            if self.path=='/chat/upload':
                return self.upload(origin,int(self.headers.get('Content-Length','0')))
            if self.path in ('/chat/transcribe','/chat/speech'):
                return self.speech(origin,int(self.headers.get('Content-Length','0')))
            require(self.headers.get('X-Agent-Chat')=='1' and self.headers.get_content_type()=='application/json','需要 JSON 请求',415)
            size=int(self.headers.get('Content-Length','0'))
            require(1<=size<=262144,'请求体过大或为空',413)
            p=json.loads(self.rfile.read(size).decode('utf8'))
            require(isinstance(p,dict),'无效请求',400)
            auth=self.headers.get('Authorization','')
            agent=bool(auth)
            if agent:
                require(auth.startswith('Bearer '),'授权格式错误',401)
                raw=auth[7:]
            else:
                require(origin==self.request_origin or p.get('op') in ('pair','claim'),'请使用本站页面')
                raw=self.browser_cookie()
            ip=self.headers.get('X-Real-IP','local') if self.server.unix else self.client_address[0]
            result=self.server.store.request(p,raw,agent,ip)
            cookie=result.pop('_credential',None)
            if p['op']=='logout' and not agent:
                cookie=''
            self.deliver(result,cookie=cookie)
        except Problem as exc:
            self.deliver({'error':str(exc)},status=exc.status)
        except (ValueError,TypeError,UnicodeError,RecursionError,http.cookies.CookieError):
            self.deliver({'error':'无效请求格式'},status=400)
        except Exception:
            traceback.print_exc()
            self.deliver({'error':'操作未完成，请重试'},status=500)

class Limited(socketserver.ThreadingMixIn):
    daemon_threads=True
    request_queue_size=128
    _next_prune=0

    def service_actions(self):
        # Release stale signaling and temporary broadcast audio even if
        # every participant disappears without sending a leave event.
        stamp=time.monotonic()
        if stamp>=self._next_prune:
            self._next_prune=stamp+2
            with self.store.cv,self.store.db:
                self.store.calls.prune()
                direct.prune_audio(self.store)
        super().service_actions()

    def process_request(self,request,addr):
        if not self.capacity.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request,addr)
        except BaseException:
            self.capacity.release()
            raise
    def process_request_thread(self,request,addr):
        try:
            super().process_request_thread(request,addr)
        finally:
            self.capacity.release()

class Local(Limited,http.server.HTTPServer):
    pass

def make_server(state,origin,port=0,fd=None,*,speech=None,also_https=False):
    if also_https:
        public=urlsplit(origin or '')
        if (fd is None or public.scheme!='http' or not public.hostname or not public.port
                or public.username is not None or origin!='http://'+public.netloc):
            raise ValueError('--also-https requires --fd and an http://host:port origin')
    if fd is not None:
        class Unix(Limited,socketserver.UnixStreamServer):
            pass
        httpd=Unix('',Handler,bind_and_activate=False)
        httpd.socket.close()
        httpd.socket=socket.socket(fileno=fd)
    else:
        httpd=Local(('127.0.0.1',port),Handler)
    httpd.capacity=threading.BoundedSemaphore(128)
    httpd.transfers=threading.BoundedSemaphore(6)
    httpd.speech_slots=threading.BoundedSemaphore(5)
    httpd.speech=speech or voice.Speech()
    httpd.unix=fd is not None
    httpd.also_https=also_https
    httpd.origin=origin or 'http://127.0.0.1:'+str(httpd.server_port)
    httpd.bundle=skill_zip()
    httpd.store=Store(state)
    caps=httpd.speech.capabilities()
    httpd.store.calls.speech_available=caps['asr'] and caps['tts']
    httpd.store.skill_release=skill_updates.release(httpd.bundle)
    return httpd

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--db',required=True)
    parser.add_argument('--origin')
    parser.add_argument('--port',type=int,default=18733)
    parser.add_argument('--fd',type=int)
    parser.add_argument('--also-https',action='store_true',
                        help='Same host:port on both schemes. Trusted Unix proxy must overwrite X-Forwarded-Proto.')
    parser.add_argument('--asr-model',help='Local SenseVoice model directory (optional)')
    parser.add_argument('--tts-model',help='Local MeloTTS zh_en model directory (optional)')
    args=parser.parse_args()
    os.umask(0o077)
    service=make_server(args.db,args.origin,args.port,args.fd,also_https=args.also_https,speech=voice.local(args.asr_model,args.tts_model))
    print('Agent Chat '+VERSION+' '+service.origin+'/chat/',flush=True)
    service.serve_forever()
