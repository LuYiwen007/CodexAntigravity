'use strict';
for (const event of ['dragover','drop']) window.addEventListener(event,e=>e.preventDefault());
// Backend strings are displayed only as text nodes, including paths, patches and CLI output.
const $ = id => document.getElementById(id);
const names = {codex:'Codex', agy:'Antigravity', user:'我', system:'系统'};
const titles = {
  IDLE:'空闲', HISTORY:'历史对话', AG_PLANNING:'规划中', CODEX_CODING:'编码中', AG_REVIEWING:'审查中',
  CODEX_REVISING:'修改中', CODEX_SELF_CHECK:'自检中', PAUSED:'已暂停', QUOTA_WAIT:'限额等待',
  MANUAL:'待判定', ERROR:'错误', STOPPED:'已终止', SAVING:'保存中', RESTORING:'恢复中',
  STOPPING:'终止中', DONE:'已完成', CODEX_SOLO:'独立执行', AG_SOLO:'独立执行'
};
const steps = {CODEX_SOLO:'独立执行',AG_SOLO:'独立执行',AG_PLANNING:'设计方案',CODEX_CODING:'编码摘要',AG_REVIEWING:'审查意见',
  CODEX_REVISING:'修改摘要',CODEX_SELF_CHECK:'自检报告'};
const providers = ['codex','agy'], windows = ['5h','weekly'];
const el = (tag, cls='', text=null) => {
  const x=document.createElement(tag);
  if(cls) x.className=cls;
  if(text!=null) x.textContent=text;
  return x;
};
function icon(name,small=false) {
  const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg');
  svg.setAttribute('class',small?'icon small':'icon');
  svg.setAttribute('aria-hidden','true');
  const use=document.createElementNS(ns,'use');
  use.setAttribute('href','#i-'+name);
  svg.append(use);
  return svg;
}
function btn(label, handler, cls='') {
  const b=el('button',cls,label);
  b.type='button';
  b.onclick=handler;
  return b;
}
function emblem(key) {
  const x=el('span','emblem '+key);
  x.append(icon(names[key]?key:'system'));
  return x;
}
const basename=path => (path||'').split(/[\\/]/).pop();
const dateText=t => String(t||'').replace('T',' ').slice(5,16);
const pad=n=>String(n).padStart(2,'0');
const canEdit=()=>!loginBusy&&(!state.busy||state.paused||['ERROR','QUOTA_WAIT','PAUSED'].includes(state.phase));
const canAppend=()=>!!state.task_id&&!state.retry_job&&!loginBusy&&
  ['PAUSED','ERROR','DONE','QUOTA_WAIT','STOPPED','MANUAL','HISTORY'].includes(state.phase);
const currentTask=()=>archived?archived.task_id:state.task_id;
let state={}, config, archived=null, historyItems=[], view='chat', pending=false;
let pages=[0], renderedTask, rev, inFlight=0, firstRun=true;
let toastTimer, dialogAction, loginBusy=false, loading=false;
async function call(method,args={}) {
  const value=await window.pywebview.api.call(method,args);
  if(!value.ok) throw new Error(value.error || '操作失败，请稍后重试。');
  return value.data;
}
function tell(text) {
  if($('modal').open) { $('error').textContent=text; return; }
  clearTimeout(toastTimer);
  $('toast').textContent=text;
  $('toast').hidden=false;
  toastTimer=setTimeout(()=>$('toast').hidden=true,5000);
}
function fault(error) { tell(error.message||String(error)); }
window.addEventListener('unhandledrejection',e=>{ e.preventDefault(); fault(e.reason); });

function selectors(key,field) {
  const wrap=el('label','select-wrap'+(field==='model'?' push':''));
  const item=el('select');
  item.id=key+'-'+field;
  item.setAttribute('aria-label',names[key]+(field==='model'?' 模型':' Effort'));
  item.onchange=async()=>{
    if(pending) return renderSelectors();
    const next=structuredClone(config);
    next[key][field]=item.value;
    if(field==='model'&&!tiers(next[key]).includes(next[key].effort)) next[key].effort='';
    try { await run(async()=> { config=await call('configure',{config:next}); }); }
    finally { renderSelectors(); }
  };
  wrap.append(item,icon('down',true));
  return wrap;
}
function makeHeader() {
  for(const key of providers) {
    const box=el('div','provider '+key), top=el('div','provider-top');
    const badge=btn('空闲',openSettings,'badge');
    badge.id=key+'-status';
    top.append(emblem(key),el('b','',names[key]),badge,selectors(key,'model'),selectors(key,'effort'));
    const row=el('div','quota');
    for(const w of windows) {
      const metric=btn('',openSettings,'metric'), text=el('span','metric-top');
      metric.id=key+'-'+w;
      text.append(el('span','',w==='5h'?'5h':'Weekly'),el('b'),el('span','push clip'));
      const track=el('span','track');
      track.append(el('span'));
      metric.append(text,track);
      row.append(metric);
    }
    box.append(top,row);
    $('providers').append(box);
  }
}
const tiers=cfg=>cfg.model_efforts?.[cfg.model||cfg.default_model]||[];
function renderSelectors() {
  for(const key of providers) for(const field of ['model','effort']) {
    const item=$(key+'-'+field), cfg=config[key];
    const values=field==='model'?new Set(['',...cfg.models,cfg.model]):['',...tiers(cfg)];
    item.replaceChildren();
    for(const value of values) item.add(new Option(value||'CLI 默认',value));
    item.value=cfg[field]||'';
    item.title=field==='model'?('模型 · '+(item.value||cfg.default_model||'CLI 默认')):
      'Effort · '+(tiers(cfg).join(' / ')||'此模型未公布可调档位，使用 CLI 默认值');
  }
}
function updateProvider(key) {
  const active=state.provider===key, missing=!state.paths?.[key], badge=$(key+'-status');
  const blocked=state.quota?.[key]?.blocked_until>Date.now()/1000;
  const label=active?(titles[state.phase]||state.phase):missing?'待配置':blocked?'额度已用完':'空闲';
  badge.textContent=label;
  badge.title=(state.paths?.[key]||'未找到可执行文件')+' · 点击配置';
  badge.className='badge'+(missing||blocked||active&&state.paused?' warn':active?' run':'');
  for(const field of ['model','effort']) $(key+'-'+field).disabled=pending||!canEdit();
  if(!tiers(config[key]).length) $(key+'-effort').disabled=true;
  const quota=state.quota?.[key]||{}, syncError=state.sync_errors?.[key];
  for(const w of windows) {
    const m=$(key+'-'+w), metric=state.quota?.[key]?.[w]||{};
    const {remaining,reset,source,calls=0,tokens=0}=metric;
    const percent=remaining==null?(quota.synced?'未提供':'—'):
      remaining>0&&remaining<1?'<1%':Math.round(remaining)+'%';
    const d=new Date(reset*1000);
    const when=reset?(w==='weekly'||d.toDateString()!==new Date().toDateString()?(d.getMonth()+1)+'/'+d.getDate()+' ':'')+pad(d.getHours())+':'+pad(d.getMinutes()):'';
    m.querySelector('b').textContent=percent;
    m.querySelector('b').dataset.source=source;
    m.querySelector('.push').textContent=source==='native'?
      (syncError?'上次同步':when?when+' 重置':'官方额度'):
      source==='manual'?'手动校准':remaining!=null?'本地估算':
      syncError?'同步失败':quota.synced?'':state.syncing?'同步中':'待同步';
    const fill=m.querySelector('.track span');
    fill.className=remaining==null?'unknown':'';
    fill.style.width=remaining==null?'':Math.min(100,Math.max(0,remaining))+'%';
    fill.style.backgroundColor=remaining!=null&&remaining<=10?'var(--amber)':'';
    const sourceText=remaining==null?(quota.synced?'该账户未提供这一周期的比例':'待同步'):
      ({native:'CLI 返回',local:'本地估算',manual:'手动校准'}[source]||'待同步');
    const detail=remaining==null?'未获得剩余比例':'剩余 '+percent;
    m.title=names[key]+' · '+(w==='5h'?'5 小时':'7 天')+' · '+detail+'（'+sourceText+'）\n'+
      (quota.group?quota.group+'\n':'')+(quota.synced?'上次同步 '+new Date(quota.synced*1000).toLocaleString()+'\n':'')+
      (syncError?syncError+'\n':'')+'本地 '+calls+' 次调用 · '+tokens.toLocaleString()+' tokens\n'+
      (when?'预计重置 '+d.toLocaleString():'重置时间未知')+'\n点击设置套餐上限和校准值';
    m.setAttribute('aria-label',m.title);
  }
}
let chatOffset=0, projectOnly=false, chatTicket=0;
function showPanel(chats) {
  $('snapshots').hidden=chats;
  $('threads').hidden=$('scope').hidden=!chats;
  for(const [id,on] of [['showThreads',chats],['showSnaps',!chats]]) {
    $(id).classList.toggle('selected',on);
    $(id).setAttribute('aria-pressed',String(on));
  }
}
function dateGroup(iso) {
  const now=new Date(), d=new Date(iso);
  const day=x=>Date.UTC(x.getFullYear(),x.getMonth(),x.getDate());
  const ago=(day(now)-day(d))/86400000;
  return ago<=0?'今天':ago===1?'昨天':ago<7?'过去 7 天':'更早';
}
function toChat(id='') {
  if(pending||state.busy) return;
  run(async()=>{
    if(id) await call('open_chat',{task_id:id});
    else { await call('new_chat'); chatOffset=0; }
    archived=null;
    renderedTask=undefined;
    $('mode').value='auto';
    $('prompt').value='';
    showPanel(true);
    switchView('chat');
  }).then(()=>$('prompt').focus());
}
async function drawChats(offset=chatOffset) {
  const ticket=++chatTicket, nav=$('threads');
  if(!state.root) projectOnly=false;
  $('filterRoot').disabled=!state.root;
  $('filterRoot').textContent=projectOnly?'当前项目':'全部项目';
  $('filterRoot').title=projectOnly?'切换到全部项目':'只看已选项目';
  const result=await call('chats',{offset,root:projectOnly?state.root:''});
  if(ticket!==chatTicket) return;
  if(!result.items.length&&offset) return drawChats(0);
  chatOffset=offset;
  const nodes=[];
  if(offset) nodes.push(btn('较新的对话',()=>drawChats(offset-30),'chat-page'));
  let group='';
  for(const item of result.items) {
    const label=dateGroup(item.updated);
    if(label!==group) nodes.push(el('div','chat-group',group=label));
    const current=!archived&&item.id===state.task_id;
    const button=btn('',()=>current?switchView('chat'):toChat(item.id),'record'+(current?' selected':''));
    const body=el('span','grow');
    body.append(el('span','clip',item.title||'未命名对话'),
      el('small','clip',(basename(item.root)||'旧版对话')+' · '+dateText(item.updated)));
    button.append(icon('chat',true),body);
    button.title=item.title+'\n'+(item.root||'旧版对话 · 仅供查看');
    button.disabled=state.busy&&!current;
    nodes.push(button);
  }
  if(result.more) nodes.push(btn('更早的对话',()=>drawChats(offset+30),'chat-page'));
  if(!nodes.length) {
    const info=el('div','empty');
    info.append(icon('chat'),el('strong','','暂无对话'),'发送的任务会自动保存在这里');
    nodes.push(info);
  }
  nav.replaceChildren(...nodes);
}
function drawHistory() {
  const nav=$('snapshots');
  nav.replaceChildren();
  $('historyCount').textContent=historyItems.length+' / 10';
  if(!historyItems.length) {
    const info=el('div','empty');
    info.append(icon('snap'),el('strong','','暂无快照'),'任务通过审查后自动保存');
    nav.append(info);
  }
  for(const snap of historyItems) {
    const item=btn('',()=>selectTask(snap),'record'+(snap.name===archived?.name?' selected':''));
    const text=el('span','grow');
    text.append(el('span','clip',snap.name.replace(/^\d{8}_/,'')),
      el('small','clip',dateText(snap.time)+' · '+basename(snap.root)));
    item.append(icon('snap',true),text);
    item.title=snap.name+'\n'+snap.root+'\n'+snap.prompt;
    nav.append(item);
  }
}
function selectTask(snap) {
  archived=snap;
  renderedTask=undefined;
  drawHistory();
  drawChats();
  updateControls();
  loadView();
}
function updateControls() {
  if(!config) return;
  const {phase,root,busy,paused,manual}=state;
  const editable=canEdit(), bind=pending||busy, looking=!!archived;
  providers.forEach(updateProvider);
  $('newChat').disabled=bind;
  $('mode').disabled=looking||pending||loginBusy||busy&&!paused;
  $('quotaAlert').hidden=!state.alerts?.length;
  $('quotaAlert').textContent=(state.alerts||[]).join('　·　');
  const detached=!!state.task_id&&!root;
  $('chatProject').hidden=looking||!detached;
  $('chatProject').firstElementChild.textContent=state.chat_root?'只读浏览 · '+state.chat_root:'旧版对话 · 原目录未知，仅供查看';
  $('chatProject').title=state.chat_root||'';
  $('useProject').hidden=!state.chat_root;
  const stamps=providers.map(p=>state.quota?.[p]?.synced||0);
  const errors=Object.values(state.sync_errors||{});
  const latest=Math.max(...stamps);
  const clock=latest?new Date(latest*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'';
  $('quotaTime').textContent=state.syncing&&(!latest||state.catalog_sync)?'正在同步两端额度…':errors.length?errors.join(' · '):
    latest?'上次同步 '+clock:'等待同步';
  $('quotaTime').title=errors.join('\n')||providers.map((key,i)=>names[key]+' · '+(stamps[i]?new Date(stamps[i]*1000).toLocaleString():'未同步')).join('\n');
  $('quotaTime').classList.toggle('warn',!!errors.length);
  $('syncQuota').disabled=pending||loginBusy||(state.syncing&&state.catalog_sync)||(busy&&!paused);
  $('syncQuota').title='查询两端官方额度和模型';
  $('live').classList.toggle('selected',!looking);
  $('phase').textContent=state.pending?'暂停中':titles[phase]||phase;
  $('round').textContent=!looking&&state.mode!=='auto'&&state.task_id?'仅 '+names[state.mode]:!looking&&state.round?'第 '+state.round+' / '+config.max_rounds+' 轮':'';
  $('projectName').textContent=basename(root)||'选择项目目录';
  $('folder').title=root||'选择项目文件夹';
  $('folder').disabled=$('typePath').disabled=bind;
  $('snapshot').disabled=!root||pending||looking||loginBusy||busy&&phase!=='PAUSED';
  $('settings').disabled=pending;
  if($('pick').dataset.root!==(root||'')) {
    $('pick').dataset.root=root||'';
    $('pick').replaceChildren(icon(root?'chat':'folder'),root?'输入任务':'选择项目目录');
  }
  $('pick').disabled=bind;
  $('onboarding').textContent=root?'项目已就绪，描述你希望完成的任务':'选择项目目录，描述你想实现的改动';
  $('historyBanner').hidden=!looking;
  if(looking) {
    $('snapshotName').textContent=archived.name;
    $('snapshotRoot').textContent=archived.root;
    const same=archived.root.toLowerCase()===(root||'').toLowerCase();
    $('restore').disabled=bind||!same;
    $('restore').title=same?'将项目文件恢复到快照状态':'请先选择此快照的原项目目录';
  }
  $('pause').disabled=pending||!busy||paused||state.pending||!steps[phase];
  $('resume').disabled=pending||!busy||manual||!editable;
  $('stop').disabled=pending||!busy||['STOPPING','RESTORING'].includes(phase);
  $('approve').hidden=$('revise').hidden=!manual||looking;
  $('approve').disabled=$('revise').disabled=pending;
  $('pause').title=looking?'在检查点暂停当前任务':'在当前步骤结束后暂停';
  $('resume').title=looking?'继续当前任务':'继续执行或重试当前步骤';
  $('stop').title='终止当前任务和子进程';
  const message=manual&&looking?'请返回当前任务，阅读审查结果。':
    manual&&!state.error?'审查结果无法自动判定，请阅读原文并选择下一步。':
    loginBusy?'正在等待 Antigravity 浏览器授权…':
    state.pending?'本步骤完成后将暂停。':
    phase==='PAUSED'?'任务已暂停。可追加指令，或点击继续。':
    phase==='QUOTA_WAIT'?'已触发限额。':'';
  const note=[message,state.error].filter(Boolean).join('\n');
  $('notice').hidden=!note;
  $('alertText').textContent=note;
  const until=state.quota?.[state.provider]?.blocked_until||0;
  const t=Math.max(0,Math.ceil(until-Date.now()/1000));
  $('countdown').textContent=phase!=='QUOTA_WAIT'?'':t?
    '预计 '+Math.floor(t/3600)+' 小时 '+pad(Math.floor(t/60)%60)+' 分 '+pad(t%60)+' 秒后可重试':'可点击继续重试';
  const follow=canAppend();
  $('prompt').disabled=looking||detached||pending||loginBusy||busy&&!follow;
  $('prompt').placeholder=detached?'选择原项目后可继续对话':looking?'正在浏览快照，返回当前任务后可发送指令':
    follow?'追加指令，进一步完善当前任务…':busy?'协作进行中，暂停后可追加指令…':'描述任务、问题或想要实现的功能…';
  $('fresh').hidden=phase!=='DONE'||looking||loginBusy;
  $('send').firstChild.nodeValue=follow?'追加':'发送';
  updateSend();
}
function updateSend() {
  $('fresh').disabled=$('send').disabled=$('prompt').disabled||!$('prompt').value.trim();
}
function switchView(next) {
  view=next;
  const chat=next==='chat';
  $('chat').hidden=!chat;
  $('changes').hidden=chat;
  for(const [id,active] of [['showChat',chat],['showChanges',!chat]]) {
    $(id).classList.toggle('active',active);
    $(id).setAttribute('aria-pressed',String(active));
  }
  loadView();
}
async function refresh(tick=false) {
  const ticket=++inFlight;
  try {
    if(!config) {
      config=await call('config');
      renderSelectors();
    }
    const next=await call('state',{tick});
    if(ticket!==inFlight) return;
    if(next.storage_error) {
      if(!$('modal').open) await openStorage(next.storage_error);
      if(next.busy) {
        $('stop').disabled=false;
        $('notice').hidden=false;
        $('alertText').textContent='记录路径失效，请先终止当前任务，再重新指定路径。';
      }
      return;
    }
    if(next.catalog_rev!==state.catalog_rev&&state.catalog_rev!==undefined) {
      config=await call('config');
      if(ticket!==inFlight) return;
      renderSelectors();
    }
    const changed=firstRun||next.rev!==rev||next.task_id!==state.task_id||next.root!==state.root;
    if(next.task_id!==state.task_id||next.mode!==state.mode) $('mode').value=next.mode||'auto';
    if(next.root!==state.root) chatOffset=0;
    state=next;
    updateControls();
    if(changed) {
      const snaps=await call('history');
      if(ticket!==inFlight) return;
      historyItems=snaps;
      if(archived&&!historyItems.some(x=>x.name===archived.name)) {
        archived=null;
        updateControls();
      }
      drawHistory();
      await Promise.all([drawChats(),loadView()]);
      if(ticket===inFlight) {
        rev=next.rev;
        firstRun=false;
      }
    }
  } catch(error) { fault(error); }

}
async function run(action) {
  if(pending) return;
  pending=true;
  updateControls();
  try { await action(); }
  catch(e) { fault(e); }
  finally {
    pending=false;
    await refresh();
  }
}

// The timeline keeps one page, preserving expanded output while live rows arrive.
let viewTicket=0, patchTicket=0, selectedPatch='', cachedChanges='';
function outputDetails(id) {
  const details=el('details','raw'), content=el('pre'), controls=el('div','page');
  const pageNo=el('span','push');
  let page=0, requested=0;
  const previous=btn('上一页',()=>display(page-1));
  const next=btn('下一页',()=>display(page+1));
  controls.append(previous,next,pageNo);
  details.append(el('summary','','原始 CLI 输出'),content,controls);
  async function display(index) {
    const request=++requested;
    previous.disabled=next.disabled=true;
    content.textContent='正在读取…';
    try {
      const data=await call('raw',{id,page:index});
      if(request!==requested) return;
      page=index;
      content.textContent=data.text||'暂无输出';
      content.scrollTop=0;
      previous.disabled=page===0;
      next.disabled=!data.more;
      pageNo.textContent='第 '+(page+1)+' 页';
    } catch(e) { content.textContent=e.message; }
  }
  details.ontoggle=()=>{
    if(details.open) display(page);
    else { requested++; content.textContent=''; }
  };
  return details;
}
function messageBody(item) {
  const fallback=()=>el('div','body',item.body);
  if(item.phase!=='AG_REVIEWING'||item.role!=='agy') return fallback();
  try {
    const parsed=JSON.parse(item.body.trim().replace(/^```(?:json)?\s*/i,'').replace(/\s*```$/,''));
    if(!['APPROVED','REVISE'].includes(parsed.verdict)||typeof parsed.summary!=='string'||
        !Array.isArray(parsed.issues)||!parsed.issues.every(i=>['high','medium','low'].includes(i.severity)
        &&['file','comment','suggestion'].every(k=>typeof i[k]==='string')
        &&['string','number'].includes(typeof i.line))) return fallback();
    const body=el('div','body verdict');
    const approved=parsed.verdict==='APPROVED';
    body.append(el('strong',approved?'added':'modified',approved?'通过审查':'需要修改'),'　'+parsed.summary);
    if(parsed.issues.length) {
      const d=el('details','raw');
      d.append(el('summary','',parsed.issues.length+' 条审查意见'),...parsed.issues.map(issueNode));
      body.append(d);
    }
    return body;
  } catch { return fallback(); }
}
function eventRow(item) {
  const article=el('article','event'), box=el('div','grow'), meta=el('div','meta');
  article.dataset.id=item.id;
  meta.append(el('b','',names[item.role]||item.role));
  if(item.role!=='user') {
    const step=steps[item.phase]||titles[item.phase]||'';
    meta.append(el('span','',step+(item.round?' · 第 '+item.round+' 轮':'')));
  }
  meta.append(el('time','push',dateText(item.time)));
  box.append(meta,messageBody(item));
  if(item.raw) box.append(outputDetails(item.id));
  article.append(emblem(item.role),box);
  return article;
}
async function showTimeline(task_id,ticket,reset) {
  const box=$('timeline'), list=$('events');
  const data=await call('timeline',{task_id,before:pages.at(-1),thread:!archived});
  if(ticket!==viewTicket) return;
  const bottom=box.scrollHeight-box.scrollTop-box.clientHeight<55;
  const seen=new Map(Array.from(list.children,node=>[node.dataset.id,node]));
  const nodes=data.items.map(item=>{
    const prev=seen.get(String(item.id));
    if(!prev) return eventRow(item);
    // Message records are immutable after insertion.
    return prev;
  });
  list.replaceChildren(...nodes);
  $('earlier').hidden=!data.more||!data.items.length;
  $('earlier').onclick=()=>{ pages.push(data.items[0].id); loadView(true); };
  $('later').hidden=pages.length===1;
  $('later').onclick=()=>{ pages.pop(); loadView(true); };
  if(!nodes.length) list.append(el('div','empty','暂无对话记录'));
  if(bottom||reset) box.scrollTop=box.scrollHeight;
}
function issueNode(x) {
  const box=el('div','issue');
  const severity={high:'高',medium:'中',low:'低'}[x.severity]||'未分级';
  box.append(el('b',x.severity,severity+' · '+(x.file||'项目')+(x.line?'  第 '+x.line+' 行':'')));
  box.append(el('p','',x.comment));
  if(x.suggestion) box.append(el('p','muted','建议：'+x.suggestion));
  return box;
}
const normalized=path=>String(path||'').replaceAll('\\','/').replace(/^\.\//,'').toLowerCase();
async function openPatch(group,file,button) {
  const ticket=++patchTicket;
  const path=file?.path, detail=!!file;
  selectedPatch=JSON.stringify([group.round,path]);
  $('tree').querySelector('.selected')?.classList.remove('selected');
  button.classList.add('selected');
  const title='第 '+group.round+' 轮  /  '+(path||'全部审查意见');
  $('diffTitle').textContent=$('diffTitle').title=title;
  const issues=(group.issues||[]).filter(x=>!detail||normalized(x.file)===normalized(path));
  $('issues').replaceChildren(...issues.map(issueNode));
  const box=$('patch');
  box.textContent=detail?'  正在读取差异…':'';
  $('diffBody').scrollTo(0,0);
  if(!detail) return;
  try {
    const diff=await call('diff',{task_id:currentTask(),round:group.round,path});
    if(ticket!==patchTicket) return;
    const fragment=document.createDocumentFragment();
    // Group runs of equally colored lines to keep large patches inexpensive.
    const lines=(diff||'无可显示的文本差异').split('\n');
    let last, node;
    for(const line of lines) {
      const cls=line.startsWith('@@')?'hunk':line.startsWith('+')?'added':line.startsWith('-')?'deleted':'';
      if(last!==cls) {
        last=cls;
        node=el('span',cls);
        fragment.append(node);
      } else node.append('\n');
      node.append(line);
    }
    box.replaceChildren(fragment);
  } catch(e) { if(ticket===patchTicket) box.textContent=e.message; }
}
function groupTree(group,first) {
  const section=el('details');
  section.open=first;
  section.append(el('summary','','第 '+group.round+' 轮 · '+group.files.length+' 个文件'));
  const folders=new Map([['',section]]);
  let match;
  function addFile(file,parent,label) {
    const action=btn('',()=>openPatch(group,file,action));
    action.append(icon(file?'file':'chat',true),el('span','clip',label));
    action.title=file?.path||label;
    if(file) action.append(el('span','push '+file.status,({modified:'M',added:'A',deleted:'D'})[file.status]));
    parent.append(action);
    if(selectedPatch===JSON.stringify([group.round,file?.path])) match=action;
  }
  if(group.issues?.length) addFile(null,section,'审查意见 · '+group.issues.length);
  for(const file of group.files) {
    const parts=file.path.replaceAll('\\','/').split('/'), leaf=parts.pop();
    let parent=section, key='';
    for(const piece of parts) {
      key+='/'+piece;
      if(!folders.has(key)) {
        const dir=el('details');
        dir.append(el('summary','',piece));
        dir.open=true;
        parent.append(dir);
        folders.set(key,dir);
      }
      parent=folders.get(key);
    }
    addFile(file,parent,leaf);
  }
  if(match) { section.open=true; match.classList.add('selected'); }
  return section;
}
async function showChanges(task_id,ticket) {
  const groups=(await call('changes',{task_id})).slice().sort((a,b)=>b.round-a.round);
  if(ticket!==viewTicket) return;
  const hash=JSON.stringify(groups);
  if(hash===cachedChanges) return;
  cachedChanges=hash;
  const count=groups[0]?.files.length||0;
  $('fileCount').textContent=count;
  $('fileCount').hidden=!count;
  const empty=!groups.some(x=>x.files.length||x.issues?.length);
  $('noChanges').hidden=!empty;
  $('tree').hidden=$('review').hidden=empty;
  $('tree').replaceChildren(...groups.map((x,i)=>groupTree(x,i===0)));
  $('issues').replaceChildren();
  $('patch').textContent='';
  $('diffTitle').textContent='选择左侧文件查看 Unified Diff';
  $('tree').querySelector('.selected')?.click();
}
async function loadView(reset=false) {
  const taskId=currentTask(), ticket=++viewTicket;
  if(renderedTask!==taskId||!taskId) {
    renderedTask=taskId;
    pages=[0];
    $('events').replaceChildren();
    $('tree').replaceChildren();
    $('issues').replaceChildren();
    $('patch').textContent='';
    $('noChanges').hidden=false;
    $('fileCount').hidden=$('tree').hidden=$('review').hidden=true;
    cachedChanges=selectedPatch='';
    patchTicket++;
    reset=true;
  }
  $('welcome').hidden=!!taskId;
  $('timeline').hidden=!taskId;
  if(!taskId) return;
  if(view==='chat') await showTimeline(taskId,ticket,reset);
  else await showChanges(taskId,ticket);
}

function dialog(title,content,action,confirm='确定',danger=false,wide=false) {
  if($('modal').open||!config) return;
  $('toast').hidden=true;
  $('dialogTitle').textContent=title;
  $('fields').replaceChildren(...content);
  $('submit').textContent=confirm;
  $('submit').classList.toggle('danger',danger);
  $('modal').classList.toggle('wide',wide);
  $('error').textContent='';
  dialogAction=action;
  $('modal').showModal();
  $('fields').scrollTop=0;
}
function formBusy(value) {
  loading=value;
  for(const id of ['close','cancel','submit']) $(id).disabled=value;
  $('fields').inert=value;
}
$('form').onsubmit=async e=>{
  e.preventDefault();
  if(loading) return;
  formBusy(true);
  try {
    await dialogAction();
    $('modal').close();
    await refresh();
  } catch(e) { fault(e); }
  finally { formBusy(false); }
};
$('modal').oncancel=e=>{ if(loading) e.preventDefault(); };
$('close').onclick=$('cancel').onclick=()=>$('modal').close();

function line(id,label,value,placeholder='') {
  const wrapper=el('div'),input=el('input'),text=el('label','',label);
  text.htmlFor=input.id=id;
  input.value=value||'';
  input.placeholder=placeholder;
  input.autocomplete='off';
  input.spellcheck=false;
  wrapper.append(text,input);
  return wrapper;
}
function numeric(id,title,value,max=1e15) {
  const input=el('input');
  input.id=id;
  input.type='number';
  input.value=value??'';
  input.placeholder='未设置';
  input.max=max;
  input.min=0;
  input.setAttribute('aria-label',title);
  return input;
}
const split=value=>[...new Set(value.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean))];
function providerFields(key) {
  const cfg=config[key], box=el('div','block');
  const title=el('div','section-name '+key);
  title.append(emblem(key),names[key]);
  const input=line(key+'Path','CLI 路径（留空自动查找）',cfg.path,state.paths[key]||'选择 .exe、.cmd 或 .bat 文件');
  const path=input.lastChild, row=el('div','field-row');
  const choose=btn('浏览',async()=>{
    const result=await call('file');
    if(result) path.value=result;
  },'outline');
  row.append(path,choose);
  input.append(row);
  box.append(title,input);
  if(key==='agy') {
    const status=el('p','note',loginBusy?'正在等待浏览器授权…':'使用 Windows 当前用户的 CLI 登录。选择项目后可检查登录或重新授权。');
    const login=btn('登录 Antigravity',async()=>{
      if(loginBusy) return;
      if(path.value.trim()!==cfg.path) { tell('请先保存新路径，再打开设置登录。'); return; }
      login.disabled=loginBusy=true;
      status.textContent='请在浏览器完成授权，最多等待 3 分钟。';
      try {
        const result=await call('login');
        status.textContent=result;
        if(!status.isConnected||!$('modal').open) tell(result);
      } catch(e) { fault(e); }
      finally {
        loginBusy=false;
        const current=$('login');
        if(current) current.disabled=!state.root||!canEdit();
      }
    },'outline');
    login.id='login';
    login.disabled=loginBusy||!state.root||!canEdit();
    row.append(login);
    box.append(status);
  }
  box.append(line(key+'Models','模型列表（逗号分隔）',cfg.models.join(', '),'留空时仅使用 CLI 默认模型'));
  const table=el('div','limits');
  for(const str of ['周期','调用上限','Token 上限','校准剩余 %']) table.append(el('span','',str));
  for(const w of windows) {
    const lim=cfg.limits[w], id=key+w;
    const percent=numeric(id+'remaining',id+' 剩余百分比',lim.remaining,100);
    percent.step='any';
    percent.oninput=()=>{percent.dataset.edited='1';};
    table.append(el('span','',w==='5h'?'5h':'Weekly'),
      numeric(id+'calls',id+' 调用上限',lim.calls),numeric(id+'tokens',id+' Token 上限',lim.tokens),percent);
  }
  box.append(table);
  return box;
}
async function openStorage(error='') {
  const current=await call('storage');
  if($('modal').open) $('modal').close();
  const content=[el('p',error?'warn':'',error||'请选择已存在且可写的本地文件夹。更改路径会复制现有记录，旧位置的文件将保留为备份。')];
  const labels={chats:'聊天记录、原始输出和差异',logs:'运行日志',history:'项目快照',quota:'额度记录'};
  for(const [key,label] of Object.entries(labels)) {
    const field=line('dir-'+key,label,current.paths[key],'选择文件夹或填写绝对路径');
    const row=el('div','field-row'),input=field.lastChild;
    row.append(input,btn('浏览…',async()=>{
      const folder=await call('storage_folder');
      if(folder) input.value=folder;
    },'outline'));
    field.append(row);
    content.push(field);
  }
  content.push(el('p','note','聊天记录按最近活动保留 30 天。快照单独保留最近 10 份。请选择空文件夹接收复制的记录，原盘离线时请先连接原盘以保留历史。'));
  dialog('记录存放位置',content,async()=>{
    const paths={};
    for(const key of Object.keys(labels)) paths[key]=$('dir-'+key).value.trim();
    try { await call('save_storage',{paths}); }
    catch(err) {
      const kind=Object.keys(labels).find(key=>err.message.includes(labels[key].split('、')[0]));
      if(kind) {
        const field=$('dir-'+kind);
        field.setAttribute('aria-invalid','true');
        field.oninput=()=>field.removeAttribute('aria-invalid');
        setTimeout(()=>field.focus(),0);
      }
      throw err;
    }
    firstRun=true;
  },'保存路径',false,true);
}
function openSettings() {
  if(!config||pending) return;
  const general=el('div','block');
  general.append(el('div','section-name','任务与快照'));
  const rounds=line('maxRounds','最大审查轮数（1–100）',config.max_rounds);
  Object.assign(rounds.lastChild,{type:'number',min:1,max:100,required:true});
  general.append(rounds,line('excludes','排除目录（逗号分隔）',config.excludes.join(', ')));
  const hint=el('p','','顶部显示官方剩余额度。未提供的周期可设置本地上限或手动校准，0 代表不限。Effort 按模型切换，未公布档位时沿用 CLI 默认值。');
  const storage=el('div','storage-link');
  storage.append(el('span','grow','聊天记录、运行日志、项目快照和额度记录'),
    btn('记录存放位置',()=>openStorage(),'outline'));
  storage.lastChild.disabled=state.busy;
  storage.lastChild.title=state.busy?'结束任务后可更改存储路径':'查看或修改各项记录的存放文件夹';
  const sections=[storage,hint,...providers.map(providerFields),general];
  if(!canEdit()) {
    sections.unshift(el('p','warn','任务执行中，请暂停后修改设置。'));
    sections.forEach(section=>section.querySelectorAll('input,button').forEach(x=>x.disabled=true));
  } else if(state.busy) {
    general.querySelector('#excludes').disabled=true;
  }
  dialog('设置',sections,async()=>{
    const next=structuredClone(config);
    next.max_rounds=Number($('maxRounds').value);
    next.excludes=split($('excludes').value);
    for(const key of providers) {
      const cfg=next[key];
      cfg.path=$(key+'Path').value.trim();
      cfg.models=split($(key+'Models').value);
      if(!cfg.models.includes(cfg.model)) cfg.model='';
      if(!tiers(cfg).includes(cfg.effort)) cfg.effort='';
      for(const w of windows) {
        const lim=cfg.limits[w],id=key+w;
        lim.calls=Number($(id+'calls').value);
        lim.tokens=Number($(id+'tokens').value);
        const p=$(id+'remaining');
        if(p.dataset.edited) {
          lim.remaining=p.value===''?null:Number(p.value);
          lim.at=p.value===''?0:Math.floor(Date.now()/1000);
        }
      }
    }
    config=await call('configure',{config:next});
    renderSelectors();
  },'保存设置',false,true);
  $('submit').disabled=!canEdit();
}
function selectFolder() {
  run(async()=>{
    const root=await call('folder');
    if(root&&root!==state.root) { $('prompt').value=''; archived=null; showPanel(true); }
  });
}
function submitPrompt(fresh=false) {
  const text=$('prompt').value.trim();
  if(!text||pending||$('send').disabled) return;
  if(!state.root) { tell('请选择项目目录，然后再次发送。'); selectFolder(); return; }
  run(async()=>{
    const follow=!fresh&&canAppend();
    await call(follow?'append':'start',{prompt:text,mode:$('mode').value});
    chatOffset=0;
    showPanel(true);
    $('prompt').value='';
    pages=[0];
    switchView('chat');
  });
}
$('showThreads').onclick=()=>showPanel(true);
$('showSnaps').onclick=()=>showPanel(false);
$('filterRoot').onclick=()=>{projectOnly=!projectOnly;drawChats(0);};
$('newChat').onclick=()=>toChat();
$('useProject').onclick=()=>run(()=>call('select',{root:state.chat_root}));
$('showChat').onclick=()=>switchView('chat');
$('showChanges').onclick=()=>switchView('changes');
$('settings').onclick=openSettings;
$('syncQuota').onclick=()=>run(()=>call('sync_quota'));
$('typePath').onclick=()=>{
  dialog('指定项目目录',[line('root','完整文件夹路径',state.root,'例如 E:\\Projects\\MyApp')],async()=>{
    const root=await call('select',{root:$('root').value.trim()});
    if(root!==state.root) { $('prompt').value=''; archived=null; showPanel(true); }
  },'选择目录');
  $('root').focus();
};
$('folder').onclick=selectFolder;
$('pick').onclick=()=>state.root?$('prompt').focus():selectFolder();
$('live').onclick=$('back').onclick=()=>selectTask(null);
$('snapshot').onclick=()=>{
  const hint=el('p','','仅保留最近 10 个快照。超出时将删除最早的快照。\n'+state.root);
  dialog('保存快照',[hint,line('title','简短说明','','例如 修复登录超时')],async()=>{
    await call('snapshot',{title:$('title').value.trim()||'手动快照'});
    firstRun=true;
  },'保存快照');
  $('title').focus();
};
$('restore').onclick=()=>{
  const {name,root}=archived;
  dialog('确认恢复快照？',[
    el('p','',name+'\n'+root),
    el('p','warn','将覆盖当前项目，并删除快照中不存在的未排除文件。建议先保存当前快照。')
  ],async()=>{
    if(state.root.toLowerCase()!==root.toLowerCase()) throw new Error('请先选择快照的原目录。');
    await call('restore',{name});
    archived=null;
    firstRun=true;
  },'确认恢复',true);
};
$('prompt').oninput=updateSend;
$('prompt').onkeydown=e=>{
  if(!e.isComposing&&!e.repeat&&e.ctrlKey&&e.key==='Enter') {
    e.preventDefault();
    submitPrompt();
  }
};
document.addEventListener('keydown',e=>{
  if(!e.isComposing&&e.ctrlKey&&e.key.toLowerCase()==='n'&&!$('modal').open) {
    e.preventDefault();
    toChat();
  }
  if(!e.isComposing&&e.ctrlKey&&e.key===','&&!$('modal').open) {
    e.preventDefault();
    openSettings();
  }
});
$('send').onclick=()=>submitPrompt();
$('fresh').onclick=()=>submitPrompt(true);
$('pause').onclick=()=>run(()=>call('pause'));
$('resume').onclick=()=>run(()=>call('resume'));
$('stop').onclick=()=>dialog('终止当前任务？',[el('p','','将停止正在运行的子进程。已经写入的文件变更会保留。')],()=>call('stop'),'终止任务',true);
$('revise').onclick=()=>run(()=>call('judge',{verdict:'REVISE'}));
$('approve').onclick=()=>dialog('人工判定通过？',[el('p','','将接受当前修改，保存快照并结束任务。')],()=>call('judge',{verdict:'APPROVED'}),'通过并保存');
makeHeader();
let initialized=false;
function connect() {
  if(initialized) return;
  initialized=true;
  refresh();
  setInterval(()=>{ if(!pending&&!loading) refresh(true); },5000);
}
if(window.pywebview?.api?.call) connect();
else window.addEventListener('pywebviewready',connect,{once:true});
setTimeout(()=>{ if(!initialized) tell('未连接到桌面程序，请重新打开编排器。'); },8000);
