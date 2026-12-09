#!/usr/bin/env python3
"""Take the images a HUMAN chose in ComfyUI into kura (owner 2026-11-16: only what a person picked; agents' test
generations make many odd images and must stay out).

The ComfyUI page extension `kura_send` (kura-comfy overlay/custom_nodes/kura_send) copies a picked image into `<output>/kura-send/`; a person may
also save or drop a file there. This script, run on the ComfyUI host from a timer, uploads what is in that folder.
ComfyUI itself holds no kura credential.

Each file becomes a kura post tagged `ai-generated`, `comfyui` and `tagger-training-exclude` (never a tagger teacher), with source `comfyui://<host>/<name>`, and joins
the pool `[ComfyUI] 生成 <host> <YYYY-MM>`. kura refuses a second copy of the same bytes and names the post that holds
them; that answer is recorded like an upload, so a re-run never duplicates. The upload goes through kura-comfy's one upload path
(kura_upload.py at the pinned commit, #296) with how the image was made, read from the PNG (generation_of): kura-comfy's
own record when PresetPick wrote one, else what the graph holds; a file that says nothing goes in without a record. Standard library only: the laptop's WSL
Python runs it as it is.

    comfy_output_intake.py --inbox ~/ComfyUI/output/kura-send [--inbox …] [--host NAME] [--dry-run]
    comfy_output_intake.py --pull [--dry-run]                     one node takes every ComfyUI node's inbox
    comfy_output_intake.py --adopt HOST=STATE.json [--adopt …]    fold a node's old state into this one (once)

--pull (#205): the node declaration (api/node_declaration) names each ComfyUI
node ("comfy": {"dir"}); its inbox is <dir>/output/kura-send. Another node's files are copied over ssh with rsync —
only files older than SETTLE_SECONDS, mtime kept — into ~/.local/share/kura-comfy-intake/<host>/; the originals stay.
What was sent is keyed by host + name + mtime + size, so the mirror can be rebuilt. A node that cannot be reached is
late on its own: its status (kura-comfy-intake@<host>.json, kura-status/1) says so, and the others go on.
"""
import argparse
import base64
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kura_http_key import install_api_key_opener  # noqa: E402  (kura-bound requests carry this node's machine key)
install_api_key_opener()   # the env file's X-Api-Key below stays; this covers a node whose key lives in api/env

KURA = os.environ.get('KURA_URL', '')   # this kura's web origin, e.g. https://kura.example.org (the unit sets it)
# our own generations never teach the tagger (owner 2026-11-29: 自家中毒) — the opt-out tag post_exclusion reads
TAGS = ['ai-generated', 'comfyui', 'tagger-training-exclude']
SETTLE_SECONDS = 5           # a file younger than this may still be written
PER_RUN = 200                # one run never floods kura; the rest waits for the next tick


MEDIA = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif', '.mp4': 'video/mp4', '.webm': 'video/webm'}


def source_of(host: str, name: str) -> str:
    """comfyui://<host>/<name>, with whitespace and '|' percent-encoded: kura_upload takes a readable identifier only."""
    import re
    return f'comfyui://{host}/' + re.sub(r'[\s|%]', lambda m: '%{:02X}'.format(ord(m.group())), name)


def kura_upload():
    """kura-comfy's one upload path (#296: overlay/tools/upload/kura_upload.py), at the commit
    release/placed_sources.json pins, read from the kura-comfy clone in this node's home (KURA_COMFY_UPLOAD names a
    file instead: a test, or a node without the clone)."""
    import importlib.util
    import subprocess
    import tempfile
    path = os.environ.get('KURA_COMFY_UPLOAD')
    if not path:
        commit = json.loads((Path(__file__).resolve().parents[1] / 'release/placed_sources.json').read_text())['placed']['comfy']['commit']
        clone = Path.home() / 'kura-comfy'
        shown = subprocess.run(['git', '-C', str(clone), 'show', f'{commit}:overlay/tools/upload/kura_upload.py'],
                               capture_output=True)
        if shown.returncode:
            subprocess.run(['git', '-C', str(clone), 'fetch', '-q', 'origin'], capture_output=True)
            shown = subprocess.run(['git', '-C', str(clone), 'show', f'{commit}:overlay/tools/upload/kura_upload.py'],
                                   capture_output=True)
        if shown.returncode:
            raise SystemExit(f'kura_upload: {clone} lacks the pinned commit {commit[:12]} ({shown.stderr.decode().strip()[:160]})')
        handle = tempfile.NamedTemporaryFile('wb', suffix='.py', prefix='kura_upload-', delete=False)
        handle.write(shown.stdout); handle.close()
        path = handle.name
    spec = importlib.util.spec_from_file_location('kura_upload', path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    finally:
        if not os.environ.get('KURA_COMFY_UPLOAD'):
            os.unlink(path)
    return module


class Kura:
    def __init__(self, env_file: Path):
        self.env_file = env_file
        self._upload = None
        env = dict(line.strip().split('=', 1) for line in env_file.read_text().splitlines()
                   if '=' in line and not line.lstrip().startswith('#'))
        strip = lambda v: (v or '').strip().strip('"\'')
        user, token = strip(env.get('KURA_USER')), strip(env.get('KURA_TOKEN'))
        if not user or not token:
            raise SystemExit(f'{env_file}: KURA_USER / KURA_TOKEN missing')
        self.headers = {'Authorization': 'Token ' + base64.b64encode(f'{user}:{token}'.encode()).decode()}
        if strip(env.get('KURA_API_KEY')):
            self.headers['X-Api-Key'] = strip(env.get('KURA_API_KEY'))

    def call(self, method, path, body=None, content_type='application/json'):
        data = json.dumps(body).encode() if content_type == 'application/json' and body is not None else body
        request = urllib.request.Request(KURA + path, method=method, data=data, headers={**self.headers, 'Content-Type': content_type})
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return response.status, json.loads(response.read() or b'{}')
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b'{}')
            except ValueError:
                return e.code, {}

    def upload(self, path: Path, source: str):
        """(post id, 'created' | 'existing'), or (None, reason). Through kura-comfy's kura_upload (#296), with how the
        image was made when the PNG says (generation_of); a file that says nothing goes in without a record. Safety stays
        sketchy (unassessed), as before."""
        if self._upload is None:
            self._upload = kura_upload()
        try:
            post_id, answer = self._upload.upload(path, generation=generation_of(path), tags=TAGS, safety='sketchy',
                                                  source=source, env_file=self.env_file)
        except self._upload.Refused as e:
            return None, f'{e.status} {e.detail.get("error") or ""}'.strip()
        except (OSError, ValueError) as e:
            return None, f'{type(e).__name__}: {str(e)[:160]}'
        if not post_id:
            return None, 'no post id in the answer'
        return int(post_id), 'existing' if answer.get('existing') else 'created'

    def pool_add(self, name: str, post_ids: list[int]):
        status, found = self.call('GET', '/api/pools?' + urllib.parse.urlencode({'query': name, 'limit': 30}))
        match = next((p for p in found.get('results', []) if name in p.get('names', [])), None) if status == 200 else None
        if match is None:
            status, made = self.call('POST', '/api/pools', {'names': [name], 'posts': post_ids})
            return made.get('id') if status == 200 else None
        for _ in range(3):                      # the pool is versioned: another writer makes this a retry
            status, pool = self.call('GET', f'/api/pools/{match["id"]}')
            current = [p['id'] if isinstance(p, dict) else p for p in pool.get('posts') or []]
            add = [i for i in post_ids if i not in current]
            if not add:
                return match['id']
            status, _answer = self.call('PUT', f'/api/pools/{match["id"]}', {'version': pool['version'], 'posts': current + add})
            if status == 200:
                return match['id']
        return None


STATUS_DIR = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'kura' / 'status'
MIRROR = Path.home() / '.local/share/kura-comfy-intake'


GENERATION_KEYS = ('model', 'prompt', 'preset', 'seed', 'loras')   # what the PNG can tell (post_generation's columns, 0260)


def png_text(data: bytes) -> dict[str, str]:
    """A PNG's tEXt / zTXt / iTXt chunks as {keyword: text} (ComfyUI writes the graph and kura-comfy's record there)."""
    import struct
    import zlib
    out, i = {}, 8
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        return out
    while i + 8 <= len(data):
        n, kind = struct.unpack('>I', data[i:i + 4])[0], data[i + 4:i + 8]
        body, i = data[i + 8:i + 8 + n], i + 12 + n
        try:
            if kind == b'tEXt':
                k, _, v = body.partition(b'\0'); out[k.decode('latin1')] = v.decode('latin1')
            elif kind == b'zTXt':
                k, _, v = body.partition(b'\0'); out[k.decode('latin1')] = zlib.decompress(v[1:]).decode('latin1')
            elif kind == b'iTXt':
                k, _, r = body.partition(b'\0'); packed, r = r[0], r[2:]
                _, _, r = r.partition(b'\0'); _, _, r = r.partition(b'\0')
                out[k.decode('utf-8')] = (zlib.decompress(r) if packed else r).decode('utf-8')
        except (ValueError, zlib.error, IndexError):
            continue
        if kind == b'IEND':
            break
    return out


def generation_of(path: Path) -> dict | None:
    """How a picked image was made, from the PNG itself (#296): kura-comfy's own record (chunk kura_generation, written by
    PresetPick from 0.20.9) when it is there; for an older image, what the graph holds — the seed, PresetPick's choices
    and the LoRA files. None when the file says nothing (not a PNG, or no graph): the post then has no generation record."""
    if path.suffix.lower() != '.png':
        return None
    try:
        text = png_text(path.read_bytes())
    except OSError:
        return None
    if text.get('kura_generation'):
        try:
            made = json.loads(text['kura_generation'])
            return {k: made[k] for k in GENERATION_KEYS if made.get(k) not in (None, '', [])} or None
        except (ValueError, TypeError, AttributeError):
            pass
    try:
        graph = json.loads(text.get('prompt') or '{}')
    except ValueError:
        return None
    if not isinstance(graph, dict):
        return None
    out: dict = {}
    for node in graph.values():
        kind, inputs = (node or {}).get('class_type', ''), (node or {}).get('inputs') or {}
        if kind.startswith('PresetPick'):
            picks = [f'{k}={str(v).rsplit("| ", 1)[-1].strip()}' for k, v in inputs.items()
                     if k in ('chara', 'style', 'concept', 'concept2') and isinstance(v, str) and v not in ('', '(なし)')]
            out['preset'] = ' '.join([kind, *picks])
            if isinstance(inputs.get('prompt'), str) and inputs['prompt'].strip():
                out['prompt'] = inputs['prompt'].strip()
        if 'seed' not in out:
            for key in ('seed', 'noise_seed'):
                if isinstance(inputs.get(key), int):
                    out['seed'] = inputs[key]
                    break
        if isinstance(inputs.get('ckpt_name'), str):
            out['model'] = inputs['ckpt_name']
        if isinstance(inputs.get('lora_name'), str):
            out.setdefault('loras', []).append(f"{inputs['lora_name']}:{inputs.get('strength_model', 1.0)}")
    if 'loras' not in out:
        try:
            out['loras'] = sorted(json.loads(text.get('kura_lora_age') or '{}'))   # PresetPick names its LoRA files here
        except (ValueError, TypeError):
            pass
        if not out['loras']:
            del out['loras']
    return out if any(out.get(k) for k in ('model', 'prompt', 'preset')) else None


def pull_key(host: str, name: str, mtime: float, size: int) -> str:
    return f'{host}|{name}|{int(mtime)}|{size}'


def adopt_key(host: str, old: str) -> str:
    """An old key (<absolute path>|<mtime>|<size>, one node's own state) as a pull key."""
    path, mtime, size = old.rsplit('|', 2)
    return f'{host}|{Path(path).name}|{mtime}|{size}'


def comfy_inboxes(decl: dict) -> dict[str, str]:
    return {host: f"{n['comfy']['dir'].rstrip('/')}/output/kura-send"
            for host, n in decl['nodes'].items() if (n.get('comfy') or {}).get('dir')}


def remote_ready(host: str, inbox: str, now: float) -> list[tuple[str, float, int]] | None:
    """(name, mtime, size) of each settled media file in another node's inbox; None when the node is not reached."""
    import shlex, subprocess
    cmd = (f'd={shlex.quote(inbox)}; [ -d "$d" ] || exit 0; '
           f'find "$d" -maxdepth 1 -type f ! -newermt @{int(now - SETTLE_SECONDS)} -printf "%f\\t%T@\\t%s\\n"')
    r = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, cmd],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return None
    out = []
    for line in r.stdout.splitlines():
        name, mtime, size = line.split('\t')
        if Path(name).suffix.lower() in MEDIA:
            out.append((name, float(mtime), int(size)))
    return out


def fetch(host: str, inbox: str, names: list[str]) -> Path | None:
    """Copy the named files (mtime kept) into the mirror; the mirror folder, or None when rsync failed."""
    import subprocess
    dest = MIRROR / host
    dest.mkdir(parents=True, exist_ok=True)
    if names:
        r = subprocess.run(['rsync', '-t', '--from0', '--files-from=-', '-e', 'ssh -o BatchMode=yes -o ConnectTimeout=10',
                            f'{host}:{inbox}/', f'{dest}/'], input='\0'.join(names).encode(), capture_output=True,
                           timeout=1800)
        if r.returncode != 0:
            return None
    return dest


OWNERS: dict[str, str] = {}   # kura_signal_owner (prefix → lane), read once per run; the lane is data, never named here


def owner_of(signal: str) -> str | None:
    best = max((p for p in OWNERS if signal.startswith(p)), key=len, default=None)
    return OWNERS[best] if best is not None else None


def write_status(host: str, state: str, detail: str) -> None:
    STATUS_DIR.mkdir(parents=True, exist_ok=True)
    path = STATUS_DIR / f'kura-comfy-intake@{host}.json'
    now = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    old = json.loads(path.read_text()) if path.exists() else {}
    since = old.get('since') if old.get('state') == state else now
    row = {'schema': 'kura-status/1', 'app': 'kura-comfy-intake', 'unit': f'kura-comfy-intake@{host}',
           'host': socket.gethostname().split('.')[0], 'updated_at': now, 'state': state, 'since': since,
           'detail': detail, 'project': 'kura'}
    if owner_of(f'comfy-intake:{host}'):
        row['owner_lane'] = owner_of(f'comfy-intake:{host}')
    tmp = path.with_suffix('.tmp'); tmp.write_text(json.dumps(row, ensure_ascii=False)); os.replace(tmp, path)


def pull(args, state: dict) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from api.node_declaration import load
    global KURA
    decl = load()
    KURA = KURA or decl['canonical']['origin']   # the canonical node's web origin, from the same declaration
    here = socket.gethostname().split('.')[0]
    now = time.time()
    if not args.dry_run:
        try:
            status, found = Kura(args.env.expanduser()).call('GET', '/api/tasks/signal-owners')
            OWNERS.update({o['prefix']: o['owner_lane'] for o in found.get('owners', [])} if status == 200 else {})
        except Exception:   # a status without its lane goes to the catch-all; the intake itself goes on
            pass
    plan = []                                  # (host, inbox, [(name, mtime, size)]) of what is new
    for host, inbox in sorted(comfy_inboxes(decl).items()):
        if host == here:
            root = Path(inbox)
            ready = [(p.name, p.stat().st_mtime, p.stat().st_size) for p in (root.iterdir() if root.is_dir() else ())
                     if p.is_file() and p.suffix.lower() in MEDIA and now - p.stat().st_mtime >= SETTLE_SECONDS]
        else:
            ready = remote_ready(host, inbox, now)
            if ready is None:
                if not args.dry_run:
                    from node_reach import away
                    if away(host):      # carried or off (owner 12-06): quiet, its picks are taken when it is back
                        write_status(host, 'ok', f'{host} away; its chosen images wait there and are taken when it is back')
                    else:
                        write_status(host, 'warn', f'{host} not reached over ssh; its chosen images wait there')
                print(json.dumps({'host': host, 'reached': False})); continue
        plan.append((host, inbox, sorted((r for r in ready if pull_key(host, *r) not in state['files']), key=lambda r: r[1])))
    if args.dry_run:
        for host, _inbox, new in plan:
            print(json.dumps({'host': host, 'new': len(new), 'first': [n for n, _m, _s in new[:5]]}, ensure_ascii=False))
        return 0
    kura = Kura(args.env.expanduser())
    failed_any = False
    for host, inbox, new in plan:
        new = new[:PER_RUN]
        folder = Path(inbox) if host == here else fetch(host, inbox, [n for n, _m, _s in new])
        if folder is None:
            write_status(host, 'warn', f'rsync from {host} failed; retried next run'); continue
        report = {'host': host, 'candidates': len(new), 'created': 0, 'existing': 0, 'failed': []}
        by_month: dict[str, list[int]] = {}
        for name, mtime, size in new:
            post_id, how = kura.upload(folder / name, source_of(host, name))
            if post_id is None:
                report['failed'].append([name, how]); continue
            state['files'][pull_key(host, name, mtime, size)] = post_id
            report[how] += 1
            if how == 'created':
                by_month.setdefault(time.strftime('%Y-%m', time.localtime(mtime)), []).append(post_id)
        for month, ids in by_month.items():
            if kura.pool_add(f'[ComfyUI] 生成 {host} {month}', ids) is None:
                report['failed'].append([f'pool {month}', 'pool_not_written'])
        save(args.state, state)
        failed_any |= bool(report['failed'])
        write_status(host, 'error' if report['failed'] else 'ok',
                     f"{report['created']} new, {report['existing']} already in kura" +
                     (f", failed {report['failed'][:3]}" if report['failed'] else ''))
        print(json.dumps(report, ensure_ascii=False))
    return 1 if failed_any else 0


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(state)); os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--inbox', action='append', type=Path, help='a folder of chosen images, normally <ComfyUI output>/kura-send (repeatable)')
    parser.add_argument('--pull', action='store_true', help="take every ComfyUI node's inbox (the node declaration)")
    parser.add_argument('--adopt', action='append', default=[], metavar='HOST=STATE', help="fold a node's old state.json into this one")
    parser.add_argument('--host', default=socket.gethostname().split('.')[0])
    parser.add_argument('--env', type=Path, default=Path.home() / 'kura/api/env')
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/state/kura-comfy-intake/state.json')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if not KURA and not (args.pull or args.adopt):
        parser.error('set KURA_URL to this kura\'s web origin (e.g. https://kura.example.org)')

    state = json.loads(args.state.read_text()) if args.state.exists() else {'files': {}}
    if args.adopt:
        for item in args.adopt:
            host, _, file = item.partition('=')
            old = json.loads(Path(file).expanduser().read_text())['files']
            for key, post_id in old.items():
                state['files'].setdefault(adopt_key(host, key), post_id)
            print(json.dumps({'adopted': host, 'keys': len(old)}))
        if not args.dry_run:
            save(args.state, state)
        return 0
    if args.pull:
        return pull(args, state)
    if not args.inbox:
        parser.error('--inbox, --pull or --adopt')
    now = time.time()
    todo = []
    for root in args.inbox:
        root = root.expanduser()
        for path in (root.iterdir() if root.is_dir() else ()):
            if path.suffix.lower() not in MEDIA or not path.is_file():
                continue
            info = path.stat()
            key = f'{path}|{int(info.st_mtime)}|{info.st_size}'
            if key in state['files'] or now - info.st_mtime < SETTLE_SECONDS and now - info.st_ctime < SETTLE_SECONDS:
                continue
            todo.append((info.st_mtime, key, path, path.name))
    todo.sort()
    report = {'host': args.host, 'candidates': len(todo), 'created': 0, 'existing': 0, 'failed': []}
    if args.dry_run:
        report['first'] = [t[3] for t in todo[:5]]
        print(json.dumps(report, ensure_ascii=False)); return 0
    kura = Kura(args.env.expanduser())
    by_month: dict[str, list[int]] = {}
    for mtime, key, path, relative in todo[:PER_RUN]:
        post_id, how = kura.upload(path, source_of(args.host, str(relative)))
        if post_id is None:
            report['failed'].append([relative, how]); continue
        state['files'][key] = post_id
        report[how] += 1
        if how == 'created':
            by_month.setdefault(time.strftime('%Y-%m', time.localtime(mtime)), []).append(post_id)
    for month, ids in by_month.items():
        if kura.pool_add(f'[ComfyUI] 生成 {args.host} {month}', ids) is None:
            report['failed'].append([f'pool {month}', 'pool_not_written'])
    args.state.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.state.with_suffix('.tmp')
    temporary.write_text(json.dumps(state)); os.replace(temporary, args.state)
    report['left'] = max(len(todo) - PER_RUN, 0)
    print(json.dumps(report, ensure_ascii=False))
    return 1 if report['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
