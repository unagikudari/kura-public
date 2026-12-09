"""scripts/comfy_output_intake.py against a stub kura: what a person put in the inbox is uploaded once, a copy kura
already holds is recorded without a second post, and the month's pool is made and then extended."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/comfy_output_intake.py'


def _png(**text):
    import struct, zlib
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    for k, v in text.items():
        out += chunk(b"tEXt", k.encode() + b"\0" + v.encode("latin1"))
    return out + chunk(b"IEND", b"")


class Stub(BaseHTTPRequestHandler):
    world = None

    def _answer(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def do_GET(self):
        w = self.world
        if self.path.startswith('/api/pools?'):
            return self._answer(200, {'results': [{'id': i, 'names': [p['name']]} for i, p in w['pools'].items()]})
        pool = w['pools'][int(self.path.rsplit('/', 1)[1])]
        self._answer(200, {'version': pool['version'], 'posts': [{'id': i} for i in pool['posts']]})

    def do_POST(self):
        w = self.world
        raw = self.rfile.read(int(self.headers['Content-Length']))
        if self.path == '/api/upload':        # the stand-in kura_upload below sends the bytes; Kura refuses a second copy
            content = json.loads(raw)['bytes'].encode('latin1')
            if content in w['posts']:
                return self._answer(409, {'post_id': w['posts'][content]})
            w['posts'][content] = 100 + len(w['posts'])
            return self._answer(200, {'post_id': w['posts'][content]})
        assert self.headers['Authorization'].startswith('Token ')
        body = json.loads(raw); w['pools'][7 + len(w['pools'])] = {'name': body['names'][0], 'version': 1, 'posts': body['posts']}
        self._answer(200, {'id': 6 + len(w['pools'])})

    def do_PUT(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        pool = self.world['pools'][int(self.path.rsplit('/', 1)[1])]
        assert body['version'] == pool['version']
        pool['posts'], pool['version'] = body['posts'], pool['version'] + 1
        self._answer(200, {})

    def log_message(self, *a):
        pass


# kura-comfy's kura_upload (#296) is not in this repository: a stand-in with its interface records each call and sends
# the bytes to the stub, which answers like Kura (a new post, or the post that already holds the bytes)
UPLOAD = """
import json, os, urllib.request, urllib.error
from pathlib import Path
class Refused(Exception):
    def ___init__(self, status, detail):
        super().___init__(status); self.status, self.detail = status, detail
def upload(path, *, generation, tags=('ai-generated',), pool='', safety='unsafe', source='', env_file=None):
    with open(os.environ['UPLOAD_LOG'], 'a') as f:
        f.write(json.dumps({'name': Path(path).name, 'generation': generation, 'tags': list(tags), 'pool': pool,
                            'safety': safety, 'source': source, 'env_file': str(env_file)}) + '\\n')
    body = json.dumps({'bytes': Path(path).read_bytes().decode('latin1')}).encode()
    try:
        r = urllib.request.urlopen(urllib.request.Request(os.environ['KURA_URL'] + '/api/upload', body, method='POST'))
        return json.loads(r.read())['post_id'], {}
    except urllib.error.HTTPError as e:
        if e.code == 409:
            return json.loads(e.read())['post_id'], {'existing': True}
        raise Refused(e.code, {})
"""


def uploads(tmp_path):
    log = tmp_path / 'uploads.jsonl'
    return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []


def run(tmp_path, port, *extra):
    (tmp_path / 'kura_upload.py').write_text(UPLOAD)
    done = subprocess.run([sys.executable, str(SCRIPT), '--inbox', str(tmp_path / 'kura-send'), '--host', 'testhost', '--env', str(tmp_path / 'env'),
                           '--state', str(tmp_path / 'state.json'), *extra], capture_output=True, text=True,
                          env={**os.environ, 'KURA_URL': f'http://127.0.0.1:{port}', 'KURA_COMFY_UPLOAD': str(tmp_path / 'kura_upload.py'),
                               'UPLOAD_LOG': str(tmp_path / 'uploads.jsonl')})
    assert done.returncode == 0 or done.stdout, done.stderr
    return done.returncode, json.loads(done.stdout)


def test_chosen_images_are_uploaded_once_and_pooled(tmp_path):
    world = Stub.world = {'posts': {}, 'pools': {}}
    server = ThreadingHTTPServer(('127.0.0.1', 0), Stub); threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        (tmp_path / 'env').write_text('KURA_USER=u\nKURA_TOKEN="t"\n')
        inbox = tmp_path / 'kura-send'; inbox.mkdir()
        for name, data in (('a.png', b'AAA'), ('b.png', b'BBB'), ('notes.txt', b'no')):
            (inbox / name).write_bytes(data); os.utime(inbox / name, (1_700_000_000, 1_700_000_000))
        assert run(tmp_path, port, '--dry-run') == (0, {'host': 'testhost', 'candidates': 2, 'created': 0, 'existing': 0, 'failed': [], 'first': ['a.png', 'b.png']})
        assert not world['posts']
        code, report = run(tmp_path, port)
        assert (code, report['created'], report['existing'], report['failed']) == (0, 2, 0, [])
        first = uploads(tmp_path)[0]
        assert first == {'name': 'a.png', 'generation': None, 'tags': ['ai-generated', 'comfyui', 'tagger-training-exclude'],
                         'pool': '', 'safety': 'sketchy', 'source': 'comfyui://testhost/a.png', 'env_file': str(tmp_path / 'env')}
        (pool,) = world['pools'].values()
        assert pool['name'] == '[ComfyUI] 生成 testhost 2023-11' and pool['posts'] == [100, 101]
        # a second run sends nothing; a new pick joins the same pool; the same bytes under another name make no post
        assert run(tmp_path, port)[1]['candidates'] == 0
        graph = {'1': {'class_type': 'PresetPick_anima', 'inputs': {'chara': 'Es | es', 'seed': 9}}}
        for name, data in (('c.png', _png(prompt=json.dumps(graph))), ('a-copy.png', b'AAA')):
            (inbox / name).write_bytes(data); os.utime(inbox / name, (1_700_000_100, 1_700_000_100))
        code, report = run(tmp_path, port)
        assert (code, report['created'], report['existing']) == (0, 1, 1)
        assert len(world['posts']) == 3 and pool['posts'] == [100, 101, 102]
        # how c.png was made goes with it (#296); a file that says nothing goes without
        made = {u['name']: u['generation'] for u in uploads(tmp_path)}
        assert made['c.png'] == {'preset': 'PresetPick_anima chara=es', 'seed': 9} and made['a-copy.png'] is None
    finally:
        server.shutdown()
