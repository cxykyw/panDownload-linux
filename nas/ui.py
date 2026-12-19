# GeZi NAS Web UI（纯静态单页）
HTML = '''<!doctype html><meta charset=utf-8><title>鸽子下载 NAS</title>
<style>
body{font:14px system-ui;max-width:1100px;margin:32px auto;background:#f5f7fb;color:#172033}
section{background:white;padding:20px;border-radius:14px;margin:14px 0;box-shadow:0 2px 12px #0001}
input,select,button{padding:10px;margin:4px;border:1px solid #ccd3df;border-radius:8px}
button{background:#315efb;color:#fff;border:0;cursor:pointer}
button.gray{background:#8892a6}
button.red{background:#d64541}
button.green{background:#2a9d5c}
table{width:100%;border-collapse:collapse}
td,th{padding:9px;border-bottom:1px solid #edf0f5;text-align:left}
.bar{background:#e9edf5;border-radius:6px;width:160px}
.bar i{display:block;background:#315efb;height:8px;border-radius:6px}
.muted{color:#8892a6;font-size:12px}
.cred input{width:220px}
.err{color:#d64541}
.ok{color:#2a9d5c}
</style>
<h1>鸽子下载 · NAS版</h1>

<section><h3>网盘分享下载</h3>
<div><input id=surl style="width:55%" placeholder="粘贴分享链接（可含提取码文案）"><input id=spass style="width:110px" placeholder="提取码(可选)"><button onclick="parseShare()">解析并列出文件</button></div>
<div class=muted>贴入夸克 / UC / 阿里云盘 / 迅雷的分享链接，勾选要下载的文件即可。</div>
<div id=pinfo class=muted></div>
<div id=browsebox style="display:none">
<div><button class=gray onclick="browseUp()">返回上级</button> <span id=crumb class=muted></span>
<button class=green onclick="downloadSelected()">下载勾选文件</button> <span id=selinfo class=muted></span></div>
<table><thead><tr><th style="width:36px"><input type=checkbox id=checkall onchange="toggleAll(this)"></th><th>名称</th><th>大小</th><th>操作</th></tr></thead><tbody id=filelist></tbody></table>
</div>
</section>

<section><h3>直链下载</h3>
<form id=f><input id=u required style="width:60%" placeholder="HTTP/HTTPS 直链 URL（贴分享链接会自动转到上方选择文件）"><input id=n placeholder="文件名（可选）"><button>开始下载</button></form>
</section>

<section><h3>任务列表</h3>
<table><thead><tr><th>文件</th><th>网盘</th><th>进度</th><th>状态</th><th>错误</th><th>操作</th></tr></thead><tbody id=t></tbody></table>

<section><h3>网盘账号</h3><div class=muted>登录后可浏览自己的网盘；登录失效可以重存 Cookie。凭证只保存在本机。</div>
<table><thead><tr><th>网盘</th><th>状态</th><th>账号</th><th>容量</th></tr></thead><tbody id=acct></tbody></table>
<section><h3>下载设置</h3>
<div><b>并发连接数</b> <span class=muted>(夸克/UC 按连接限速，加连接线性提速；阿里 64 封顶、迅雷 16 上限)</span></div>
<div>
 夸克 <input id=set_quark style="width:70px" value="256">
 UC <input id=set_uc style="width:70px" value="256">
 阿里 <input id=set_aliyun style="width:70px" value="64">
 迅雷 <input id=set_xunlei style="width:70px" value="16">
</div>
<div><b>全局限速</b> <span class=muted>(MB/s，0 = 不限速吃满带宽)</span> <input id=set_speed style="width:80px" value="0"> <button onclick="saveSettings()">保存设置</button> <span id=s_settings class=muted></span></div>
</section>

<section><h3>网盘凭证配置</h3>
<div class=cred><b>夸克 Cookie</b><br><input id=c_quark_cookie placeholder="__pus=...; __puus=..."><button onclick="saveCred('quark','cookie')">保存</button> <span id=s_quark_cookie class=muted></span></div>
<div class=cred><b>UC Cookie</b><br><input id=c_uc_cookie placeholder="__pus=...; __puus=..."><button onclick="saveCred('uc','cookie')">保存</button> <span id=s_uc_cookie class=muted></span></div>
<div class=cred><b>阿里 access_token</b> <span class=muted>(网页登录约2小时有效)</span><br><input id=c_aliyun_access_token placeholder="access_token"><button onclick="saveCred('aliyun','access_token')">保存</button> <span id=s_aliyun_access_token class=muted></span></div>
<div class=cred><b>迅雷 pan_token</b> 与 设备ID<br><input id=c_xunlei_pan_token placeholder="pan_token"><input id=c_xunlei_device_id placeholder="device_id"><button onclick="saveCred2('xunlei',['pan_token','device_id'])">保存</button> <span id=s_xunlei class=muted></span></div>
</section>

<script>
var SHARE=null, STACK=[], ENTRIES={};
async function j(url,opt){let r=await fetch(url,opt);let d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||r.status);return d}
async function parseShare(){
 try{
  let url=surl.value.trim(), pass=spass.value.trim();
  if(pass && !/pwd=/.test(url)) url+=(url.includes('?')?'&':'?')+'pwd='+pass;
  SHARE=await j('/api/share/parse?url='+encodeURIComponent(url));
  if(!SHARE.share_id){pinfo.textContent='未识别出分享 ID：'+(SHARE.kouling?'这是夸克口令，请改用完整链接':'请检查链接');browsebox.style.display='none';return}
  pinfo.textContent='已识别：'+SHARE.provider+' · 分享ID '+SHARE.share_id+(SHARE.passcode?' · 提取码 '+SHARE.passcode:'');
  STACK=[]; ENTRIES={}; browse('0');
 }catch(e){pinfo.textContent='解析失败：'+e.message;pinfo.className='muted err'}
}
function fmtSize(n){if(!n)return'';let u=['B','KB','MB','GB','TB'],i=0;while(n>=1024&&i<4){n/=1024;i++}return n.toFixed(1)+u[i]}
function toggleAll(box){document.querySelectorAll('#filelist input[type=checkbox]').forEach(cb=>{if(!cb.disabled)cb.checked=box.checked});updateSel()}
function updateSel(){let n=document.querySelectorAll('#filelist input[type=checkbox]:checked').length;selinfo.textContent=n?('已勾选 '+n+' 个文件'):''}
async function browse(fid){
 try{
  let q='provider='+SHARE.provider+'&share_id='+encodeURIComponent(SHARE.share_id)+'&passcode='+encodeURIComponent(SHARE.passcode||'')+'&parent='+encodeURIComponent(fid);
  let d=await j('/api/share/list?'+q);
  STACK.push(fid); crumb.textContent='目录第 '+STACK.length+' 层';
  ENTRIES={};
  filelist.innerHTML=d.items.map(x=>{
   ENTRIES[x.fid]=x;
   let cb=x.is_dir?'':'<input type=checkbox data-fid="'+x.fid+'" onchange="updateSel()">';
   let op=x.is_dir?'<button class=gray onclick=\\'browse("'+x.fid+'")\\'>进入</button>'
                  :'<button onclick=\\'dlEntry("'+x.fid+'")\\'>下载</button>';
   return '<tr><td>'+cb+'</td><td>'+(x.is_dir?'📁 ':'📄 ')+x.name+'</td><td>'+fmtSize(x.size)+'</td><td>'+op+'</td></tr>';
  }).join('')||'<tr><td colspan=4 class=muted>目录为空</td></tr>';
  document.getElementById('checkall').checked=false; selinfo.textContent='';
  browsebox.style.display='';
 }catch(e){filelist.innerHTML='<tr><td colspan=4 class=err>目录读取失败：'+e.message+'</td></tr>';browsebox.style.display=''}
}
function browseUp(){if(STACK.length>1){STACK.pop();browse(STACK[STACK.length-1])}}
function entryBody(x){return {provider:x.provider,share_id:x.share_id,stoken:x.stoken||'',share_token:x.share_token||'',pass_code_token:x.pass_code_token||'',fid:x.fid,token:x.token||'',name:x.name}}
async function dlEntry(fid){
 let x=ENTRIES[fid]; if(!x)return;
 try{await j('/api/share/download',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(entryBody(x))});
  load()}catch(e){alert('「'+x.name+'」下载失败：'+e.message)}
}
async function downloadSelected(){
 let fids=[...document.querySelectorAll('#filelist input[type=checkbox]:checked')].map(cb=>cb.dataset.fid);
 if(!fids.length){alert('先勾选要下载的文件');return}
 let ok=0, errs=[];
 for(let fid of fids){try{await j('/api/share/download',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(entryBody(ENTRIES[fid]))});ok++}
  catch(e){errs.push(ENTRIES[fid].name+': '+e.message)}}
 load();
 if(errs.length)alert('成功 '+ok+' 个，失败 '+errs.length+' 个：\\n'+errs.join('\\n'));
}
async function load(){let a=await j('/api/tasks');
 function fs(n){if(!n)return'';return n>=1048576?(n/1048576).toFixed(1)+' MB/s':(n/1024).toFixed(0)+' KB/s'}
 t.innerHTML=a.map(x=>'<tr><td>'+x.name+'</td><td>'+x.provider+(x.conns?' <span class=muted>'+x.conns+'连接</span>':'')+'</td><td><div class=bar><i style="width:'+x.percent+'%"></i></div>'+x.percent+'%'+(x.speed?' <span class=muted>'+fs(x.speed)+'</span>':'')+'</td><td>'+(x.paused?'已暂停':x.status)+'</td><td>'+(x.error||'')+'</td><td>'
  +(x.status==='downloading'?(x.paused?'<button class=green onclick="resumeTask(\''+x.id+'\')">继续</button> ':'<button class=gray onclick="pauseTask(\''+x.id+'\')">暂停</button> '):'')
  +(x.status==='downloading'||x.status==='queued'?'<button class=gray onclick="cancelTask(\''+x.id+'\')">取消</button> ':'')
  +(x.status==='cancelled'||x.status==='failed'?'<button class=green onclick="retryTask(\\''+x.id+'\\')">重试</button> ':'')
  +'<button class=red onclick="deleteTask(\\''+x.id+'\\')">删除</button></td></tr>').join('')}
async function cancelTask(id){await fetch('/api/tasks/'+id+'/cancel',{method:'POST'});load()}
async function retryTask(id){await fetch('/api/tasks/'+id+'/retry',{method:'POST'});load()}
async function pauseTask(id){await fetch('/api/tasks/'+id+'/pause',{method:'POST'});load()}
async function resumeTask(id){await fetch('/api/tasks/'+id+'/resume',{method:'POST'});load()}
async function deleteTask(id){await fetch('/api/tasks/'+id,{method:'DELETE'});load()}
f.onsubmit=async e=>{
 e.preventDefault();
 let v=u.value.trim();
 // 网盘分享链接：转到上方文件选择流程，让用户自己勾选
 if(/pan\\.quark\\.cn|drive\\.uc\\.cn|aliyundrive\\.com|alipan\\.com|pan\\.xunlei\\.com/i.test(v)){
  surl.value=v; spass.value=n.value&&/pwd=/.test(n.value)?'':spass.value;
  await parseShare();
  document.getElementById('browsebox').scrollIntoView({behavior:'smooth'});
  return;
 }
 await fetch('/api/tasks',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({url:v,name:n.value,provider:'auto'})});
 u.value='';n.value='';load();
};
async function saveCred(p,k){let v=document.getElementById('c_'+p+'_'+k).value;
 try{await j('/api/config',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({credentials:JSON.parse(JSON.stringify({[p]:{[k]:v}}))})});
  document.getElementById('s_'+p+'_'+k).textContent='已保存'+(v?'':'（空）')}catch(e){document.getElementById('s_'+p+'_'+k).textContent='失败：'+e.message}}
async function saveCred2(p,keys){let cred={};keys.forEach(k=>cred[k]=document.getElementById('c_'+p+'_'+k).value);
 try{await j('/api/config',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({credentials:JSON.parse(JSON.stringify({[p]:cred}))})});
  document.getElementById('s_'+p).textContent='已保存'}catch(e){document.getElementById('s_'+p).textContent='失败：'+e.message}}
async function saveSettings(){
 try{
  let pc = {quark:parseInt(set_quark.value)||256, uc:parseInt(set_uc.value)||256, aliyun:parseInt(set_aliyun.value)||64, xunlei:parseInt(set_xunlei.value)||16};
  let mb = parseFloat(set_speed.value)||0;
  await j('/api/config',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({provider_concurrency:pc, max_total_speed:Math.round(mb*1048576)})});
  document.getElementById('s_settings').textContent='已保存';
 }catch(e){document.getElementById('s_settings').textContent='失败：'+e.message}}
async function loadSettings(){try{let c=await j('/api/config');
 let pc=c.provider_concurrency||{}; if(pc.quark)set_quark.value=pc.quark; if(pc.uc)set_uc.value=pc.uc; if(pc.aliyun)set_aliyun.value=pc.aliyun; if(pc.xunlei)set_xunlei.value=pc.xunlei;
 set_speed.value=((c.max_total_speed||0)/1048576).toFixed(1);}catch(e){}}
async function loadCreds(){try{let c=await j('/api/config');let cr=c.credentials||{};
 for(let p in cr)for(let k in cr[p]){let el=document.getElementById('c_'+p+'_'+k);if(el&&cr[p][k])el.placeholder='已保存：'+cr[p][k]}
 try{let a=await j('/api/account');
  acct.innerHTML=['quark','uc','aliyun','xunlei'].map(k=>{let s=a[k]||{logged_in:false};
   let cap=(s.total?'，已用 '+(s.used/1073741824).toFixed(2)+' / '+(s.total/1073741824).toFixed(2)+' GB':'');
   return '<tr><td>'+({'quark':'夸克网盘','uc':'UC网盘','aliyun':'阿里云盘','xunlei':'迅雷云盘'})[k]+'</td><td>'+(s.logged_in?'<span class=ok>已登录</span>':'<span class=muted>未登录</span>')+'</td><td>'+(s.name||'-')+'</td><td class=muted>'+cap+'</td></tr>'}).join('');
 }catch(e){}}catch(e){}}
load();loadCreds();loadSettings();setInterval(load,1500)
</script>'''
