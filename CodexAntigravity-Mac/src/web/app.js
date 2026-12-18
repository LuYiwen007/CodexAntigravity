'use strict';
(() => {
const $ = id => document.getElementById(id);
const make = (tag, cls='', text) => {
  const el=document.createElement(tag);
  if(cls) el.className=cls;
  if(text!=null) el.textContent=text;
  return el;
};
const paths={
  folder:'M3 19V6a2 2 0 012-2h5l3 3h6a2 2 0 012 2v10a1 1 0 01-1 1H4a1 1 0 01-1-1ZM3 10h18',
  edit:'M16 5l3 3M4 20l5-1L21 7a2.8 2.8 0 00-4-4L5 15l-1 5Z',
  right:'M9 5l7 7-7 7',chevron:'M6 9l6 6 6-6',back:'M10 5l-7 7 7 7M3 12h18',
  settings:'M9 3l.5-1h5l.7 2.9 2.4 1.4 2.9-.7 2 4.2-2 2.2v1.5l1.5 2.3-2.6 3.9-2.6-.9-2 1.2-.8 2H9.7L9 19.9l-2.3-1.3-2.6.8-2.2-4 1.8-2.1v-2.6L2 8.6l2.3-4L7 5.4 9 4.2Z M15.5 12a3.5 3.5 0 11-7 0 3.5 3.5 0 117 0',
  chat:'M5 4H19a2 2 0 012 2v10a2 2 0 01-2 2H9l-6 3V6a2 2 0 012-2ZM7 9h10M7 13h6',
  changes:'M5 3h10l4 4v14H5ZM14 3v5h5M8 11h5m-2.5-2.5v5M8 17h7',
  camera:'M9 4l-2 3H4a2 2 0 00-2 2v9a2 2 0 002 2h16a2 2 0 002-2V9a2 2 0 00-2-2h-3l-2-3ZM16 13a4 4 0 11-8 0 4 4 0 018 0',
  restore:'M3 4v6h6M3 10a9 9 0 119 11 9 9 0 01-8-5M12 7v6l3 2',
  plan:'M3 4h7v6H3ZM14 14h7v6h-7ZM6.5 10v5a2 2 0 002 2H14M14 5h7M14 9h4',
  review:'M18 10.5A7.5 7.5 0 113 10.5a7.5 7.5 0 1115 0ZM16 16l5 5M7.5 10.5l2 2 4-4',
  code:'M6 7l-5 5 5 5M18 7l5 5-5 5M14 4l-4 16',
  agy:'M2 19C8 18 8 5 12 5s4 13 10 14M7 17l5-4 5 4',
  codex:'M9 3L2 12l7 9M15 3l7 9-7 9M14 8l-4 8',
  history:'M2 7l10-5 10 5-10 5ZM2 12l10 5 10-5M2 17l10 5 10-5',
  pause:'M6 4h4v16H6zM14 4h4v16h-4z',play:'M6 4l14 8-14 8z',stop:'M5 5h14v14H5z',
  up:'M5 11l7-7 7 7M12 4v16',close:'M5 5l14 14M5 19L19 5',
  user:'M16 8a4 4 0 11-8 0 4 4 0 018 0M4 21a8 7 0 0116 0',
  system:'M21 12a9 9 0 11-18 0 9 9 0 0118 0M12 11v5M12 7v.5'
};
function draw(el,name){
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
  for(const [key,value] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'1.7','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'})) svg.setAttribute(key,value);
  path.setAttribute('d',paths[name]||paths.system);
  svg.append(path); el.replaceChildren(svg); return el;
}
const icon=name=>draw(make('i'),name);
function button(text,cb,cls=''){
  const b=make('button',cls,text); b.type='button'; b.onclick=cb; return b;
}
function empty(symbol,text){
  const el=make('div','empty'); el.append(icon(symbol),make('span','',text));return el;
}
const names={codex:'Codex',agy:'Antigravity',user:'你',system:'系统'};
const stages={
  AG_SOLO:'独立执行中',CODEX_SOLO:'独立执行中',IDLE:'空闲',AG_PLANNING:'规划中',CODEX_CODING:'编码中',AG_REVIEWING:'审查中',
  CODEX_REVISING:'修改中',CODEX_SELF_CHECK:'自检中',PAUSED:'已暂停',MANUAL_REVIEW:'待人工判定',
  QUOTA_WAIT:'限额等待',ERROR:'错误',DONE:'已完成',STOPPED:'已终止',SAVING:'保存中'
};
const eventStages={AG_SOLO:'独立执行',CODEX_SOLO:'独立执行',AG_PLANNING:'设计方案',CODEX_CODING:'编码',AG_REVIEWING:'审查',CODEX_REVISING:'修改',CODEX_SELF_CHECK:'自检'};
const providers=['codex','agy'], windows=['5h','weekly'];
const done=state=>['IDLE','DONE','STOPPED'].includes(state);
const paused=state=>['PAUSED','ERROR','QUOTA_WAIT'].includes(state);
const running=state=>!!eventStages[state];
const pct=n=>Math.round(n*10)/10+'%';
const stamp=(t,date=true)=>{
  if (!t) return '';
  const d=new Date(typeof t==='number'?t*1000:t);
  if(isNaN(d)) return String(t);
  const pad=x=>String(x).padStart(2,'0');
  return (date?pad(d.getMonth()+1)+'/'+pad(d.getDate())+' ':'')+pad(d.getHours())+':'+pad(d.getMinutes())+':'+pad(d.getSeconds());
};
let status=null, config=null, snapshot=null, view='chat', busy=false, timer, toastTimer;
let refreshId=0, contentId=0, fileId=0, activeKey='', renderedRevision=null;
let rounds=[], selectedFile=null, before=null, historyKey='', treeDirty=true;
const task=()=>snapshot?snapshot.task_id:status?.task_id;
const key=()=>JSON.stringify([status?.root, task(),snapshot?.name]);
const tiles={};
let chatsKey='', projectsKey='', pathWarning='', chatPage=0;
function selectChat(){
  snapshot=null;before=null;activeKey='';$('prompt').value='';$('mode').value='auto';tab('chat');
  inputChanged();
}
function openChat(task_id=''){
  act('open_chat',{task_id},()=>{chatPage=0;selectChat();$('prompt').focus()});
}
function conversations(){
  const canSwitch=done(status.state)&&!status.path_error;
  const projectKey=JSON.stringify(status.projects);
  if(projectKey!==projectsKey){
    projectsKey=projectKey;
    $('recentWrap').hidden=!status.projects.length;
    $('recent').replaceChildren(new Option('最近项目…',''));
    for(const path of status.projects){
      const option=new Option(path.split('/').slice(-2).join(' / '),path);
      option.title=path;$('recent').add(option);
    }
  }
  $('recent').disabled=busy||!canSwitch;
  const list=$('chats'),id=JSON.stringify([status.root,status.chats,status.task_id,canSwitch,snapshot?.name]);
  if(chatsKey===id)return;
  chatsKey=id;chatPage=0;
  list.replaceChildren();
  if(!status.chats.length){
    list.append(empty('chat',status.root?'发送消息后，对话会保存在这里':'选择项目后查看对话'));return;
  }
  function page(items){
    for(const item of items.slice(0,50)){
      const active=item.task_id===status.task_id&&!snapshot;
      const entry=button('',()=>openChat(item.task_id),active?'selected':'');
      const label=make('div','grow');
      label.append(make('div','truncate',item.title),make('small','',stamp(item.updated).slice(0,-3)+' · '+(item.mode==='auto'?'协作':names[item.mode])));
      entry.append(icon('chat'),label);entry.title=item.title;
      entry.disabled=!canSwitch;list.append(entry);
    }
    if(items.length>50){
      const more=button('更早的对话',async()=>{
        more.disabled=true;
        try{
          const result=await call('chats',{offset:chatPage+50});
          if(id===chatsKey){chatPage+=50;more.remove();page(result)}
        }catch(e){more.disabled=false;fail(e)}
      });
      list.append(more);
    }
  }
  page(status.chats);
}
function alerts(){
  const host=$('quotaAlerts');
  const messages=status.alerts.map(a=>names[a.provider]+' 额度已用完 · '+(a.period==='5h'?'5 小时':'Weekly')+' · '+a.source+(a.reset?' · 预计 '+stamp(a.reset).slice(0,-3)+' 重置':''));
  host.hidden=!messages.length||!!snapshot;
  host.replaceChildren(...messages.map(x=>make('div','',x)));
}

async function call(action,payload={}){
  const result=await window.pywebview.api.call(action,payload);
  if(!result?.ok) throw new Error(result?.error||'无法完成操作');
  return result.data;
}
function toast(msg){
  $('toast').textContent=String(msg).slice(0,400);$('toast').hidden=false;
  clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>$('toast').hidden=true,4200);
}
function fail(err){toast(err.message||err)}
async function update(action,payload={},onSuccess){
  if(busy) return;
  busy=true; controls();
  try{
    const r=await call(action,payload);
    if(onSuccess) await onSuccess(r);
  }finally{
    busy=false; controls(); await refresh();
  }
}
const act=(...args)=>update(...args).catch(fail);

async function refresh(){
  const n=++refreshId;
  clearTimeout(timer);
  try{
    const next=await call('status');
    if(!config)config=await call('config');
    const changedLevels=JSON.stringify(status?.levels)!==JSON.stringify(next.levels);
    if(n!==refreshId) return;
    if(status?.root!==next.root) snapshot=null;
    if(!next.path_error&&status?.path_error){pathWarning='';activeKey=''}
    if(status?.task_id!==next.task_id||status?.mode!==next.mode||!activeKey) $('mode').value=next.mode;
    status=next;
    if(changedLevels)showModels();
    if(snapshot&&!next.history.some(item=>item.name===snapshot.name)) snapshot=null;
    header(); controls(); history();conversations();alerts();
    if(next.path_error){
      if(status.state==='MANUAL_REVIEW')$('decisions').hidden=true;
      if(!busy&&!$('modal').open&&pathWarning!==next.path_error){
        pathWarning=next.path_error;storageWarning();
      }
      return;
    }
    pathWarning='';
    if(activeKey!==key() || (!snapshot&&renderedRevision!==status.revision)) await showContent();
    if(n===refreshId&&running(next.state)&&!snapshot&&await call('settled',{task_id:next.task_id})){
      if(n===refreshId) return refresh();
    }
  }catch(err){ if(n===refreshId) fail(err) }
  finally{
    if(n===refreshId) timer=setTimeout(refresh,5000);
  }
}

function initTiles(){
  for(const p of providers){
    const el=$('provider').content.firstElementChild.cloneNode(true);
    el.classList.add(p);draw(el.querySelector('.mark'),p);
    el.querySelector('h3').textContent=names[p];
    const model=el.querySelector('.model'),effort=el.querySelector('.effort'),badge=el.querySelector('.badge');
    model.setAttribute('aria-label',names[p]+' 模型');effort.setAttribute('aria-label',names[p]+' Effort');
    badge.onclick=()=>settings(p);
    const bars={};
    for(const w of windows){
      const row=make('div','quota'),track=make('div','track'),fill=make('span'),used=make('span','used'),reset=make('span','reset');
      track.append(fill); row.append(make('span','',w==='5h'?'5h':'Weekly'),track,used,reset);
      el.querySelector('.quotas').append(row);bars[w]={row,fill,used,reset};
    }
    model.onchange=effort.onchange=()=>{
      const next=JSON.parse(JSON.stringify(config));
      next[p].model=model.value;
      next[p].effort=optionsFor(p,model.value).includes(effort.value)?effort.value:'';
      if(effort.value&&!next[p].effort)toast('该模型没有此档位，已切换到 CLI 默认');
      saveConfig(next).catch(err=>{showModels();fail(err)});
    };
    const sync=el.querySelector('.sync'),note=el.querySelector('.meter-note');
    sync.onclick=()=>act('quota');
    tiles[p]={model,effort,badge,bars,sync,note}; $('providers').append(el);
  }
}
async function saveConfig(next){
  await update('configure',{config:next},async()=>{
    config=await call('config');showModels();
  });
}
function optionsFor(p,model){
  const choices=status?.levels?.[p]||{};
  const key=p==='codex'?model:'';
  return Array.isArray(choices[key])?choices[key]:[];
}
function showModels(){
  for(const p of providers){
    const {model,effort}=tiles[p],cfg=config[p];
    model.replaceChildren(new Option('CLI 默认',''));
    for(const name of new Set([...Object.keys(status.levels?.[p]||{}),...cfg.models,cfg.model].filter(Boolean))) model.add(new Option(name,name));
    model.value=cfg.model||''; model.title=names[p]+' 模型 · '+(cfg.model||'CLI 默认');
    const allowed=optionsFor(p,cfg.model);
    effort.replaceChildren(new Option('CLI 默认',''));
    for(const level of allowed)effort.add(new Option(level,level));
    if(cfg.effort&&!allowed.includes(cfg.effort)){
      effort.add(new Option('请选择档位',cfg.effort));effort.lastChild.disabled=true;
    }
    effort.value=cfg.effort;
    effort.title=allowed.length?'Effort · '+(cfg.effort||'CLI 默认'):'未找到该模型公布的档位，使用 CLI 默认';
  }
}
function header(){
  const {root,provider,state,paths,quota,round}=status;
  const loading=Object.values(status.sync||{}).some(x=>x.busy);
  $('root').textContent=root?.split('/').pop()||'选择项目目录';
  $('rootPath').textContent=root?'\u200e'+root:'';
  $('pick').title=root||'选择项目目录';$('rootPath').title=root||'';
  $('welcome').textContent=root?'在下方选择自动协作或单独执行。明确指定的 Agent 优先。':'选择项目目录，在下方描述你希望完成的任务。';
  $('stage').textContent=snapshot?'查看快照':state==='IDLE'?'':(round?'第 '+round+' 轮 · ':'')+(stages[state]||state);
  for(const p of providers){
    const {badge,bars,note,sync}=tiles[p],active=p===provider&&!done(state)&&state!=='SAVING';
    const missing=!paths[p];
    const meter=status.sync?.[p]||{};
    const origin=config[p].quota_account==='task'?'任务账号':'本机 CLI';
    const when=meter.time?stamp(meter.time,false):'';
    const group=quota[p].weekly.group;
    const syncState=meter.busy?(when?'同步中 · 上次 '+when:'正在同步…'):(meter.error?(when?'缓存 '+when+' · ':'')+meter.error:'')||(when?(root?'更新于 ':'缓存于 ')+when:root?'等待同步':'选择项目后同步');
    note.textContent=[origin,group,syncState].filter(Boolean).join(' · ');
    note.classList.toggle('error',!!meter.error);
    note.title='每 5 秒检查一次 · '+note.textContent+(when?' · 最近成功 '+stamp(meter.time):'')+' · 仅查询额度，不发送任务';
    sync.disabled=!root||loading;
    sync.title=root?'刷新两端官方额度':'请先选择项目，所有 CLI 进程都需在项目目录启动';
    badge.className='badge '+(active?(state==='ERROR'?'error':running(state)?'live':'wait'):missing?'missing':'');
    badge.lastElementChild.textContent=active?stages[state]:missing?'未找到 '+p:'空闲';
    badge.title=(paths[p]||'请指定 '+p+' 可执行文件路径')+' · 点击打开设置';
    for(const w of windows){
      const {row,fill,used,reset}=bars[w],q=quota[p][w];
      const value=q.used==null?null:100-q.used;
      const label=q.source==='官方'?(meter.error||!root?'缓存':'官方'):q.source==='CLI'?'任务':q.source==='手动校准'?'手动':'估算';
      fill.style.width=(value==null?0:Math.max(0,Math.min(value,100)))+'%';
      fill.style.background=value!=null&&value<5?'var(--danger)':value!=null&&value<20?'var(--warn)':'';
      used.textContent=value==null?(q.source==='未提供'?'官方未提供':q.source==='待刷新'?'已重置 · 待刷新':'暂无额度'):(label+' · 剩余 '+pct(value));
      reset.textContent=value==null?'本地 '+q.calls+' 次':q.reset?stamp(q.reset).slice(0,-3)+' 重置':'重置时间未知';
      row.title=(q.source||'本地估算')+' · 本地 '+q.calls+' 次调用 · '+q.tokens+' tokens'+(value==null?' · 可在设置中校准剩余比例':'')+(q.reset?' · 预计 '+stamp(q.reset)+' 重置':'');
    }
  }
}
function notice(){
  if(!status) return;
  const {state,message,retry_at,pause_requested}=status;
  const manual=state==='MANUAL_REVIEW';
  let note=message||'';
  if(manual) note=note||'审查结果无法解析。请查看输出，再选择通过或填写修改意见。';
  else if(pause_requested)note='已请求暂停，完成当前步骤后生效。';
  else if(state==='QUOTA_WAIT'&&retry_at){
    let seconds=Math.max(0,Math.ceil(retry_at-Date.now()/1000));
    note+='  '+(seconds?'预计重置还需 '+Math.floor(seconds/3600)+' 小时 '+Math.floor(seconds/60)%60+' 分 '+seconds%60+' 秒':'预计重置时间已到，可尝试继续。');
  }else if(state==='ERROR'){
    note=note||'任务遇到错误，请查看原始输出，修正问题后继续。';
    if(status.round>=config.max_rounds&&!note.includes('设置'))note+=' 如需更多轮次，可在设置中提高上限。';
  }else if(!paused(state)&&state!=='STOPPED') note='';
  const retry=status.review_available&&$('mode').value==='auto'&&!status.path_error;
  if(retry&&state==='IDLE')note='上次审查未完成，文件和差异已保留。可从审查继续原协作流程。';
  $('retryReview').hidden=!retry;
  $('retryReview').disabled=busy||!!$('prompt').value.trim();
  if(retry&&$('prompt').value.trim())note='请清空输入框后从审查继续，或单独提交新指令。';
  $('info').textContent=note;
  $('adjust').hidden=!['ERROR','QUOTA_WAIT'].includes(state);
  $('decisions').hidden=!manual;
  $('notice').hidden=!note&&!manual;
}
function controls(){
  if(!status) return;
  const {state,root,pause_requested}=status;
  const canEdit=(done(state)||paused(state))&&!status.path_error;
  const input=$('prompt').value.trim();
  $('pick').disabled=$('path').disabled=busy||!done(state)||!!status.path_error;
  $('newChat').disabled=busy||!root||!done(state)||!!status.path_error;
  $('mode').disabled=busy||!(canEdit||state==='MANUAL_REVIEW');
  const single=$('mode').value!=='auto';
  $('intro').querySelector('.flow').hidden=single;
  $('intro').querySelector('h2').textContent=single?'仅由 '+names[$('mode').value]+' 执行':'开始一次协作';
  $('mode').options[0].disabled=!done(state)&&status.mode!=='auto';
  $('recent').disabled=busy||!done(state)||!!status.path_error;
  $('pause').disabled=busy||!running(state)||pause_requested;
  $('resume').disabled=busy||!paused(state)||!!status.path_error;
  $('resume').title=input?'带上追加指令继续任务':'从上一个检查点继续';
  $('stop').disabled=busy||done(state)||state==='SAVING';
  $('save').disabled=busy||!root||!canEdit;
  $('restore').disabled=busy||!done(state)||!!status.path_error;
  $('approve').disabled=$('revise').disabled=busy;
  $('prompt').placeholder=state==='MANUAL_REVIEW'?'填写审查意见后点「要求修改」，或直接人工通过…':paused(state)?'可在继续前补充指令…':running(state)?'暂停后可在这里追加指令…':state==='DONE'?'追加指令，开始下一次协作…':'描述任务、目标和验收要求…';
  $('send').disabled=busy||!input||!canEdit;
  $('send').querySelector('span').textContent=paused(state)?'追加并继续':status.task_id||$('mode').value!=='auto'||input?'发送指令':'开始协作';
  $('current').hidden=!!snapshot;$('snapshot').hidden=!snapshot;$('save').hidden=!!snapshot;
  if(snapshot){
    $('snapshotName').textContent=snapshot.name;$('snapshotName').title=snapshot.name;
    $('snapshotTime').textContent=stamp(snapshot.time)+' · 历史快照';
  }
  for(const p of providers) tiles[p].model.disabled=tiles[p].effort.disabled=busy||!canEdit;
  notice();
}
function history(){
  const items=status.history;
  const id=JSON.stringify([items,snapshot?.name,status.root]);
  if(id===historyKey)return; historyKey=id;
  $('count').textContent=items.length+' / 10';
  $('count').title='当前项目 '+items.length+' 份，所有项目共保留最近 10 份';
  const list=$('history');list.replaceChildren();
  if(!items.length) list.append(empty('history',status.root?'暂无快照，任务通过后自动保存':'选择项目后显示历史快照'));
  for(const item of items){
    const b=button('',async()=>{
      const root=status.root;
      try{
        const meta=await call('snapshot',{name:item.name});
        if(status.root!==root) return;
        snapshot={...item,...meta,name:item.name};switchTask();
      }catch(err){fail(err)}
    },item.name===snapshot?.name?'selected':'');
    const label=make('div','grow');
    label.append(make('div','truncate',item.name.replace(/^\d{8}_/,'')),make('small','',stamp(item.time).slice(0,-3)));
    b.append(icon('history'),label);b.title=item.name+'\n'+(item.prompt||'');list.append(b);
  }
}
function switchTask(){
  controls();history();conversations();alerts();header();tab('chat');showContent().catch(fail);
}
function tab(name){
  view=name;
  for(const id of ['chat','diff']){
    $(id+'Tab').classList.toggle('selected',view===id);
    $(id+'Tab').setAttribute('aria-pressed',String(view===id));
  }
  $('chat').hidden=view!=='chat';$('changes').hidden=view!=='diff';
  if(view==='diff'&&treeDirty) displayTree();
}

async function showContent(){
  const current=key(),changed=current!==activeKey;
  if(changed){
    activeKey=current; rounds=[];selectedFile=null;fileId++;
    before=null; renderedRevision=null;
    $('timeline').replaceChildren();$('intro').hidden=!!task()||!!snapshot;
    $('timeline').hidden=!$('intro').hidden;
    $('tree').replaceChildren();$('file').replaceChildren();
  }
  const n=++contentId,rev=status.revision,task_id=task();
  const [events,list]=task_id?await Promise.all([
    call('events',{task_id,before,conversation:!snapshot}),call('rounds',{task_id})
  ]):[[],[]];
  if(n!==contentId||key()!==current) return;
  rounds=list||[];
  if(task_id||snapshot) timeline(events,changed);
  const count=rounds[rounds.length-1]?.files?.length||0;
  $('changeCount').hidden=!count;$('changeCount').textContent=count;
  treeDirty=true;
  if(view==='diff') displayTree();
  renderedRevision=rev;
}
function timeline(events,changed){
  const host=$('timeline'),scroll=$('chat'),top=scroll.scrollTop;
  const toBottom=!before&&(changed||scroll.scrollHeight-scroll.clientHeight-top<60);
  const logs=new Map(Array.from(host.querySelectorAll('.log[open]')).map(el=>[el.dataset.id,el]));
  host.replaceChildren();
  if(events.length===20||before){
    const row=make('div','pager');
    if(events.length===20) row.append(button('查看更早记录',()=>{before=events[0].id;showContent().catch(fail)}));
    if(before) row.append(button('回到最新',()=>{before=null;scroll.scrollTop=scroll.scrollHeight;showContent().catch(fail)}));
    host.append(row);
  }
  if(!events.length) {
    if(before) host.append(empty('history','已到最早记录'));
    else if(!snapshot) host.append(empty('chat','正在加载任务…'));
    else{
      host.append(eventCard({role:'user',text:snapshot.prompt||snapshot.name,time:snapshot.time},logs));
      for(const review of snapshot.reviews||[]){
        host.append(eventCard({role:'agy',stage:'AG_REVIEWING',round:review.round,text:JSON.stringify(review)},logs));
      }
    }
  }
  for(const event of events) host.append(eventCard(event,logs));
  if(!before && snapshot && snapshot.reviews?.length && events.length){
    const summary=make('details','log');
    summary.append(make('summary','','快照审查记录 · '+snapshot.reviews.length+' 轮'));
    summary.ontoggle=()=>{
      while(summary.childNodes.length>1) summary.lastChild.remove();
      if(summary.open) for(const r of snapshot.reviews) summary.append(eventCard({role:'agy',stage:'AG_REVIEWING',round:r.round,text:JSON.stringify(r)},new Map()));
    };
    host.append(summary);
  }
  scroll.scrollTop=toBottom?scroll.scrollHeight:top;
}
function eventCard(event,logs){
  const {role,id,stage,round}=event;
  let text=event.text;
  if(role==='agy'&&stage==='AG_REVIEWING'&&text?.includes('headless mode cannot prompt')&&text.includes('auto-denied')){
    text='Antigravity 的命令请求被拒绝，未取得审查结论。原始错误详见下方 CLI 输出。';
  }
  const card=make('article','event '+role+' '+stage),avatar=make('div','avatar'),body=make('div','grow'),head=make('div','evHead');
  avatar.append(icon(role));
  const label=role==='user'?'':[(round?'第 '+round+' 轮':''),eventStages[stage]||stages[stage]||''].filter(Boolean).join(' · ');
  head.append(make('b','',names[role]||role),make('small','',label),make('time','',stamp(event.time)));
  body.append(head);
  const copy=make('div','copy');
  let review;
  if(stage==='AG_REVIEWING'&&role==='agy'&&text){
    try{review=JSON.parse(text.trim().replace(/^\x60{3}(?:json)?/,'').replace(/\x60{3}$/,''))}catch{}
  }
  if(['APPROVED','REVISE'].includes(review?.verdict)&&Array.isArray(review.issues)){
    copy.append(make('p','',(review.verdict==='APPROVED'?'通过':'需要修改')+' · '+review.summary));
    for(const issue of review.issues) if(issue&&typeof issue==='object') copy.append(issueCard(issue,round,event.task_id===task()));
  }else{
    const parts=(text||'').split('\x60\x60\x60');
    if(parts.length>101) copy.textContent=text;
    else parts.forEach((part,i)=>{
      if(i%2) copy.append(make('pre','',part.replace(/^[\w+.-]*\n/,'')));
      else copy.append(document.createTextNode(part));
    });
  }
  body.append(copy);
  if(event.raw) body.append(logs.get(String(id))||logPanel(id));
  card.append(avatar,body);return card;
}
function logPanel(id){
  const el=make('details','log'),summary=make('summary','','原始 CLI 输出'),content=make('div');
  el.dataset.id=id;
  el.append(summary,content);
  let offsets=[0],version=0;
  async function load(){
    const n=++version;
    content.textContent='正在读取…';
    try{
      const {text,next}=await call('log',{id,offset:offsets[offsets.length-1]});
      if(n!==version||!el.open)return;
      const pager=make('div','pager');
      if(offsets.length>1) pager.append(button('上一页',()=>{offsets.pop();load()}));
      pager.append(make('small','','第 '+offsets.length+' 页'),button('刷新',load));
      if(next!=null) pager.append(button('下一页',()=>{offsets.push(next);load()}));
      content.replaceChildren(make('pre','',text||'暂无输出'),pager);
    }catch(err){content.textContent=err.message}
  }
  el.ontoggle=()=>{if(el.open)load();else{version++;content.replaceChildren()}};
  return el;
}
function issueCard(issue,round,link=false){
  const el=make('div','issue'),title=make('div','issueHead');
  title.append(make('b','',({high:'高',medium:'中',low:'低'})[issue.severity]||'审查意见'));
  title.append(make('span','filePath',(link?issue.file||'':'')+(issue.line?' · 第 '+issue.line+' 行':'')));
  if(link){
    const row=rounds.find(item=>item.round===round);
    const file=row?.files.find(f=>matches(issue.file,f.path));
    if(file) title.append(button('查看变更',()=>{tab('diff');loadFile(row,file)}));
  }
  el.append(title,document.createTextNode(String(issue.comment||'')));
  if(issue.suggestion) el.append(make('small','','建议 · '+issue.suggestion));
  return el;
}
function matches(filename,path){
  const value=String(filename||'');
  return value===path||value==='./'+path||value===status.root+'/'+path;
}
function displayTree(){
  treeDirty=false;
  const tree=$('tree'),file=$('file');
  let placeholder=$('changes').querySelector(':scope > .empty');
  if(placeholder) placeholder.remove();
  const none=!rounds.length;
  tree.hidden=file.hidden=none;
  if(none){
    $('changes').append(empty('changes','暂无文件变更。编码完成后，可按审查轮次查看。'));
    return;
  }
  const open=new Set(Array.from(tree.querySelectorAll('details[open]')).map(el=>el.dataset.number));
  const oldLast=Number(tree.firstElementChild?.dataset.number||0),position=tree.scrollTop;
  tree.replaceChildren();
  if(!selectedFile)file.replaceChildren(empty('changes','选择左侧文件查看差异和审查批注'));
  for(const row of [...rounds].reverse()){
    const details=make('details'),summary=make('summary','','第 '+row.round+' 轮 · '+row.files.length+' 个文件');
    details.dataset.number=row.round;
    details.append(summary);
    const fill=()=>{
      if(details.open&&details.childNodes.length===1){
        const folders=new Map();
        for(const entry of row.files){
          const parts=entry.path.split('/'),base=parts.pop();
          let parent=details,path='';
          for(const part of parts){
            path+=part+'/';
            if(!folders.has(path)){
              const dir=make('details');
              dir.open=row.files.length<=100||selectedFile?.path.startsWith(path);
              dir.append(make('summary','',part));parent.append(dir);folders.set(path,dir);
            }
            parent=folders.get(path);
          }
          const b=button('',()=>loadFile(row,entry));
          b.dataset.path=entry.path;b.dataset.round=row.round;b.title=entry.path;
          b.append(make('b',entry.status,entry.status),make('span','truncate',base));
          const issues=row.issues?.filter(i=>matches(i.file,entry.path)).length;
          if(issues) b.append(make('span','count',issues));
          parent.append(b);
        }
        if(!row.files.length) details.append(make('small','','没有检测到变更'));
      }else if(!details.open){
        while(details.childNodes.length>1) details.lastChild.remove();
      }
      if(selectedFile) selectFile();
    };
    details.ontoggle=fill;
    details.open=open.has(String(row.round))||(row.round>oldLast&&row===rounds[rounds.length-1])||selectedFile?.round===row.round;
    tree.append(details);fill();
  }
  tree.scrollTop=position;
  if(selectedFile){
    const row=rounds.find(r=>r.round===selectedFile.round);
    if(row) displayIssues(row,selectedFile.path);
  }
}
function selectFile(){
  for(const el of $('tree').querySelectorAll('button')){
    el.classList.toggle('selected',el.dataset.path===selectedFile?.path&&Number(el.dataset.round)===selectedFile?.round);
  }
}
function displayIssues(row,path){
  const list=$('file').querySelector('.issueList'); if(!list)return;
  list.replaceChildren();
  for(const i of row.issues||[]) if(matches(i.file,path)) list.append(issueCard(i,row.round));
}
async function loadFile(row,entry){
  const n=++fileId,host=$('file');
  const {path}=entry,{round}=row;selectedFile={round,path};selectFile();
  const top=make('div','fileHead'),label=make('span','filePath truncate',path);
  label.title=path;top.append(label,make('small','','第 '+round+' 轮'));
  const patch=make('pre','patch','正在生成差异…');
  host.replaceChildren(top,make('div','issueList'),patch);displayIssues(row,path);
  try{
    const text=await call('diff',{task_id:task(),round,path});
    if(n!==fileId)return;
    patch.textContent='';
    const groups=[];
    for(const line of text.split('\n')){
      const cls=line.startsWith('@@')?'hunk':line.startsWith('+')?'plus':line.startsWith('-')?'minus':'';
      const last=groups[groups.length-1];
      if(last&&last.cls===cls)last.lines.push(line);
      else groups.push({cls,lines:[line]});
    }
    if(groups.length>4000)patch.textContent=text;
    else for(const group of groups)patch.append(make('span',group.cls,group.lines.join('\n')));
    if(!text)patch.textContent='没有可显示的文本差异';
  }catch(err){patch.textContent=err.message}
}

function dialog(title,confirm,submit,{wide=false,danger=false}={}){
  const modal=$('modal'),body=$('body');
  if(busy||modal.open) return null;
  body.replaceChildren();$('formError').textContent='';
  $('heading').textContent=title;$('confirm').textContent=confirm;
  $('confirm').classList.toggle('destructive',danger);
  modal.classList.toggle('wide',wide);
  $('form').onsubmit=async e=>{
    e.preventDefault(); if(busy||$('confirm').disabled) return;
    $('formError').textContent='';$('confirm').disabled=true;
    $('confirm').textContent='处理中…';
    try{
      await submit();modal.close();
    }catch(err){$('formError').textContent=err.message}
    finally{$('confirm').disabled=false;$('confirm').textContent=confirm}
  };
  modal.showModal();
  return body;
}
function field(parent,label,value,placeholder='',multi=false){
  const wrap=make('label','',label),input=make(multi?'textarea':'input');
  input.placeholder=placeholder;input.value=value||'';input.spellcheck=false;
  wrap.append(input);parent.append(wrap);return input;
}
function storageWarning(){
  const body=dialog('记录路径需要重新指定','打开设置',async()=>{
    $('modal').close();settings();
  });
  if(body)body.append(make('p','',status.path_error),make('small','','请重新连接原来的磁盘，或在设置中选择有效的文件夹。当前任务若已暂停，需先终止才能更改路径。'));
}
function settings(prefer){
  if(!config||!status||busy)return;
  if(!done(status.state)&&!paused(status.state)){
    toast('请先暂停任务，再修改设置。');return;
  }
  const values={},folders={},next=JSON.parse(JSON.stringify(config));
  let max,exclude;
  const body=dialog('协作设置','保存设置',async()=>{
    for(const p of providers){
      const cfg=next[p],fields=values[p];
      cfg.path=fields.path.value.trim();
      cfg.quota_account=fields.account.value;
      cfg.models=Array.from(new Set(fields.models.value.split(/[\n,，]/).map(x=>x.trim()).filter(Boolean)));
      if(!cfg.models.includes(cfg.model)&&!status.levels?.[p]?.[cfg.model])cfg.model='';
      if(!optionsFor(p,cfg.model).includes(cfg.effort))cfg.effort='';
      for(const w of windows){
        for(const k of ['calls','tokens','remaining']){
          const val=fields[w][k].value;
          cfg.limits[w][k]=val===''&&k==='remaining'?null:Number(val);
        }
      }
    }
    next.max_rounds=Number(max.value);
    next.excludes=Array.from(new Set(exclude.value.split(/[,，\n]/).map(t=>t.trim()).filter(Boolean)));
    for(const [kind,input] of Object.entries(folders))next.storage[kind]=input.value.trim();
    const relocated=JSON.stringify(next.storage)!==JSON.stringify(config.storage);
    await saveConfig(next);
    if(relocated){snapshot=null;activeKey='';await refresh()}
    toast('已保存设置');
  },{wide:true});
  if(!body)return;
  const locations=make('section');locations.id='storageFields';
  const heading=make('h3','','记录存放位置');
  const reset=button('恢复默认路径',()=>{for(const k in folders)folders[k].value=status.defaults[k]});
  reset.disabled=!done(status.state);
  heading.append(reset);locations.append(heading);
  if(status.path_error)locations.append(make('p','warning',status.path_error));
  for(const [kind,title] of Object.entries({chat:'聊天记录',logs:'运行日志',history:'代码快照'})){
    const row=make('label','location',title),input=make('input');
    input.id='folder-'+kind;input.value=next.storage[kind]??'';input.title=input.value;
    input.setAttribute('aria-label',title+'文件夹');input.spellcheck=false;input.oninput=()=>input.title=input.value;
    const choose=button('选择…',async e=>{
      e.preventDefault();
      try{
        const path=await call('pick_storage');
        if(path){input.value=path;input.title=path;input.focus()}
      }catch(e){$('formError').textContent=e.message}
    },'outline');
    input.disabled=choose.disabled=!done(status.state);
    folders[kind]=input;row.append(input,choose);locations.append(row);
  }
  locations.append(make('small','','聊天按项目保留近一个月，快照共保留 10 份。更改位置时请分别选择可写的空文件夹。原位置可用时会复制记录，原件保留。切回已有目录会读取其中的记录，不合并两处内容。'));
  body.append(locations);
  const cols=make('div','columns');
  for(const p of providers){
    const pane=make('section',p),cfg=next[p];
    pane.append(make('h3','',names[p]));
    const path=field(pane,p+' 可执行文件路径',cfg.path,status.paths[p]||'未找到 '+p+'，请填写绝对路径');
    path.title=status.paths[p]||'留空自动查找';
    // Show only the executable resolved by the backend. Never run login from this view.
    if(status.paths[p]){
      const executable="'"+status.paths[p].replaceAll("'", "'\"'\"'")+"'";
      const command='base="$HOME/Library/Application Support/CodexAntigravityOrchestrator/runtime/'+p+'"; HOME="$base" '+
        (p==='codex'?'CODEX_HOME="$base/.codex" ':'')+executable+' login';
      const login=field(pane,'登录状态独立，首次使用请复制到终端执行',command);
      login.readOnly=true;login.title=command;login.onclick=()=>login.select();
    }else pane.append(make('small','','登录状态独立，保存有效路径后重新打开设置可复制登录命令。'));
    const wrap=make('label','','额度来源（不影响任务登录）'),account=make('select');
    account.add(new Option('本机 CLI 登录账号','local'));
    account.add(new Option('编排器独立任务账号','task'));
    account.value=cfg.quota_account;wrap.append(account);pane.append(wrap);
    const models=field(pane,'补充模型（每行一个）',cfg.models.join('\n'),'留空使用 CLI 默认模型',true);
    models.rows=3;
    const limits=make('div','limits');
    for(const label of ['窗口','调用上限','Token 上限','剩余 %']) limits.append(make('span','',label));
    values[p]={path,models,account};
    for(const w of windows){
      const limitsForWindow=cfg.limits[w],row=values[p][w]={};
      limits.append(make('span','',w==='5h'?'5h':'Weekly'));
      for(const k of ['calls','tokens','remaining']){
        const input=make('input');
        input.type='number';input.min='0';input.step=k==='remaining'?'any':'1';
        input.max=k==='remaining'?'100':'1000000000000000';
        input.value=limitsForWindow[k]??'';
        input.placeholder=k==='remaining'?'自动':'不限';
        input.setAttribute('aria-label',[p,w,k].join(' '));
        limits.append(input);row[k]=input;
      }
    }
    pane.append(limits);cols.append(pane);
  }
  body.append(cols,make('small','','上限填 0 表示不设本地上限。可输入剩余百分比进行校准，留空使用 CLI 数据或本地估算。在顶部进度条上悬停可查看来源和调用统计。'));
  const general=make('div','general');
  max=field(general,'最大审查轮次',next.max_rounds);
  max.type='number';max.required=true;max.min='1';max.max='100';
  exclude=field(general,'快照及差异排除项（名称以逗号分隔）',next.excludes.join(', '));
  body.append(general,make('small','','路径留空时自动查找。模型列表修改后，可在工作台顶栏切换模型与 Effort。Codex 自动列出已发现的模型。未知模型仅可使用默认档位。'));
  if(prefer) values[prefer].path.focus();else $('body').scrollTop=0;
}
function pathDialog(){
  let input;
  const body=dialog('指定项目目录','选择',async()=>{
    await update('select',{path:input.value.trim()},selectChat);
  });
  if(body){
    input=field(body,'目标项目绝对路径',status.root,'/Users/…/Projects/…');
    input.required=true;input.focus();
  }
}
function saveDialog(){
  let input;
  const body=dialog('保存快照','保存',async()=>{
    await update('save',{title:input.value.trim()||'手动快照'});toast('快照已保存');
  });
  if(body){
    input=field(body,'简短描述本次修改','','例如，修复登录超时');
    input.maxLength=36;input.focus();
    body.append(make('small','','所有项目共保留最近 10 份快照，超出时会删除最早的一份。'));
  }
}
function restoreDialog(){
  const {name}=snapshot,root=status.root;
  const body=dialog('确认恢复快照？','覆盖并恢复',async()=>{
    if(status.root!==root||snapshot?.name!==name) throw new Error('项目或快照已变化，请重新选择。');
    await update('restore',{name,confirm:true},()=>{snapshot=null;activeKey='';tab('chat')});toast('项目文件已恢复');
  },{danger:true});
  if(body){
    body.append(make('p','',name),make('p','dim','目标目录\n'+root),
      make('p','','恢复会覆盖当前文件，并删除目标目录中未包含在快照内的文件。已排除的项目会保留。请先确认当前修改已备份。'));
    $('cancel').focus();
  }
}
const prompt=()=>$('prompt').value.trim();
function clearPrompt(sent){
  if(sent===prompt()) $('prompt').value='';
  inputChanged();tab('chat');before=null;
}
function inputChanged(){
  const el=$('prompt');
  el.style.height='auto';
  if(el.scrollHeight>el.clientHeight) el.style.height=el.scrollHeight+'px';
  controls();
}
function send(){
  if(!status||busy||snapshot||$('send').disabled)return;
  const text=prompt();
  if(!status.root){pick();return}
  if(paused(status.state)){resume();return}
  act('start',{prompt:text,mode:$('mode').value},()=>clearPrompt(text));
}
function resume(){
  const text=prompt();
  act('resume',{prompt:text,mode:$('mode').value},()=>clearPrompt(text));
}
function judge(verdict){
  const text=prompt();
  act('judge',{verdict,prompt:text,mode:$('mode').value},()=>clearPrompt(text));
}
function pick(){
  act('pick',{},ok=>{if(ok)selectChat()});
}
document.querySelectorAll('[data-icon]').forEach(el=>draw(el,el.dataset.icon));
initTiles();
document.querySelectorAll('[data-icon]:empty').forEach(el=>draw(el,el.dataset.icon));
$('mode').onchange=controls;
$('newChat').onclick=()=>openChat();
$('recent').onchange=()=>{
  const path=$('recent').value;$('recent').value='';
  if(path)act('select',{path},selectChat);
};
$('settings').onclick=()=>settings();
$('adjust').onclick=()=>settings(status.provider);
$('pick').onclick=pick;$('path').onclick=pathDialog;
$('chatTab').onclick=()=>tab('chat');$('diffTab').onclick=()=>tab('diff');
$('back').onclick=()=>{snapshot=null;switchTask()};
$('save').onclick=saveDialog;$('restore').onclick=restoreDialog;
$('cancel').onclick=$('close').onclick=()=>{if(!$('confirm').disabled)$('modal').close()};
$('modal').oncancel=e=>{if($('confirm').disabled)e.preventDefault()};
$('send').onclick=send;$('prompt').oninput=inputChanged;
$('prompt').onkeydown=e=>{
  if(!e.isComposing&&e.key==='Enter'&&(e.metaKey||e.ctrlKey)){e.preventDefault();send()}
};
$('pause').onclick=()=>act('pause');$('resume').onclick=resume;
$('retryReview').onclick=()=>{
  if(!status.review_available||$('mode').value!=='auto'||prompt()||snapshot||busy)return;
  act('retry_review',{task_id:status.task_id},()=>{before=null;tab('chat')});
};
$('stop').onclick=()=>act('stop');
$('approve').onclick=()=>judge('APPROVED');$('revise').onclick=()=>judge('REVISE');
for(const action of ['dragover','drop']) document.addEventListener(action,e=>e.preventDefault());
setInterval(()=>{if(status?.state==='QUOTA_WAIT')notice()},1000);
if(window.pywebview?.api?.call) refresh();
else window.addEventListener('pywebviewready',refresh,{once:true});
})();
