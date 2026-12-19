import json, os
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

class ProviderError(Exception):
    pass

def _json(req, timeout=30):
    try:
        with urlopen(req, timeout=timeout) as r:
            raw = r.read().decode('utf-8', 'replace')
            data = json.loads(raw) if raw else {}
            if not 200 <= r.status < 300: raise ProviderError(str(data))
            return data
    except HTTPError as e:
        body = e.read().decode('utf-8', 'replace')
        raise ProviderError('HTTP %s: %s' % (e.code, body[:300]))
    except (URLError, OSError) as e:
        raise ProviderError(str(e))

def _post(url, body, headers=None):
    h = {'Content-Type': 'application/json', 'User-Agent': 'GeZi-NAS/0.1'}; h.update(headers or {})
    return _json(Request(url, data=json.dumps(body).encode(), headers=h, method='POST'))

def _get(url, params=None, headers=None):
    h = {'User-Agent': 'GeZi-NAS/0.1'}; h.update(headers or {})
    return _json(Request(url + (('?' + urlencode(params)) if params else ''), headers=h, method='GET'))

def _items(data, keys=('list','items','files')):
    for key in keys:
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, list): return value
    nested = data.get('data') if isinstance(data, dict) else None
    if isinstance(nested, list): return nested
    if isinstance(nested, dict): return _items(nested, keys)
    return []

def _entry(item):
    return {'fid': str(item.get('fid') or item.get('file_id') or item.get('id') or ''), 'name': item.get('file_name') or item.get('name') or '', 'size': int(item.get('size') or 0), 'is_dir': bool(item.get('dir') or item.get('is_dir') or item.get('file_type') == 0), 'token': item.get('share_fid_token') or item.get('file_token') or item.get('token') or ''}

UA_QUARK = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) quark-cloud-drive/3.14.2 Chrome/112.0.5615.165 Electron/24.1.3.8 Safari/537.36 Channel/pckk_other_ch'
UA_UC = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/112.0.0.0 Safari/537.36 Channel/ucpan_other_ch'
# 上游 PanClientProfile.Query：客户端身份校验看一整组特征（UA/Channel/版本号/查询参数 sys,ve/Sec-Fetch-*），
# 缺版本号的请求会被降级成游客身份 → 直链配额低、易 412
QUARK_QUERY = {'pr': 'ucpro', 'fr': 'pc', 'sys': 'win32', 've': '3.14.2'}
UC_QUERY = {'pr': 'UCBrowser', 'fr': 'pc', 'sys': 'win32', 've': '2.5.20'}

def _quark_uc_headers(provider, cred):
    """完整客户端头（对齐上游 PanClientProfile.CommonHeaders）。"""
    if provider == 'uc':
        h = {'User-Agent': UA_UC, 'Referer': 'https://drive.uc.cn/', 'Origin': 'https://drive.uc.cn',
             'Sec-Ch-Ua': '"Not=A?Brand";v="99", "Chromium";v="100", "Google Chrome";v="100"'}
    else:
        h = {'User-Agent': UA_QUARK, 'Referer': 'https://pan.quark.cn/', 'Origin': 'https://pan.quark.cn'}
    h.update({'Accept': 'application/json, text/plain, */*', 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
              'Sec-Fetch-Dest': 'empty', 'Sec-Fetch-Mode': 'cors', 'Sec-Fetch-Site': 'same-site'})
    cookie = cred.get('cookie','')
    if cookie: h['Cookie'] = cookie
    return h

def _download_query(provider, extra=()):
    """上游 DownloadQuery：全量 Query 参数 + 覆盖项（None 表示删除）。"""
    d = dict(UC_QUERY if provider == 'uc' else QUARK_QUERY)
    for i in range(0, len(extra), 2):
        if extra[i+1] is None: d.pop(extra[i], None)
        else: d[extra[i]] = extra[i+1]
    return d

def refresh_puus(provider, credentials, cfg_path=None):
    """上游 412 解法：摘掉 __puus 请求 config 接口，服务端重新签发新 __puus。
    成功返回 True 并把新 Cookie 写回 credentials + 配置文件。"""
    cred = credentials.get(provider, {})
    cookie = cred.get('cookie', '')
    if not cookie: return False
    pairs = {}
    for part in cookie.split(';'):
        if '=' in part:
            k, v = part.split('=', 1)
            pairs[k.strip()] = v.strip()
    if provider not in ('quark', 'uc') or not pairs.get('__pus'): return False
    stripped = '; '.join('%s=%s' % (k, v) for k, v in pairs.items() if k != '__puus')
    base = 'https://pc-api.uc.cn' if provider == 'uc' else 'https://drive-pc.quark.cn'
    cfg_url = base + '/1/clouddrive/config?' + urlencode(_download_query(provider))
    h = _quark_uc_headers(provider, cred)
    h['Cookie'] = stripped
    try:
        req = Request(cfg_url, headers=h, method='GET')
        with urlopen(req, timeout=20) as r:
            fresh_pairs = {}
            for sc in (r.headers.get_all('Set-Cookie') or []):
                kv = sc.split(';')[0]
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    fresh_pairs[k.strip()] = v.strip()
    except (HTTPError, URLError, OSError): return False
    new_puus = fresh_pairs.get('__puus')
    if not new_puus: return False
    pairs['__puus'] = new_puus
    if fresh_pairs.get('__pus'): pairs['__pus'] = fresh_pairs['__pus']
    new_cookie = '; '.join('%s=%s' % (k, v) for k, v in pairs.items())
    cred['cookie'] = new_cookie
    if cfg_path:
        try:
            with open(cfg_path, encoding='utf-8') as f: conf = json.load(f)
            conf.setdefault('credentials', {}).setdefault(provider, {})['cookie'] = new_cookie
            tmp = cfg_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f: json.dump(conf, f, ensure_ascii=False, indent=2)
            os.replace(tmp, cfg_path)
        except (OSError, ValueError): pass
    return True

def _quark_or_uc(provider, share_id, passcode, parent, cred):
    base = 'https://pc-api.uc.cn' if provider == 'uc' else 'https://drive-pc.quark.cn'
    headers = _quark_uc_headers(provider, cred)
    # 上游实测：所有业务接口必须带 pr/fr 查询参数（夸克 pr=ucpro，UC pr=UCBrowser）
    common_q = _download_query(provider)
    token = _post(base + '/1/clouddrive/share/sharepage/token?' + urlencode(common_q), {'pwd_id': share_id, 'passcode': passcode or ''}, headers).get('data', {}).get('stoken', '')
    if not token: raise ProviderError('未取得分享凭证（分享可能失效或提取码错误）')
    query = dict(common_q, pwd_id=share_id, stoken=token, pdir_fid=parent or '0', _page='1', _size='100', _fetch_total='1', ver='2')
    detail_url = base + ('/1/clouddrive/share/sharepage/v2/detail' if provider == 'uc' else '/1/clouddrive/share/sharepage/detail')
    if provider == 'uc': data = _post(detail_url + '?' + urlencode(query), query, headers)
    else: data = _get(detail_url, query, headers)
    entries = [_entry(x) for x in _items(data)]
    for x in entries: x['provider'] = provider; x['share_id'] = share_id; x['stoken'] = token
    return entries

def _aliyun(share_id, passcode, parent, cred):
    token = cred.get('access_token','')
    if not token: raise ProviderError('阿里云盘缺少 access_token')
    headers = {'Authorization': 'Bearer ' + token}
    share = _post('https://api.aliyundrive.com/v2/share_link/get_share_token', {'share_id': share_id, 'share_pwd': passcode or ''})
    share_token = share.get('share_token','')
    if not share_token: raise ProviderError('未取得阿里分享凭证')
    body = {'share_id': share_id, 'parent_file_id': parent if parent not in ('','0') else 'root', 'limit': 100, 'marker': '', 'fields': '*'}
    data = _post('https://api.aliyundrive.com/adrive/v2/file/list_by_share', body, {'x-share-token': share_token, **headers})
    entries = [_entry(x) for x in _items(data)]
    for x in entries: x.update(provider='aliyun', share_id=share_id, share_token=share_token)
    return entries

def _xunlei(share_id, passcode, parent, cred):
    token = cred.get('pan_token',''); device = cred.get('device_id','')
    if not token: raise ProviderError('迅雷缺少 pan_token')
    headers = {'Authorization': 'Bearer ' + token}
    params = {'share_id': share_id, 'limit': 100, 'page_token': '', 'device_id': device, 'client_id': 'Xqp0kJBXWhwaTpB6'}
    if parent and parent != '0': params.update(parent_id=parent, pass_code_token=cred.get('pass_code_token',''))
    else: params['pass_code'] = passcode or ''
    data = _get('https://api-pan.xunlei.com/drive/v1/' + ('share/detail' if parent and parent != '0' else 'share'), params, headers)
    entries = [_entry(x) for x in _items(data)]
    for x in entries: x.update(provider='xunlei', share_id=share_id, pass_code_token=data.get('pass_code_token',''))
    return entries

def list_share(provider, share_id, passcode, parent, credentials):
    if provider in ('quark','uc'): return _quark_or_uc(provider, share_id, passcode, parent, credentials.get(provider, {}))
    if provider == 'aliyun': return _aliyun(share_id, passcode, parent, credentials.get(provider, {}))
    if provider == 'xunlei': return _xunlei(share_id, passcode, parent, credentials.get(provider, {}))
    raise ProviderError('不支持的 provider')

def get_direct(provider, entry, credentials):
    """返回 (url, headers)：headers 是下载该直链必须携带的请求头（UA/Cookie 等）。"""
    if entry.get('direct_url'): return entry['direct_url'], {}
    if provider in ('quark','uc'):
        base = 'https://pc-api.uc.cn' if provider == 'uc' else 'https://drive-pc.quark.cn'
        cred = credentials.get(provider,{})
        headers = _quark_uc_headers(provider, cred)
        body = {'fids': [entry['fid']], 'fids_token': [entry.get('token','')], 'pwd_id': entry['share_id'], 'stoken': entry.get('stoken','')}
        data = _post(base + '/1/clouddrive/file/download?' + urlencode(_download_query(provider, ('entry', 'ft'))), body, headers)
        # 下载头与取链头完全同族（完整客户端头），CDN 校验取链/下载身份一致性
        dl_headers = {k: v for k, v in headers.items() if k != 'Content-Type'}
        values = _items(data, ('download_url','urls','list','items'))
        if isinstance(data.get('data'), dict) and data['data'].get('download_url'):
            return data['data']['download_url'], dl_headers
        for x in values:
            if isinstance(x, str): return x, dl_headers
            if isinstance(x, dict) and (x.get('download_url') or x.get('url')):
                return x.get('download_url') or x.get('url'), dl_headers
        raise ProviderError('未取得夸克/UC 分享直链')
    if provider == 'aliyun':
        c = credentials.get(provider,{})
        data = _post('https://api.aliyundrive.com/v2/file/get_share_link_download_url', {'share_id': entry['share_id'], 'file_id': entry['fid'], 'expire_sec': 14400}, {'Authorization':'Bearer '+c.get('access_token',''),'x-share-token':entry.get('share_token','')})
        url = data.get('url') or data.get('download_url')
        if url: return url, {}
        raise ProviderError('未取得阿里分享直链')
    if provider == 'xunlei':
        c = credentials.get(provider,{})
        headers = {'Authorization': 'Bearer ' + c.get('pan_token','')}
        params = {'share_id': entry['share_id'], 'device_id': c.get('device_id',''), 'client_id': 'Xqp0kJBXWhwaTpB6'}
        if entry.get('pass_code_token'): params['pass_code_token'] = entry['pass_code_token']
        data = _get('https://api-pan.xunlei.com/drive/v1/files/' + entry['fid'], params, headers)
        url = data.get('web_content_link') or ''
        if not url:
            for m in (data.get('medias') or []):
                if isinstance(m, dict) and m.get('link',{}).get('url'): url = m['link']['url']; break
        if url: return url, {}
        raise ProviderError('未取得迅雷分享直链')
    raise ProviderError('不支持的 provider: %s' % provider)

def account_status(provider, credentials):
    """上游登录页数据源：登录态、昵称、容量。四家分别按各自接口。"""
    cred = credentials.get(provider, {})
    try:
        if provider == 'quark':
            h = _quark_uc_headers('quark', cred)
            url = 'https://pan.quark.cn/account/info?fr=pc&platform=pc'
            with urlopen(Request(url, headers=h), timeout=15) as r:
                data = json.loads(r.read().decode()).get('data') or {}
            if not data.get('nickname'): return {'logged_in': False}
            cap = _quark_capacity(cred)
            return {'logged_in': True, 'name': data.get('nickname',''), 'avatar': data.get('avatarUri',''), 'total': cap[0], 'used': cap[1]}
        if provider == 'uc':
            h = _quark_uc_headers('uc', cred)
            with urlopen(Request('https://drive.uc.cn/account/info?fr=pc&platform=pc', headers=h), timeout=15) as r:
                data = json.loads(r.read().decode()).get('data') or {}
            if not data: return {'logged_in': False}
            return {'logged_in': True, 'name': data.get('nickname','') or '已登录', 'avatar': data.get('avatarUri',''), 'total': 0, 'used': 0}
        if provider == 'aliyun':
            token = cred.get('access_token','')
            if not token: return {'logged_in': False}
            with urlopen(Request('https://api.aliyundrive.com/v2/user/get', headers={'Authorization': 'Bearer '+token}), timeout=15) as r:
                data = json.loads(r.read().decode())
            return {'logged_in': True, 'name': data.get('name',''), 'avatar': data.get('avatar',''), 'total': 0, 'used': 0}
        if provider == 'xunlei':
            token = cred.get('pan_token','')
            if not token: return {'logged_in': False}
            h = {'Authorization': 'Bearer ' + token}
            params = {'device_id': cred.get('device_id',''), 'client_id': 'Xqp0kJBXWhwaTpB6'}
            with urlopen(Request('https://api-pan.xunlei.com/drive/v1/about?' + urlencode(params), headers=h), timeout=15) as r:
                data = json.loads(r.read().decode())
            user = (data.get('user') or {})
            return {'logged_in': bool(user), 'name': user.get('name',''), 'avatar': user.get('avatar_url',''), 'total': 0, 'used': 0}
    except (HTTPError, URLError, OSError, ValueError):
        return {'logged_in': False}
    return {'logged_in': False}

def _quark_capacity(cred):
    try:
        h = _quark_uc_headers('quark', cred)
        with urlopen(Request('https://drive-pc.quark.cn/1/clouder/member?pr=ucpro&fr=pc'.replace('clouder','clouddrive'), headers=h), timeout=15) as r:
            data = (json.loads(r.read().decode()).get('data') or {})
        total = int(data.get('total_capacity') or 0); used = int(data.get('use_capacity') or 0)
        return (total, used)
    except (HTTPError, URLError, OSError, ValueError):
        return (0, 0)
