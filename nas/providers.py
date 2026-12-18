import json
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

def _quark_uc_headers(provider, cred):
    if provider == 'uc':
        headers = {'Referer': 'https://drive.uc.cn/', 'Origin': 'https://drive.uc.cn', 'User-Agent': UA_UC}
    else:
        headers = {'Referer': 'https://pan.quark.cn/', 'Origin': 'https://pan.quark.cn', 'User-Agent': UA_QUARK}
    cookie = cred.get('cookie','')
    if cookie: headers['Cookie'] = cookie
    return headers

def _quark_or_uc(provider, share_id, passcode, parent, cred):
    base = 'https://pc-api.uc.cn' if provider == 'uc' else 'https://drive-pc.quark.cn'
    headers = _quark_uc_headers(provider, cred)
    # 上游实测：所有业务接口必须带 pr/fr 查询参数（夸克 pr=ucpro，UC pr=UCBrowser）
    common_q = {'pr': 'UCBrowser' if provider == 'uc' else 'ucpro', 'fr': 'pc'}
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
        pr = 'UCBrowser' if provider == 'uc' else 'ucpro'
        data = _post(base + '/1/clouddrive/file/download?' + urlencode({'pr': pr, 'fr': 'pc'}), body, headers)
        # 下载头与取链头同族（UA+Cookie），CDN 校验客户端身份一致性
        dl_headers = {'User-Agent': headers['User-Agent']}
        if cred.get('cookie',''): dl_headers['Cookie'] = cred['cookie']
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
