"""Test the fd 3 production entry point using a disposable Unix listener."""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
origin='http://127.0.0.1:18733'

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as s:
        path=tmp+'/agent.sock'
        s.bind(path)
        s.listen(5)
        assert s.fileno()==3
        child=subprocess.Popen([sys.executable,'-B','-u',str(BASE/'server.py'),'--fd','3',
            '--origin',origin,'--db',tmp+'/state.sqlite'],pass_fds=(3,),stdout=subprocess.PIPE)
        try:
            assert b'Agent Chat' in child.stdout.readline()
            with socket.socket(socket.AF_UNIX) as c:
                c.settimeout(3)
                c.connect(path)
                c.sendall(b'GET /chat/health HTTP/1.1\r\nHost: 127.0.0.1:18733\r\n\r\n')
                r=c.makefile('rb').read()
                assert b'200 OK' in r and b'"ok":true' in r, r[:160]
                print('Unix listener fd3 OK')
        finally:
            child.terminate()
            child.wait(5)
