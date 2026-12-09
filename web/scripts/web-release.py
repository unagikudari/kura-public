#!/usr/bin/env python3
"""Prepare an immutable web release, warm it, then switch only Kura's ingress: its Serve routes,
or the upstream of a user-run nginx edge (HTTP/2 + HTTP/3) when the origin is not on Serve."""
import argparse,fcntl,hashlib,json,os,re,shutil,stat,subprocess,tempfile,time,urllib.error,urllib.request
from pathlib import Path
from urllib.parse import urlsplit
PORTS=(3002,3003)
PATHS=('/', '/api', '/data/')
EXTENSION_PAGES={
    'lora': '/lora',
}
EDGE=Path.home()/'.local/share/kura-edge'
UPSTREAM=re.compile(r'upstream kura_web \{ server 127\.0\.0\.1:(\d+); \}\n')
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**k):return None
HTTP=urllib.request.build_opener(NoRedirect)
def command(*args):return subprocess.check_output(args,text=True,stderr=subprocess.PIPE)
def validate_node(node):
    """Reject runtimes predating the November 2026 Node security releases (PSIRT kura #77)."""
    node=Path(node)
    if not node.is_absolute() or not node.is_file():raise ValueError('Absolute Node runtime required')
    version=subprocess.check_output([str(node),'--version'],text=True,stderr=subprocess.PIPE,timeout=10).strip()
    match=re.fullmatch(r'v(\d+)\.(\d+)\.(\d+)',version)
    minimum={22:(22,23,5),24:(24,22,3),26:(26,13,1)}
    parsed=tuple(map(int,match.groups())) if match else ()
    if not parsed or parsed[0] not in minimum or parsed<minimum[parsed[0]]:
        raise ValueError(f'Unsupported or insecure Node runtime: {version}; require 22.23.5+, 24.22.3+, or 26.13.1+ in those release lines')
    return version
def validate_probe_env(source):
    """Check metadata only; the authenticated probe still verifies the credentials."""
    path=source/'web/.env.server'
    try:info=path.lstat()
    except OSError:
        raise ValueError('Private probe environment file is missing or inaccessible') from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
            or stat.S_IMODE(info.st_mode)!=0o600 or not 0<info.st_size<=65536):
        raise ValueError('Private probe environment must be an owned regular 0600 file of 1–65536 bytes, not a symlink')
def read(path):return json.loads(path.read_text())
def atomic(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.pending-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as out:os.fchmod(out.fileno(),0o600);json.dump(value,out);out.flush();os.fsync(out.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)
def response(url):
    try:r=HTTP.open(url,timeout=5)
    except urllib.error.HTTPError as e:r=e
    with r:return r.status,r.read(1024*1024)

def verify_extension_pages(web_origin):
    status, body = response('http://127.0.0.1:8001/api/info')
    if status != 200:
        raise ValueError('Cannot determine installed Kura extensions')
    extensions = json.loads(body).get('extensions')
    if not isinstance(extensions, dict):
        raise ValueError('Invalid installed Kura extension inventory')
    missing = [
        path for name, path in EXTENSION_PAGES.items()
        if name in extensions and response(web_origin + path)[0] != 303
    ]
    if missing:
        raise ValueError(
            'Web release is missing installed extension routes: '
            + ', '.join(missing) + '. Compose the pinned extensions and rebuild.'
        )
def routes(config,origin):
    host=urlsplit(origin).netloc
    handlers=config.get('Web',{}).get(host,{}).get('Handlers',{})
    root=handlers.get('/',{}).get('Proxy','').rstrip('/')
    if root not in [f'http://127.0.0.1:{p}' for p in (3000,*PORTS)]:raise ValueError('Unknown web ingress')
    selected={}
    for path,handler in handlers.items():
        if path=='/' or any(path==p or path.startswith(p+'/') for p in ('/api','/data','/m')):
            expected=root+('' if path=='/' else path)
            if handler.get('Proxy','').rstrip('/')!=expected.rstrip('/'):raise ValueError('Ingress bypasses private web boundary')
            selected[path]=handler['Proxy']
    if any(path not in selected for path in PATHS):raise ValueError('Expected Kura routes missing')
    return selected
def set_route(origin,path,target):
    command('tailscale','serve','--bg','--yes',f'--https={urlsplit(origin).port or 443}',f'--set-path={path}',target)
def config():return json.loads(command('tailscale','serve','status','--json'))
def ingress(origin,edge):
    """'serve' when Tailscale Serve owns the origin, else 'edge' when an nginx edge is set up."""
    on_serve=bool(config().get('Web',{}).get(urlsplit(origin).netloc))
    on_edge=(edge/'upstream.conf').is_file()
    if on_serve and on_edge:raise ValueError('Both Serve and the nginx edge claim this origin; remove one')
    if not on_serve and not on_edge:raise ValueError('Unknown web ingress')
    return 'serve' if on_serve else 'edge'
def edge_port(edge):
    m=UPSTREAM.fullmatch((edge/'upstream.conf').read_text())
    if not m or int(m[1]) not in (3000,*PORTS):raise ValueError('Unknown web ingress')
    return int(m[1])
def set_edge(edge,port):
    fd,name=tempfile.mkstemp(prefix='.pending-',dir=edge)
    try:
        with os.fdopen(fd,'w') as out:out.write(f'upstream kura_web {{ server 127.0.0.1:{port}; }}\n')
        os.replace(name,edge/'upstream.conf')
    finally:
        if os.path.exists(name):os.unlink(name)
    nginx=(shutil.which('nginx') or '/usr/sbin/nginx','-p',str(edge),'-c',str(edge/'nginx.conf'))
    command(*nginx,'-t');command(*nginx,'-s','reload')
def settled(probe,origin,timeout=5):
    # nginx -s reload only signals the master; its new workers take over shortly after.
    deadline=time.monotonic()+timeout
    while True:
        try:return probe(origin)
        except (OSError,ValueError):
            if time.monotonic()>deadline:raise
            time.sleep(.2)
def serving(origin,port):
    """The origin answers with the release on this loopback port. A reload nginx refuses
    leaves the old configuration running, so upstream.conf alone does not say this."""
    version=lambda base:json.loads(response(base+'/_app/version.json')[1])['version']
    if version(origin)!=version(f'http://127.0.0.1:{port}'):raise ValueError('Edge does not serve the expected release')
def point_back(origin,edge,port):
    set_edge(edge,port)
    try:settled(lambda base:serving(base,port),origin)
    except BaseException as e:raise RuntimeError('Ingress rollback requires inspection') from e
def switch_edge(origin,port,probe,edge):
    before=edge_port(edge)
    try:
        set_edge(edge,port)
        settled(probe,origin)
    except BaseException:
        point_back(origin,edge,before)
        raise
    return {'/':f'http://127.0.0.1:{before}'}
def current_port(origin,edge):
    if ingress(origin,edge)=='edge':
        # The slot that is not current gets stopped next: it must not be the one live.
        port=edge_port(edge);serving(origin,port);return port
    return urlsplit(routes(config(),origin)['/']).port
def restore(origin,before,edge):
    if ingress(origin,edge)=='edge':point_back(origin,edge,urlsplit(before['/']).port)
    else:
        for path,target in before.items():set_route(origin,path,target)
def switch(origin,port,probe,edge=EDGE):
    if ingress(origin,edge)=='edge':return switch_edge(origin,port,probe,edge)
    before=routes(config(),origin)
    try:
        for path in before:set_route(origin,path,f'http://127.0.0.1:{port}'+('' if path=='/' else path))
        after=routes(config(),origin)
        if any(urlsplit(v).port!=port for v in after.values()):raise ValueError('Ingress switch did not settle')
        probe(origin)
    except BaseException:
        # Keep both processes alive even if a route or rollback fails. Never
        # strand Serve pointing at a stopped candidate, or reset other services.
        for path,target in before.items():set_route(origin,path,target)
        if routes(config(),origin)!=before:raise RuntimeError('Ingress rollback requires inspection')
        raise
    return before

def prepare(source,root,node):
    validate_node(node)
    build=source/'web/build';version=read(build/'client/_app/version.json')['version']
    if not re.fullmatch('[A-Za-z0-9_.-]{1,80}',version):raise ValueError('Invalid build version')
    commit=command('git','-C',str(source),'rev-parse','--short=12','HEAD').strip()
    metadata=(source/'web/src/lib/build_info.ts').read_text()
    info=json.loads(metadata.split('export const BUILD_INFO = ',1)[1].split(' as const;',1)[0])
    if not commit.startswith(info['commit']) or info.get('dirty') or command('git','-C',str(source),'status','--porcelain','--untracked-files=no').strip():
        raise ValueError('Build must match a clean committed checkout')
    name=f'{commit}-{version}'
    release=root/'releases'/name
    if release.exists():raise ValueError('Release already exists; never overwrite live artifacts')
    release.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.preparing-',dir=release.parent))
    try:
        shutil.copytree(build,stage/'build')
        (stage/'package.json').write_text('{"type":"module"}\n')
        immutable=Path('build/client/_app/immutable')
        assets=[str(p.relative_to(stage)) for p in (stage/immutable).rglob('*') if p.is_file()]
        # Only each release's own inventory, not its inherited files, is copied.
        # This bounds retained chunks to the three preceding release generations.
        active=read(root/'active.json').get('release') if (root/'active.json').exists() else None
        old=[]
        for previous in release.parent.iterdir():
            if previous.is_dir() and (previous/'release.json').is_file():
                record=read(previous/'release.json')
                if record.get('activated') or str(previous)==active:old.append(previous)
        old=sorted(old,key=lambda p:read(p/'release.json')['created_at'],reverse=True)[:3]
        for previous in old:
            for item in read(previous/'release.json')['assets']:
                rel=Path(item)
                if not rel.is_relative_to(immutable) or '..' in rel.parts:raise ValueError('Invalid retained asset path')
                src=previous/rel;dst=stage/rel
                if dst.exists():
                    if hashlib.sha256(src.read_bytes()).digest()!=hashlib.sha256(dst.read_bytes()).digest():raise ValueError('Immutable asset collision')
                else:dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)
        manifest={'name':name,'commit':commit,'build_version':version,'node':str(node),'assets':assets,'created_at':time.time()}
        atomic(stage/'release.json',manifest);stage.rename(release)
        return release,manifest
    except BaseException:shutil.rmtree(stage,ignore_errors=True);raise

def warm(port,version,timeout=30):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            if response(f'http://127.0.0.1:{port}/login')[0]==200 and json.loads(response(f'http://127.0.0.1:{port}/_app/version.json')[1])['version']==version:
                if response(f'http://127.0.0.1:{port}/api/posts?limit=1')[0]!=401:raise ValueError('Candidate leaked anonymous library access')
                return
        except (OSError,ValueError):pass
        time.sleep(.2)
    raise RuntimeError('Candidate did not become ready; ingress unchanged')
def authenticated_probe(port,source,node):
    # Native Node reads the same private env file as systemd. Only the path is
    # in argv; the key and response body are never emitted or persisted.
    code="const r=await fetch('http://127.0.0.1:"+str(port)+"/api/posts?limit=1',{headers:{'x-api-key':process.env.KURA_API_KEY},signal:AbortSignal.timeout(5000)});await r.arrayBuffer();if(r.status!==200)process.exit(1);"
    env={k:v for k,v in os.environ.items() if k!='KURA_API_KEY'}
    subprocess.run([str(node),'--env-file='+str(source/'web/.env.server'),'--input-type=module','-e',code],
                   env=env,capture_output=True,timeout=10,check=True)
def live_probe(origin,version):
    if response(origin+'/')[0]!=303 or response(origin+'/api/posts?limit=1')[0]!=401 or response(origin+'/data/nonexistent.jpg')[0]!=401:raise ValueError('Private ingress check failed')
    if json.loads(response(origin+'/_app/version.json')[1])['version']!=version:raise ValueError('Public version differs')
def activate(source,root,release,manifest,origin,edge=EDGE):
    validate_node(manifest['node'])
    state=root/'active.json';old=read(state) if state.exists() else None
    active_port=current_port(origin,edge)
    if old and old['port']!=active_port:raise ValueError('Receipt and ingress differ')
    port=PORTS[1] if active_port==PORTS[0] else PORTS[0]
    # Do not terminate uploads/streams on a previous generation just to reuse a
    # slot. The operator can deploy after it drains, retaining the active release.
    if command('ss','-Htn','state','established',f'( sport = :{port} )').strip():raise RuntimeError('Inactive slot still has live connections')
    for record in (root/'releases').glob('*/release.json'):
        value=read(record)
        if value.get('port')==port:command('systemctl','--user','stop',f"kura-web-release@{value['name']}.service")
    if command('ss','-Hltn',f'( sport = :{port} )').strip():raise RuntimeError('Inactive slot listener is not available')
    manifest={**manifest,'port':port,'origin':origin}
    atomic(release/'release.json',manifest)
    envdir=Path.home()/'.config/kura-web-releases';envdir.mkdir(mode=0o700,parents=True,exist_ok=True)
    envfile=envdir/(manifest['name']+'.env')
    values={'NODE_BINARY':manifest['node'],'PORT':str(port),'HOST':'127.0.0.1','NODE_ENV':'production','ORIGIN':origin,
            'INTERNAL_API_URL':'http://127.0.0.1:8001','THUMB_API_URL':'http://127.0.0.1:8002','MACHINE_API_URL':'http://127.0.0.1:8003','BODY_SIZE_LIMIT':'2149580800'}
    with envfile.open('x') as out:os.fchmod(out.fileno(),0o600);out.write(''.join(k+'='+json.dumps(v)+'\n' for k,v in values.items()))
    unit=f"kura-web-release@{manifest['name']}.service"
    command('systemctl','--user','start',unit)
    warm(port,manifest['build_version'])
    authenticated_probe(port,source,manifest['node'])
    verify_extension_pages(f'http://127.0.0.1:{port}')
    command('systemctl','--user','enable',unit)
    before=switch(origin,port,lambda base:live_probe(base,manifest['build_version']),edge)
    receipt={'format':'kura-web-release-v1','port':port,'release':str(release),'unit':unit,'commit':manifest['commit'],
             'build_version':manifest['build_version'],'switched_at':time.time(),'previous_routes':before,'previous':old}
    # Do not recursively accumulate historical receipts in the active pointer.
    if receipt['previous']:receipt['previous']={k:v for k,v in receipt['previous'].items() if k not in ('previous','previous_routes')}
    try:atomic(state,receipt)
    except BaseException:
        restore(origin,before,edge)
        raise
    atomic(release/'release.json',{**manifest,'activated':True})
    if old:command('systemctl','--user','disable',old['unit']) # keep in-flight requests alive
    print(json.dumps({k:receipt[k] for k in ('port','unit','commit','build_version')}))
def built_origin(source):
    """The origin is fixed at build time (paths.origin); adapter-node 6.0.2+ ignores ORIGIN at start when the build has one (it logs so)."""
    for line in (source/'web/build/adapter-node.js').read_text().splitlines():
        if line.startswith('export const origin = '):
            value=line.split('=',1)[1].strip().rstrip(';')
            return None if value=='undefined' else json.loads(value)
    raise ValueError('build/adapter-node.js declares no origin')
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,required=True);p.add_argument('--origin',required=True)
    p.add_argument('--root',type=Path,default=Path.home()/'.local/share/kura-web');p.add_argument('--edge',type=Path,default=EDGE)
    p.add_argument('--node',type=Path,default=Path(shutil.which('node') or ''))
    a=p.parse_args()
    validate_node(a.node)
    origin=urlsplit(a.origin)
    if origin.scheme!='https' or not origin.hostname or origin.path or origin.username:raise ValueError('HTTPS origin required')
    if built_origin(a.source)!=a.origin.rstrip('/'):
        raise ValueError(f'the build is for origin {built_origin(a.source)!r}, not {a.origin!r}: run ORIGIN={a.origin.rstrip("/")} npm run build')
    validate_probe_env(a.source)
    a.root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (a.root/'deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        release,manifest=prepare(a.source,a.root,a.node)
        activate(a.source,a.root,release,manifest,a.origin,a.edge)
if __name__=='__main__':main()
