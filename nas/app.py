#!/usr/bin/env python3
import json, os, re, sqlite3, threading, time, uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from providers import ProviderError, list_share, get_direct

DATA_DIR = os.environ.get('DATA_DIR', '/data')
DOWNLOAD_DIR = os.environ.get('DOWNLOAD_DIR', '/downloads')
PORT = int(os.environ.get('PORT', '8080'))
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(DOWNLOAD_DIR, exist_ok=True)
DB = os.path.join(DATA_DIR, 'gezi-nas.sqlite3')

SCHEMA = '''CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL, url TEXT NOT NULL,
 path TEXT NOT NULL, size INTEGER DEFAULT 0, done INTEGER DEFAULT 0, status TEXT NOT NULL,
 error TEXT DEFAULT '', request_headers TEXT DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL
);'''
CONFIG_FILE = os.path.join(DATA_DIR, 'config.json')
DEFAULT_CREDENTIALS = {
    'quark': {'cookie': ''}, 'uc': {'cookie': ''},
    'aliyun': {'refresh_token': '', 'access_token': '', 'device_id': '', 'device_private_key': ''},
    'xunlei': {'pan_token': '', 'captcha_token': '', 'device_id': ''}}
DEFAULT_CONFIG = {'max_concurrent': 1, 'download_dir': DOWNLOAD_DIR, 'providers': {
    'quark': {'enabled': True}, 'uc': {'enabled': True},
    'aliyun': {'enabled': True}, 'xunlei': {'enabled': True}}, 'credentials': DEFAULT_CREDENTIALS}

def merge_config(value):
    result = json.loads(json.dumps(DEFAULT_CONFIG))
    if not isinstance(value, dict): return result
    for key in ('max_concurrent', 'download_dir'):
        if key in value: result[key] = value[key]
    if isinstance(value.get('providers'), dict):
        for provider, fields in value['providers'].items():
            if provider in result['providers'] and isinstance(fields, dict): result['providers'][provider].update(fields)
    if isinstance(value.get('credentials'), dict):
        for provider, fields in value['credentials'].items():
            if provider in result['credentials'] and isinstance(fields, dict): result['credentials'][provider].update(fields)
    return result

def load_config():
    try:
        with open(CONFIG_FILE, encoding='utf-8') as f: return merge_config(json.load(f))
    except (OSError, ValueError):
        return merge_config({})

def save_config(value):
    tmp = CONFIG_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(value, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_FILE)

def mask_secret(value):
    value = str(value or '')
    return ('*' * max(0, len(value) - 4) + value[-4:]) if value else ''

def public_config():
    value = dict(CONFIG)
    value['credentials'] = {provider: {key: mask_secret(item) for key, item in fields.items()}
                            for provider, fields in CONFIG.get('credentials', {}).items()}
    return value

CONFIG = load_config()

def db():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute(SCHEMA); c.commit()
    try: c.execute("ALTER TABLE tasks ADD COLUMN request_headers TEXT DEFAULT '{}'" ); c.commit()
    except sqlite3.OperationalError: pass
    return c

def safe_name(name):
    name = Path(str(name or '')).name
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', name).strip('. ')
    return name[:180] or 'download.bin'

def provider_for(url):
    u = url.lower()
    if 'quark.cn' in u: return 'quark'
    if 'drive.uc.cn' in u or 'uc.cn' in u: return 'uc'
    if 'aliyundrive.com' in u or 'alipan.com' in u: return 'aliyun'
    if 'xunlei.com' in u: return 'xunlei'
    return 'direct'

SHARE_ID_PATTERNS = {
    'quark': re.compile(r'/s/([A-Za-z0-9]{8,24})'),
    'uc': re.compile(r'/s/([A-Za-z0-9]{8,24})'),
    'aliyun': re.compile(r'/s/([A-Za-z0-9]{8,16})'),
    'xunlei': re.compile(r'/s/([A-Za-z0-9]{16,40})'),
}
PASSCODE_QUERY = re.compile(r'(?:[?&]|\b)pwd=([A-Za-z0-9]+)', re.I)
PASSCODE_TEXT = re.compile(r'(?<![/A-Za-z0-9])(?:提取码|提取碼|密码|密碼|访问码|訪問碼|口令|pwd)\s*[=:：]?\s*([A-Za-z0-9]{1,12})', re.I)
FID_PATH = re.compile(r'/([A-Za-z0-9]{32})(?:-[^/?#]*)?')
KOULING = re.compile(r'/~([A-Za-z0-9]{4,32})~:?/?')

def parse_share(value):
    raw = str(value or '').strip()
    if not raw: return {'provider': 'direct', 'share_id': '', 'passcode': '', 'start_fid': '0', 'kouling': '', 'is_kouling': False, 'raw_url': raw}
    second_http = raw.find('http', 1)
    if second_http > 0: raw = raw[:second_http]
    provider = provider_for(raw)
    pattern = SHARE_ID_PATTERNS.get(provider, re.compile(r'/s/([A-Za-z0-9]{8,40})'))
    match = pattern.search(raw)
    share_id = match.group(1) if match else ''
    cut = share_id.find('http')
    if cut > 0: share_id = share_id[:cut]
    passcode = (PASSCODE_QUERY.search(raw) or PASSCODE_TEXT.search(raw))
    kouling = KOULING.search(raw)
    fids = [m.group(1) for m in FID_PATH.finditer(raw) if m.group(1) != share_id]
    return {'provider': provider, 'share_id': share_id, 'passcode': passcode.group(1) if passcode else '',
            'start_fid': fids[-1] if fids else '0', 'kouling': kouling.group(1) if kouling else '',
            'is_kouling': bool(kouling and not share_id), 'raw_url': raw}

def task_json(row):
    d = dict(row); d['percent'] = round(d['done'] * 100 / d['size'], 1) if d['size'] else 0
    return d

class DownloadManager:
    def __init__(self):
        self.stop = threading.Event(); self.wake = threading.Event(); self.lock = threading.Lock(); self.active = {}
        threading.Thread(target=self.loop, daemon=True).start()
    def add(self, task):
        """task 12 元组：tid,name,provider,url,path,size,done,status,error,headers_json,created,updated。
        用显式列名插入：旧库经 ALTER 补列后列序与新建库不同，按位置插入会错位。"""
        tid,name,provider,url,path,size,done,status,error,hjson,created,updated = task
        with db() as c:
            c.execute('INSERT INTO tasks (id,name,provider,url,path,size,done,status,error,request_headers,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                      (tid,name,provider,url,path,size,done,status,error,hjson,created,updated))
        self.wake.set()
    def cancel(self, tid):
        with self.lock:
            event = self.active.get(tid)
            if event: event.set()
        with db() as c:
            row = c.execute('SELECT status FROM tasks WHERE id=?', (tid,)).fetchone()
            if not row: return False
            if row['status'] in ('queued', 'failed'):
                c.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (time.time(), tid))
            elif row['status'] == 'downloading' and not event:
                c.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (time.time(), tid))
        self.wake.set(); return True
    def delete(self, tid):
        self.cancel(tid)
        with db() as c:
            row = c.execute('SELECT path FROM tasks WHERE id=?', (tid,)).fetchone()
            if not row: return False
            for path in (row['path'], row['path'] + '.part'):
                try: os.remove(path)
                except FileNotFoundError: pass
            c.execute('DELETE FROM tasks WHERE id=?', (tid,))
        return True
    def loop(self):
        with db() as c:
            c.execute("UPDATE tasks SET status='queued',updated_at=? WHERE status='downloading'", (time.time(),))
        while not self.stop.is_set():
            limit = max(1, min(16, int(CONFIG.get('max_concurrent', 1) or 1)))
            with self.lock: active_ids = set(self.active)
            slots = limit - len(active_ids)
            if slots > 0:
                with db() as c: rows = c.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY created_at LIMIT ?", (slots,)).fetchall()
                for row in rows:
                    event = threading.Event()
                    with self.lock: self.active[row['id']] = event
                    threading.Thread(target=self.run, args=(row, event), daemon=True).start()
            self.wake.wait(.25); self.wake.clear()
    def run(self, row, cancel_event):
        tid, path = row['id'], row['path']; part = path + '.part'
        with db() as c: c.execute("UPDATE tasks SET status='downloading',updated_at=? WHERE id=?", (time.time(), tid))
        try:
            last_error = ''
            for attempt in range(3):
                try:
                    existing = os.path.getsize(part) if os.path.exists(part) else 0
                    dl_headers = {}
                    try: dl_headers = json.loads(str(row['request_headers'] or '{}'))
                    except (KeyError, ValueError, TypeError): dl_headers = {}
                    headers = dict(dl_headers)
                    if existing: headers['Range'] = 'bytes=%d-' % existing
                    req = Request(row['url'], headers=headers, method='GET')
                    with urlopen(req, timeout=60) as r:
                        if existing and r.status == 416:
                            os.remove(part); existing = 0
                            req = Request(row['url'], method='GET')
                            r = urlopen(req, timeout=60)
                        total_header = r.headers.get('Content-Range')
                        total = int(total_header.split('/')[-1]) if total_header else existing + int(r.headers.get('Content-Length','0') or 0)
                        mode = 'ab' if existing and r.status == 206 else 'wb'
                        if mode == 'wb': existing = 0
                        with r:
                            with open(part, mode) as f:
                                done = existing
                                while True:
                                    if cancel_event.is_set(): raise InterruptedError('task cancelled')
                                    b = r.read(1024 * 1024)
                                    if not b: break
                                    f.write(b); done += len(b)
                                    with db() as c: c.execute('UPDATE tasks SET size=?,done=?,updated_at=? WHERE id=?', (total, done, time.time(), tid))
                    if cancel_event.is_set(): raise InterruptedError('task cancelled')
                    os.replace(part, path)
                    with db() as c: c.execute("UPDATE tasks SET size=?,done=?,status='completed',error='',updated_at=? WHERE id=?", (total, total, time.time(), tid))
                    return
                except InterruptedError: raise
                except (HTTPError, URLError, TimeoutError, OSError) as e:
                    last_error = str(e)[:500]
                    if attempt < 2: time.sleep(0.5 * (2 ** attempt))
            raise RuntimeError(last_error or 'download failed')
        except InterruptedError:
            with db() as c: c.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (time.time(), tid))
        except Exception as e:
            with db() as c: c.execute("UPDATE tasks SET status='failed',error=?,updated_at=? WHERE id=?", (str(e)[:500], time.time(), tid))
        finally:
            with self.lock: self.active.pop(tid, None)

MANAGER = DownloadManager()

HTML = '''<!doctype html><meta charset=utf-8><title>鸽子下载 NAS</title><style>body{font:14px system-ui;max-width:1100px;margin:32px auto;background:#f5f7fb;color:#172033}section{background:white;padding:20px;border-radius:14px;margin:14px 0;box-shadow:0 2px 12px #0001}input,select,button{padding:10px;margin:4px;border:1px solid #ccd3df;border-radius:8px}button{background:#315efb;color:#fff;border:0}table{width:100%;border-collapse:collapse}td,th{padding:9px;border-bottom:1px solid #edf0f5;text-align:left}.bar{background:#e9edf5;border-radius:6px}.bar i{display:block;background:#315efb;height:8px;border-radius:6px}</style><h1>鸽子下载 · NAS版</h1><section><h3>添加下载任务</h3><form id=f><input id=u required style="width:60%" placeholder="直链 URL"><input id=n placeholder="文件名（可选）"><select id=p><option value=auto>自动识别</option><option>quark</option><option>uc</option><option>aliyun</option><option>xunlei</option><option>direct</option></select><button>开始下载</button></form><small>分享链接解析和账号取链接口正在按四家 provider 接入；当前可直接下载已取得的直链。</small></section><section><h3>任务列表</h3><table><thead><tr><th>文件</th><th>网盘</th><th>进度</th><th>状态</th><th>错误</th></tr></thead><tbody id=t></tbody></table></section><script>async function load(){let a=await fetch('/api/tasks').then(r=>r.json());t.innerHTML=a.map(x=>`<tr><td>${x.name}</td><td>${x.provider}</td><td><div class=bar><i style="width:${x.percent}%"></i></div>${x.percent}%</td><td>${x.status}</td><td>${x.error||''}</td><td>${x.status==='downloading'||x.status==='queued'?`<button onclick="cancelTask('${x.id}')">取消</button>`:''}<button onclick="deleteTask('${x.id}')">删除</button></td></tr>`).join('')}async function cancelTask(id){await fetch('/api/tasks/'+id+'/cancel',{method:'POST'});load()}async function deleteTask(id){await fetch('/api/tasks/'+id,{method:'DELETE'});load()}f.onsubmit=async e=>{e.preventDefault();await fetch('/api/tasks',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({url:u.value,name:n.value,provider:p.value})});u.value='';n.value='';load()};load();setInterval(load,1500)</script>'''

class Handler(BaseHTTPRequestHandler):
    def send_json(self, data, code=200):
        raw = json.dumps(data, ensure_ascii=False).encode(); self.send_response(code); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ('/','/index.html'):
            raw=HTML.encode(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if path == '/health': self.send_json({'status':'ok','service':'gezi-nas','db':DB,'download_dir':DOWNLOAD_DIR,'providers':list(CONFIG.get('providers', {}).keys())}); return
        if path == '/api/config': self.send_json(public_config()); return
        if path == '/api/providers':
            names = {'quark':'夸克网盘','uc':'UC网盘','aliyun':'阿里云盘','xunlei':'迅雷云盘'}
            self.send_json([{'id': k, 'name': names[k], 'enabled': CONFIG.get('providers', {}).get(k, {}).get('enabled', True), 'capabilities': {'share_parse': True, 'direct_download': True, 'login': False}} for k in names]); return
        if path == '/api/share/parse':
            query = urlparse(self.path).query
            from urllib.parse import parse_qs
            value = parse_qs(query).get('url', [''])[0]
            self.send_json(parse_share(value)); return
        if path == '/api/share/list':
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                entries = list_share(q.get('provider',[''])[0], q.get('share_id',[''])[0], q.get('passcode',[''])[0], q.get('parent',['0'])[0], CONFIG.get('credentials', {}))
                self.send_json({'items': entries}); return
            except ProviderError as e: self.send_json({'error': str(e)}, 502); return
        if path == '/api/tasks':
            with db() as c: rows=c.execute('SELECT * FROM tasks ORDER BY created_at DESC').fetchall()
            self.send_json([task_json(x) for x in rows]); return
        self.send_json({'error':'not found'},404)
    def do_POST(self):
        path = urlparse(self.path).path
        if path == '/api/share/download':
            try: body = json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))))
            except Exception: self.send_json({'error':'invalid json'},400); return
            try:
                provider = body.get('provider','')
                if provider in CONFIG.get('providers', {}) and not CONFIG['providers'][provider].get('enabled', True):
                    self.send_json({'error':'provider disabled','provider':provider},409); return
                url, dl_headers = get_direct(provider, body, CONFIG.get('credentials', {}))
                name = safe_name(body.get('name') or body.get('fid') or 'download.bin')
                tid = uuid.uuid4().hex; now = time.time(); dest = os.path.join(DOWNLOAD_DIR, name)
                MANAGER.add((tid, name, provider, url, dest, 0, 0, 'queued', '', json.dumps(dl_headers), now, now))
                self.send_json({'id': tid, 'status': 'queued'}, 201); return
            except ProviderError as e: self.send_json({'error': str(e)}, 502); return
        if path.startswith('/api/tasks/') and path.endswith('/cancel'):
            tid = path.split('/')[3]
            self.send_json({'id': tid, 'cancelled': MANAGER.cancel(tid)}); return
        if path == '/api/config':
            try: value = json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))))
            except Exception: self.send_json({'error':'invalid json'},400); return
            if not isinstance(value, dict): self.send_json({'error':'config must be an object'},400); return
            if 'max_concurrent' in value:
                try: CONFIG['max_concurrent'] = max(1, min(16, int(value['max_concurrent'])))
                except (TypeError, ValueError): self.send_json({'error':'max_concurrent must be an integer'},400); return
            if isinstance(value.get('providers'), dict): CONFIG['providers'] = value['providers']
            if isinstance(value.get('credentials'), dict):
                for provider, fields in value['credentials'].items():
                    if provider in DEFAULT_CREDENTIALS and isinstance(fields, dict):
                        for key, item in fields.items():
                            if key in DEFAULT_CREDENTIALS[provider] and item not in ('', None) and not str(item).startswith('*'):
                                CONFIG.setdefault('credentials', {}).setdefault(provider, {})[key] = str(item)
            save_config(CONFIG); self.send_json(public_config()); return
        if path != '/api/tasks': self.send_json({'error':'not found'},404); return
        try: body=json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))))
        except Exception: self.send_json({'error':'invalid json'},400); return
        url=str(body.get('url','')).strip(); name=safe_name(body.get('name') or url.rsplit('/',1)[-1].split('?')[0] or 'download.bin')
        if not re.match(r'^https?://',url): self.send_json({'error':'url must start with http:// or https://'},400); return
        provider=body.get('provider') or 'auto'; provider=provider_for(url) if provider == 'auto' else provider
        if provider in CONFIG.get('providers', {}) and not CONFIG['providers'][provider].get('enabled', True):
            self.send_json({'error':'provider disabled','provider':provider}, 409); return
        tid=uuid.uuid4().hex; path=os.path.join(DOWNLOAD_DIR,name); now=time.time()
        MANAGER.add((tid,name,provider,url,path,0,0,'queued','','{}',now,now)); self.send_json({'id':tid,'status':'queued'},201)

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path.startswith('/api/tasks/'):
            tid = path.split('/')[3]
            self.send_json({'id': tid, 'deleted': MANAGER.delete(tid)}); return
        self.send_json({'error':'not found'},404)

if __name__ == '__main__':
    print('GeZi NAS listening on :%d' % PORT, flush=True)
    ThreadingHTTPServer(('0.0.0.0',PORT),Handler).serve_forever()
