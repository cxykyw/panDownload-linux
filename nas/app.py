#!/usr/bin/env python3
import json, os, re, sqlite3, threading, time, uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from providers import ProviderError, list_share, get_direct, account_status, refresh_puus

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
DEFAULT_CONFIG = {'max_concurrent': 1, 'max_total_speed': 0, 'provider_concurrency': {
    'quark': 256, 'uc': 256, 'aliyun': 64, 'xunlei': 16}, 'download_dir': DOWNLOAD_DIR, 'providers': {
    'quark': {'enabled': True}, 'uc': {'enabled': True},
    'aliyun': {'enabled': True}, 'xunlei': {'enabled': True}}, 'credentials': DEFAULT_CREDENTIALS}

def merge_config(value):
    result = json.loads(json.dumps(DEFAULT_CONFIG))
    if not isinstance(value, dict): return result
    for key in ('max_concurrent', 'max_total_speed', 'provider_concurrency', 'download_dir'):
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

def _cookie_header(config, provider):
    cred = config.get('credentials', {}).get(provider, {})
    return {'Cookie': cred['cookie']} if cred.get('cookie') else {}

DL_SPEED = {}  # tid -> 引擎侧实测字节/秒（EMA 平滑）
PAUSED = set()  # tid 暂停集合（分片 worker 检查）
CONN_COUNT = {}  # tid -> 活跃连接数

def task_json(row):
    d = dict(row); d['percent'] = round(d['done'] * 100 / d['size'], 1) if d['size'] else 0
    if d['status'] != 'downloading': DL_SPEED.pop(d['id'], None)
    d['speed'] = int(DL_SPEED.get(d['id'], 0))
    d['paused'] = d['id'] in PAUSED
    d['conns'] = CONN_COUNT.get(d['id'], 0)
    return d

class TokenBucket:
    """上游 GlobalRateLimiter 的等价物：全部分片共享一个令牌桶。"""
    def __init__(self, rate):
        self.rate = max(1, int(rate)); self.tokens = float(self.rate); self.last = time.monotonic(); self.lock = threading.Lock()
    def acquire(self, n):
        while True:
            with self.lock:
                now = time.monotonic(); self.tokens = min(self.rate, self.tokens + (now - self.last) * self.rate); self.last = now
                if self.tokens >= n:
                    self.tokens -= n; return
            time.sleep(min(0.1, max(0.01, (n - self.tokens) / self.rate)))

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
        tid, path = row['id'], row['path']; part = path + '.part'; stfile = path + '.st.json'
        provider = row['provider']
        with db() as c: c.execute("UPDATE tasks SET status='downloading',updated_at=? WHERE id=?", (time.time(), tid))
        try:
            dl_headers = {}
            try: dl_headers = json.loads(str(row['request_headers'] or '{}'))
            except (KeyError, ValueError, TypeError): dl_headers = {}
            # ① 探测：总长与 Range 支持（Range 探测失败退回单流）
            total, ranged = 0, False
            last_probe_err = None
            for attempt in range(4):
                try:
                    req = Request(row['url'], headers={**dl_headers, 'Range': 'bytes=0-0'}, method='GET')
                    with urlopen(req, timeout=60) as r:
                        if r.status == 206:
                            cr = r.headers.get('Content-Range','')
                            total = int(cr.rsplit('/',1)[-1]) if '/' in cr else 0
                            ranged = total > 0
                        else:
                            total = int(r.headers.get('Content-Length','0') or 0)
                    break
                except HTTPError as e:
                    last_probe_err = 'HTTP %s' % e.code
                    if e.code == 412:
                        # __puus 过期 → 静默续期；链本身过期 → 重新取链
                        from providers import refresh_puus
                        refreshed = refresh_puus(provider, CONFIG.get('credentials', {}), CONFIG_FILE)
                        dl_headers.update(_cookie_header(CONFIG, provider))
                        link_ctx2 = {}
                        try:
                            stored = json.loads(str(row['request_headers'] or '{}'))
                            link_ctx2 = stored.get('_entry') or {}
                        except (ValueError, TypeError): pass
                        if link_ctx2:
                            try:
                                new_url, new_h = get_direct(link_ctx2.get('provider', provider), link_ctx2, CONFIG.get('credentials', {}))
                                row = dict(row); row['url'] = new_url
                                dl_headers = new_h or dl_headers
                                last_probe_err = None
                            except ProviderError: pass
                    time.sleep(1 + attempt)
                except (URLError, TimeoutError, OSError) as e:
                    last_probe_err = str(e)[:200]
                    time.sleep(0.5 * (2 ** attempt))
            else:
                if last_probe_err: raise RuntimeError('探测下载地址失败: %s' % last_probe_err)
            # ② 多连接分片（>=32MB 且支持 Range 时启用，绕开单连接限速）
            if ranged and total >= 32 * 1024 * 1024:
                self.run_chunked(row, cancel_event, dl_headers, total, part, stfile, tid)
                return
            # ③ 单流下载（小文件 / 不支持 Range）
            last_error = ''
            for attempt in range(3):
                try:
                    existing = os.path.getsize(part) if os.path.exists(part) else 0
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
            CONN_COUNT.pop(tid, None); PAUSED.discard(tid)
            with self.lock: self.active.pop(tid, None)

    def run_chunked(self, row, cancel_event, dl_headers, total, part, stfile, tid):
        """多连接分片下载（按上游实测模型重构）：
        - 固定 16MB 小段，worker 领段下载：连接数可任意调整，断点文件不受影响
        - 夸克/UC 按连接限速（单连接 40~80KB/s），256 连接实测 20+MB/s
        - 阿里单 IP 硬上限 2.5MB/s（64 连接封顶）；迅雷并发超 16 会 503
        - 换链 = 吃新直链的突发窗口：速度跌破峰值 40% 持续 6 秒触发，
          一次取 3 条轮换（取链频率降为 1/3），冷却 5 分钟，全程最多 6 次
        """
        path = row['path']
        provider = row['provider']
        default_nc = {'quark': 256, 'uc': 256, 'aliyun': 64, 'xunlei': 16}.get(provider, 64)
        NC = max(2, min(512, int((CONFIG.get('provider_concurrency') or {}).get(provider) or default_nc)))
        url_box = {'url': row['url']}
        link_ctx = {}
        try:
            stored = json.loads(str(row['request_headers'] or '{}'))
            link_ctx = stored.get('_entry') or {}
            dl_headers = {k: v for k, v in stored.items() if k != '_entry'}
        except (KeyError, ValueError, TypeError): pass
        rate = int(CONFIG.get('max_total_speed') or 0)
        limiter = TokenBucket(rate) if rate > 0 else None
        # 固定 16MB 段表（与 NC 解耦）
        SEG = 16 * 1024 * 1024
        nseg = (total + SEG - 1) // SEG
        chunks = [[i * SEG, min(total, (i + 1) * SEG) - 1, 0] for i in range(nseg)]
        migrated = False
        if os.path.exists(stfile) and os.path.exists(part):
            try:
                saved = json.loads(open(stfile, encoding='utf-8').read())
                old = saved.get('chunks', [])
                if saved.get('total') == total and old and len(old[0]) == 3:
                    if len(old) == len(chunks):
                        chunks = old  # 同段表直接续传
                    else:
                        # 旧段表迁移：旧段已写前缀 → 有效区间 → 新段交集
                        intervals = [(s, s + d) for s, e, d in old if d > 0]
                        for ns, ne, _ in chunks:
                            covered = 0
                            for s, e in intervals:
                                lo, hi = max(ns, s), min(ne + 1, e)
                                if hi > lo: covered += hi - lo
                            chunks[(ns // SEG)][2] = covered
                        migrated = True
            except (ValueError, OSError): pass
        elif os.path.exists(part):
            os.remove(part)
        done = sum(c[2] for c in chunks)
        fd = os.open(part, os.O_RDWR | os.O_CREAT, 0o644)
        os.ftruncate(fd, total)
        counters = [c[2] for c in chunks]
        seg_lock = threading.Lock()
        seg_queue = [i for i in range(nseg) if counters[i] < (chunks[i][1] - chunks[i][0] + 1)]
        errors = []
        fail_streak = [0]
        def work():
            while not cancel_event.is_set():
                with seg_lock:
                    if not seg_queue: return
                    idx = seg_queue.pop(0)
                start, end, _ = chunks[idx]
                pos = start + counters[idx]
                seg_end = end
                retry = 0
                while pos <= seg_end and not cancel_event.is_set():
                    while PAUSED.__contains__(tid) and not cancel_event.is_set():
                        time.sleep(0.5)
                    try:
                        req = Request(url_box['url'], headers={**dl_headers, 'Range': 'bytes=%d-%d' % (pos, seg_end)}, method='GET')
                        with urlopen(req, timeout=60) as r:
                            if r.status not in (206, 200): raise RuntimeError('分片请求返回 %s' % r.status)
                            while pos <= seg_end:
                                if cancel_event.is_set(): raise InterruptedError()
                                b = r.read(1024 * 512)
                                if not b: break
                                os.pwrite(fd, b, pos); pos += len(b); counters[idx] = pos - start
                                retry = 0; fail_streak[0] = 0
                                if limiter: limiter.acquire(len(b))
                    except InterruptedError: raise
                    except HTTPError as e:
                        if e.code == 412:
                            # 上游 412 解法：__puus 静默续期 → 更新 Cookie → 就地重试
                            from providers import refresh_puus
                            if refresh_puus(provider, CONFIG.get('credentials', {}), CONFIG_FILE):
                                dl_headers.update(_cookie_header(CONFIG, provider))
                                with db() as c:
                                    row = c.execute('SELECT request_headers FROM tasks WHERE id=?', (tid,)).fetchone()
                                    try: hh = json.loads(str(row[0] or '{}'))
                                    except (ValueError, TypeError): hh = {}
                                    hh.update(_cookie_header(CONFIG, provider))
                                    c.execute("UPDATE tasks SET request_headers=? WHERE id=?", (json.dumps(hh), tid))
                        retry += 1; fail_streak[0] += 1
                        if retry > 8:
                            errors.append('段%d: HTTP %s' % (idx, e.code))
                            with seg_lock: seg_queue.append(idx)
                            return
                        time.sleep(min(0.5 * retry, 5))
                        pos = start + counters[idx]
                    except (HTTPError, URLError, TimeoutError, OSError) as e:
                        retry += 1; fail_streak[0] += 1
                        if retry > 8:
                            errors.append('段%d: %s' % (idx, str(e)[:200]))
                            with seg_lock: seg_queue.append(idx)
                            return
                        time.sleep(min(0.5 * retry, 5))
                        pos = start + counters[idx]
        threads = [threading.Thread(target=work, daemon=True) for _ in range(min(NC, max(1, len(seg_queue))))]
        CONN_COUNT[tid] = len(threads)
        for t in threads: t.start()
        prev_done, prev_ts, ema = done, time.time(), 0.0
        peak = 0.0; low_since = None
        pool = []; last_fetch = 0.0; refresh_count = 0; last_switch = 0.0
        try:
            while any(t.is_alive() for t in threads):
                if cancel_event.is_set(): break
                time.sleep(2)
                done = sum(counters)
                now = time.time()
                if now > prev_ts:
                    inst = max(0.0, (done - prev_done) / (now - prev_ts))
                    ema = inst if not ema else 0.6 * inst + 0.4 * ema
                    DL_SPEED[tid] = int(ema)
                    if inst > peak: peak = inst
                prev_done, prev_ts = done, now
                # 换链（上游模型）：跌破峰值 40% 持续 6 秒 → 池轮换；池空才取链（一次 3 条）
                if link_ctx and peak > 0 and ema < peak * 0.4:
                    low_since = low_since or now
                    if (now - low_since > 6 and refresh_count < 6
                            and now - last_switch > (300 if refresh_count >= 1 else 20)):
                        if pool:
                            nxt = pool.pop(0)
                            if nxt != url_box['url']:
                                url_box['url'] = nxt; refresh_count += 1; last_switch = now
                                with db() as c: c.execute("UPDATE tasks SET error=? WHERE id=?", ('已自动换链 %d 次(池)' % refresh_count, tid))
                        elif now - last_fetch > 60:
                            got = 0
                            for _ in range(3):
                                try:
                                    u, _ = get_direct(link_ctx.get('provider', provider), link_ctx, CONFIG.get('credentials', {}))
                                    if u and u != url_box['url'] and u not in pool: pool.append(u); got += 1
                                except ProviderError: break
                            last_fetch = now
                            if got and pool:
                                nxt = pool.pop(0)
                                url_box['url'] = nxt; refresh_count += 1; last_switch = now
                                with db() as c: c.execute("UPDATE tasks SET error=? WHERE id=?", ('已自动换链 %d 次' % refresh_count, tid))
                        low_since = now
                else:
                    low_since = None
                done = sum(counters)
                with db() as c: c.execute('UPDATE tasks SET size=?,done=?,updated_at=? WHERE id=?', (total, done, time.time(), tid))
                for i, cch in enumerate(chunks): cch[2] = counters[i]
                tmp = stfile + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f: json.dump({'total': total, 'chunks': chunks}, f)
                os.replace(tmp, stfile)
            for t in threads: t.join(5)
            if cancel_event.is_set(): raise InterruptedError('task cancelled')
            if errors: raise RuntimeError('; '.join(errors[:3]))
            done = sum(counters)
            if done < total: raise RuntimeError('分片未完成: %d/%d' % (done, total))
            os.close(fd); fd = -1
            os.replace(part, path)
            for p in (stfile,):
                try: os.remove(p)
                except OSError: pass
            with db() as c: c.execute("UPDATE tasks SET size=?,done=?,status='completed',error='',updated_at=? WHERE id=?", (total, total, time.time(), tid))
        except InterruptedError:
            DL_SPEED.pop(tid, None)
            with db() as c: c.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (time.time(), tid))
        finally:
            CONN_COUNT.pop(tid, None)
            if fd >= 0:
                try: os.close(fd)
                except OSError: pass

MANAGER = DownloadManager()

from ui import HTML  # Web 界面模板独立在 ui.py（见该文件）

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
        if path == '/api/account':
            self.send_json({k: account_status(k, CONFIG.get('credentials', {})) for k in ('quark','uc','aliyun','xunlei')}); return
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
        if path.startswith('/api/tasks/') and path.endswith('/pause'):
            tid = path.split('/')[3]; PAUSED.add(tid)
            self.send_json({'id': tid, 'paused': True}); return
        if path.startswith('/api/tasks/') and path.endswith('/resume'):
            tid = path.split('/')[3]; PAUSED.discard(tid); self.wake.set()
            self.send_json({'id': tid, 'paused': False}); return
        if path.startswith('/api/tasks/') and path.endswith('/cancel'):
            tid = path.split('/')[3]
            self.send_json({'id': tid, 'cancelled': MANAGER.cancel(tid)}); return
        if path.startswith('/api/tasks/') and path.endswith('/retry'):
            tid = path.split('/')[3]
            with db() as c:
                row = c.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
                if not row: self.send_json({'error':'task not found'},404); return
                if row['status'] in ('completed',):
                    self.send_json({'error':'task already completed'},409); return
                # cancelled/failed 重新排队：分片 sidecar 保留，续传已下部分
                c.execute("UPDATE tasks SET status='queued',error='',updated_at=? WHERE id=?", (time.time(), tid))
            MANAGER.wake.set()
            self.send_json({'id': tid, 'requeued': True}); return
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
        # 贴的是网盘分享链接 → 自动走取链流程，不当直链下载
        if provider in ('quark','uc','aliyun','xunlei'):
            share = parse_share(url)
            if not share.get('share_id'):
                self.send_json({'error':'未能从链接识别出分享 ID，请检查链接'},400); return
            try:
                entries = list_share(provider, share['share_id'], share.get('passcode',''), share.get('start_fid','0'), CONFIG.get('credentials', {}))
            except ProviderError as e:
                self.send_json({'error': str(e)}, 502); return
            files = [e for e in entries if not e.get('is_dir')]
            if not files:
                dirs = [e for e in entries if e.get('is_dir')]
                self.send_json({'error':'分享根目录下没有文件' + ('，有 %d 个子文件夹，请在页面"网盘分享下载"里浏览选择' % len(dirs) if dirs else '')},422); return
            created = []; now = time.time()
            for e in files:
                dest = safe_name(e.get('name') or 'download.bin')
                try: dl_url, dl_headers = get_direct(provider, e, CONFIG.get('credentials', {}))
                except ProviderError as ex:
                    self.send_json({'error':'文件「%s」取直链失败：%s' % (e.get('name',''), ex)},502); return
                tid = uuid.uuid4().hex
                MANAGER.add((tid, dest, provider, dl_url, os.path.join(DOWNLOAD_DIR, dest), 0, 0, 'queued', '', json.dumps({**dl_headers, '_entry': e}), now, now))
                created.append({'id': tid, 'name': dest})
            self.send_json({'queued': len(created), 'tasks': created}, 201); return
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
