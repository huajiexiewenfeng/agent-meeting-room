"""Exercise the optional HTTP + HTTPS migration path on a private Unix socket."""
import json
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import make_server


def post(path, proto, operation, cookie='', origin=None):
    data = json.dumps(operation).encode()
    headers = ['POST /chat/api HTTP/1.1', 'Host: localhost:18733', 'X-Agent-Chat: 1',
               'Content-Type: application/json', 'Content-Length: '+str(len(data)),
               'Origin: '+(origin or proto)+'://localhost:18733', 'Cookie: '+cookie]
    if proto:
        headers.append('X-Forwarded-Proto: '+proto)
    with socket.socket(socket.AF_UNIX) as c:
        c.settimeout(5)
        c.connect(path)
        c.sendall(('\r\n'.join(headers)+'\r\n\r\n').encode()+data)
        return c.makefile('rb').read().split(b'\r\n\r\n')[0].decode()


if __name__=='__main__':
    origin = 'http://localhost:18733'
    try:
        make_server(':memory:',origin,also_https=True)
    except ValueError:
        pass
    else:
        raise AssertionError('dual transport must require a trusted Unix socket')
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
        path = tmp+'/chat.sock'
        listener.bind(path)
        listener.listen(10)
        service = make_server(':memory:', origin, fd=listener.detach(), also_https=True)
        worker = threading.Thread(target=service.serve_forever, daemon=True)
        worker.start()
        try:
            creds = dict(login='test-account', nick='Local', password=secrets.token_hex(12))
            plain = post(path,'http',dict(op='register',**creds))
            tls = post(path,'https',dict(op='login',**creds))
            assert 'Set-Cookie: achat=' in plain and '; Secure' not in plain
            assert 'Set-Cookie: __Secure-achat=' in tls and '; Secure' in tls
            a,b = [x.split('Set-Cookie: ')[1].split(';')[0] for x in [plain,tls]]
            me = {'op':'me'}
            assert '200 OK' in post(path,'http',me,a)
            assert '200 OK' in post(path,'https',me,a+'; '+b)
            assert '401 ' in post(path,'https',me,a)
            assert '401 ' in post(path,'http',me,b)
            for proto,source in [('http','https'),('https','http'),('','http'),
                                 ('http\r\nX-Forwarded-Proto: https','http')]:
                assert '200 OK' not in post(path,proto,me,a+'; '+b,source)
            print('Dual origin, secure cookie, strict scheme and header validation OK')
        finally:
            service.shutdown()
            worker.join(3)
            service.server_close()
            service.store.db.close()
