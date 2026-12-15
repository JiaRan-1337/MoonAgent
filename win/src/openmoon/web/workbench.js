'use strict';
const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => [...root.querySelectorAll(s)];
const el = (tag, cls, text) => {const n=document.createElement(tag); if(cls)n.className=cls; if(text!==undefined)n.textContent=text; return n;};
const icon = name => {const n=document.createElementNS('http://www.w3.org/2000/svg','svg');const u=document.createElementNS(n.namespaceURI,'use');u.setAttribute('href',`#i-${name}`);n.append(u);n.setAttribute('aria-hidden','true');return n;};
const token = location.hash.slice(1);
// The fragment never reaches HTTP logs. Keep it in the address bar so reload
// continues to work; no credential is written to browser storage.
let state=null, revision=-1, sessions=[], attachments=[], currentDir='', previewPath='', permissionId=null;
let itemCache=new Map(), activityCache=new Map(), activeTab='activity', modalSequence=0;
let catalogRows=[], catalogKind='', lastBusy=false, sendInFlight=false, connected=false, lastAppearanceSignature='';
const modal=$('#modal'), modalBody=$('#modal-body'), transcript=$('#transcript'), input=$('#message-input');
const draftKey='moon.workbench.draft';
const pref=(key,fallback)=>{try{return localStorage.getItem(key)||fallback;}catch{return fallback;}};
const savePref=(key,value)=>{try{localStorage.setItem(key,value);}catch{/* private browser */}};
let settingsCleanup=null;
modal.addEventListener('close',()=>{if(settingsCleanup){settingsCleanup();settingsCleanup=null;}});
try{input.value=sessionStorage.getItem(draftKey)||'';}catch{/* private browser */}

window.addEventListener('keydown',e=>{
 if(e.key==='Tab'&&!e.ctrlKey&&!e.altKey&&!e.metaKey&&!document.querySelector('dialog[open]'))e.preventDefault();
},true);
async function api(path, body){
 const response=await fetch(`/api/${path}`,{method:body===undefined?'GET':'POST',headers:{Authorization:`Bearer ${token}`,...(body===undefined?{}:{'Content-Type':'application/json'})},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});
 const data=await response.json();if(data.error==='未知操作'&&['execution-permission','permission','root-password'].includes(path))throw new Error(tr('后台版本与界面不一致，权限未更改'));
 if(!response.ok)throw new Error(tr(data.error)||tr("请求失败 ({0})",response.status));return data;
}
function toast(message){const n=el('div','toast',message);$('#toasts').append(n);setTimeout(()=>n.remove(),4200);}
function report(error){toast(error.message||String(error));}
function guarded(fn){return (...args)=>{try{return Promise.resolve(fn(...args)).catch(report);}catch(error){report(error);}};}
function shortPath(path){return String(path||'').replace(/^\/home\/[^/]+/,'~');}
function timeLabel(timestamp){return new Date(timestamp*1000).toLocaleTimeString(document.documentElement.lang,{hour:'2-digit',minute:'2-digit'});}
function dateLabel(timestamp){return new Date(timestamp*1000).toLocaleDateString(document.documentElement.lang,{month:'2-digit',day:'2-digit'});}
function nearBottom(){return transcript.scrollHeight-transcript.scrollTop-transcript.clientHeight<110;}
function bottom(){transcript.scrollTop=transcript.scrollHeight;$('#jump-bottom').hidden=true;}
function busyGuard(){if(state?.busy){toast(tr('请先停止当前任务'));return false;}return true;}
const motionMs=ms=>ms*100/(window.MoonAppearance?.current?.['motion-speed']||100);
const reduceMotion=matchMedia('(prefers-reduced-motion: reduce)');
function enterUI(node){
 if(!reduceMotion.matches)node?.animate?.([{opacity:.28,translate:'0 5px'},{opacity:1,translate:'0 0'}],{duration:motionMs(190),easing:'cubic-bezier(.2,.8,.25,1)'});
}
function openModal(title){
 if(settingsCleanup){settingsCleanup();settingsCleanup=null;}
 modalSequence++;$('#modal-title').textContent=title;modalBody.replaceChildren();
 if(!modal.open)modal.showModal();else enterUI(modalBody);return modalSequence;
}
function closeModal(){
 const seq=++modalSequence;
 const finish=()=>{if(seq===modalSequence){modal.close();input.focus();}};
 // Avoid fading the entire filtered dialog into a separate transparent layer on WebKitGTK.
 if(window.moonNative||reduceMotion.matches||!modal.animate)return finish();
 modal.animate([{opacity:1},{opacity:0,translate:'0 5px'}],{duration:motionMs(115),easing:'ease-in'}).finished.then(finish,finish);
}
function button(text,cls,fn){const n=el('button',cls,text);n.type='button';n.addEventListener('click',guarded(fn));return n;}
async function copy(text){try{await navigator.clipboard.writeText(text);toast(tr('已复制'));}catch{toast(tr('剪贴板不可用，请选择文本后复制'));}}

// Render text without inserting model output as HTML. Links are allowlisted;
// Markdown images remain text, so transcripts cannot trigger external requests.
function inline(text, parent){
 const pattern=/(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\([^\s)]+\))/g;let pos=0;
 for(const m of text.matchAll(pattern)){
  parent.append(document.createTextNode(text.slice(pos,m.index)));const token=m[0];
  if(token.startsWith('`'))parent.append(el('code','',token.slice(1,-1)));
  else if(token.startsWith('**'))parent.append(el('strong','',token.slice(2,-2)));
  else {const link=token.match(/^\[([^\]]+)\]\((.+)\)$/);if(link&&/^https?:\/\//i.test(link[2])){const a=el('a','',link[1]);a.href=link[2];a.target='_blank';a.rel='noopener noreferrer';parent.append(a);}else parent.append(document.createTextNode(token));}
  pos=m.index+token.length;
 }
 parent.append(document.createTextNode(text.slice(pos)));
}
function markdown(text, target){
 const fragment=document.createDocumentFragment(), lines=String(text).split('\n');let i=0;
 while(i<lines.length){
  const line=lines[i];
  if(/^\s*```/.test(line)){
   const language=line.replace(/^\s*```/,'').trim();const content=[];i++;
   while(i<lines.length&&!/^\s*```/.test(lines[i]))content.push(lines[i++]);if(i<lines.length)i++;
   const box=el('div','code-block'), heading=el('div','code-heading');heading.append(el('span','',language||'text'),button(tr('复制'),'',()=>copy(content.join('\n'))));
   const pre=el('pre');pre.append(el('code','',content.join('\n')));box.append(heading,pre);fragment.append(box);continue;
  }
  if(!line.trim()){i++;continue;}
  const heading=line.match(/^(#{1,4})\s+(.+)/);
  if(heading){const n=el(`h${heading[1].length}`);inline(heading[2],n);fragment.append(n);i++;continue;}
  if(/^\s*([-*+] |\d+\. )/.test(line)){
   const ordered=/^\s*\d+\./.test(line), list=el(ordered?'ol':'ul');
   while(i<lines.length&&/^\s*([-*+] |\d+\. )/.test(lines[i])){const li=el('li');inline(lines[i++].replace(/^\s*([-*+] |\d+\. )/,''),li);list.append(li);}fragment.append(list);continue;
  }
  if(/^>\s?/.test(line)){const quote=el('blockquote');inline(line.replace(/^>\s?/,''),quote);fragment.append(quote);i++;continue;}
  const p=el('p');inline(line,p);i++;
  while(i<lines.length&&lines[i].trim()&&!/^(\s*```|#{1,4}\s|\s*[-*+] |\s*\d+\. |>)/.test(lines[i])){p.append(el('br'));inline(lines[i++],p);}fragment.append(p);
 }
 target.replaceChildren(fragment);
}

function renderItem(row){
 if(row.kind==='notice')return el('div',`notice ${row.level==='error'?'error':''}`,row.text);
 const n=el('article',`message ${row.kind}${row.streaming?' streaming':''}`);n.dataset.id=row.id;
 const header=el('div','message-header'), avatar=el('span',`avatar ${row.kind==='assistant'?'assistant-avatar':''}`);
 if(row.kind==='assistant')avatar.append(icon('moon'));else avatar.textContent=tr('你');
 header.append(avatar,el('strong','',row.kind==='assistant'?'OpenMoon':tr('你')),el('time','',timeLabel(row.time)));
 if(row.interjection)header.append(el('span','',tr('插话')));
 const body=el('div','message-body');if(row.kind==='assistant'&&!row.streaming)markdown(row.text,body);else {body.textContent=row.text;body.style.whiteSpace='pre-wrap';}
 const actions=el('div','message-actions');const copyButton=button('','icon-button',()=>copy(row.text));copyButton.title=tr('复制消息');copyButton.setAttribute('aria-label',tr('复制消息'));copyButton.append(icon('copy'));actions.append(copyButton);
 if(row.kind==='user'){const edit=button('','icon-button',()=>{input.value=row.text;resizeInput();input.focus();});edit.title=tr('重新编辑');edit.setAttribute('aria-label',tr('重新编辑消息'));edit.append(icon('sliders'));actions.append(edit);}
 n.append(header,body,actions);return n;
}
function syncItems(){
 const stick=nearBottom(), container=$('#messages');const visible=state.items.filter(i=>!['reasoning','tool'].includes(i.kind)&&!(i.kind==='notice'&&/^已精简\s*\d+\s*条(?:历史工具|工具历史)输出/.test(i.text)));
 const keep=new Set(visible.map(i=>i.id));for(const [id,entry] of itemCache){if(!keep.has(id)){entry.node.remove();itemCache.delete(id);}}
 for(const row of visible){const signature=JSON.stringify(row);const previous=itemCache.get(row.id);
  if(previous?.signature===signature)continue;
  if(row.kind==='assistant' && previous?.node.classList.contains('streaming')){
   const body=previous.node.querySelector('.message-body');
   previous.row.text=row.text;
   if(row.streaming){
    const old=body.textContent;
    if(!row.text.startsWith(old)||reduceMotion.matches)body.textContent=row.text;
    else if(row.text.length>old.length){
     const bit=el('span','stream-bit',row.text.slice(old.length));body.append(bit);
     setTimeout(()=>{if(bit.parentNode===body){const left=bit.previousSibling;
      if(left?.nodeType===3){left.appendData(bit.textContent);bit.remove();}
      else bit.replaceWith(document.createTextNode(bit.textContent));
     }},175);
    }
   }else{
    previous.node.classList.remove('streaming');body.style.whiteSpace='';markdown(row.text,body);
   }
   previous.signature=signature;continue;
  }
  const node=renderItem(row);if(previous){const active=previous.node.querySelector(':focus');if(active?.dataset?.action==='copy-message'){const replacement=node.querySelector('[aria-label="复制消息"]');replacement?.focus({preventScroll:true});}previous.node.replaceWith(node);}else container.append(node);if(row.kind==='tool'&&previous?.row.status!==row.status)enterUI(previous?node.querySelector('span'):node);itemCache.set(row.id,{node,signature,row});
 }
 $('#empty-state').hidden=visible.length>0;
 if(stick)requestAnimationFrame(bottom);else $('#jump-bottom').hidden=false;
 syncActivity();if($('#find-input').value)findMessages(false);
}
function activityNode(row){
 const entry=el('div',`activity-entry ${row.status||''}`);entry.dataset.toolId=row.id;
 const marker=el('span','activity-marker');marker.append(icon(row.kind==='reasoning'?'activity':row.status==='error'?'close':row.status==='running'?'activity':'check'));
 const details=el('details'), summary=el('summary');summary.append(el('span','activity-name',row.kind==='reasoning'?tr('思考过程'):row.name),icon('chevron'));details.append(summary);
 if(row.kind==='tool'){
  const args=typeof row.arguments==='string'?row.arguments:JSON.stringify(row.arguments,null,2);
  const hint=el('div','activity-argument',typeof row.arguments==='object'?String(Object.values(row.arguments||{})[0]||''):args);hint.title=hint.textContent;details.append(hint);
  const content=el('div','activity-detail');content.append(el('label','',tr('参数')),el('pre','',args||'{}'),el('label','',tr('返回')),el('pre','',row.output||(row.status==='running'?tr('等待结果…'):tr('无输出'))));
  if(row.truncated)content.append(el('p','settings-note',tr('显示前 120,000 字符。')));
  details.append(content);
 }else {const content=el('div','activity-detail');content.append(el('pre','',row.text));details.append(content);}
 const status={done:tr('完成'),running:tr('执行中'),error:tr('失败'),cancelled:tr('已取消'),history:tr('已归档')};
 const timing=el('div','activity-timing',`${timeLabel(row.time)}${row.elapsed!==undefined?' · '+row.elapsed.toFixed(2)+'s':''}  ${status[row.status]||''}`);
 entry.append(marker,details,timing);return entry;
}
const logPanel=$('#activity-panel'),jumpLog=$('#activity-bottom');
let logFrame=0;
function updateJump(){
 jumpLog.hidden=!logPanel.clientHeight||logPanel.scrollHeight-logPanel.scrollTop-logPanel.clientHeight<=8;
}
function stopJump(){cancelAnimationFrame(logFrame);logFrame=0;}
logPanel.addEventListener('scroll',updateJump,{passive:true});
for(const event of ['wheel','touchstart','pointerdown','keydown'])logPanel.addEventListener(event,stopJump,{passive:true});
const logResize=new ResizeObserver(updateJump);
logResize.observe(logPanel);logResize.observe($('#activity-list'));
jumpLog.addEventListener('click',()=>{
 stopJump();
 const start=logPanel.scrollTop, t0=performance.now();
 function step(t){
  const k=Math.min(1,Math.max(0,(t-t0)/270));
  const end=logPanel.scrollHeight-logPanel.clientHeight;
  logPanel.scrollTop=start+(end-start)*(1-(1-k)**3);
  logFrame=k<1?requestAnimationFrame(step):0;
  updateJump();
 }
 if(matchMedia('(prefers-reduced-motion: reduce)').matches){logPanel.scrollTop=logPanel.scrollHeight;updateJump();}
 else logFrame=requestAnimationFrame(step);
});
function syncActivity(){
 const rows=state.items.filter(i=>['tool','reasoning'].includes(i.kind)), tools=rows.filter(i=>i.kind==='tool');
 $('#activity-count').textContent=tools.length;$('#activity-summary').textContent=tools.length?`${tools.filter(t=>['done','history'].includes(t.status)).length} / ${tools.length}`:'';
 const list=$('#activity-list'),keep=new Set(rows.map(i=>i.id));for(const [id,entry] of activityCache){if(!keep.has(id)){entry.node.remove();activityCache.delete(id);}}
 $('.activity-empty',list)?.remove();
 if(!rows.length)list.append(el('p','catalog-empty activity-empty',tr('暂无执行记录')));
 for(const row of rows){const signature=JSON.stringify(row), previous=activityCache.get(row.id);if(previous?.signature===signature)continue;
  const node=activityNode(row);if(previous){$('details',node).open=$('details',previous.node).open;previous.node.replaceWith(node);}else list.append(node);if(!previous)enterUI(node);else if(previous.status!==row.status)enterUI(node.querySelector('.activity-marker'));activityCache.set(row.id,{node,signature,status:row.status});
 }
}
function renderState(){
 window.moonBusy=state.busy;if(JSON.stringify(state.appearance)!==lastAppearanceSignature){lastAppearanceSignature=JSON.stringify(state.appearance);window.MoonAppearance.sync(state.appearance);}
 $('#conversation-title').textContent=state.title==='新对话'?tr(state.title):state.title;document.title=`${$('#conversation-title').textContent} · OpenMoon`;
 $('#model-name').textContent=state.model;const permissionSelect=$('#permission-mode');if(!permissionSelect.disabled){permissionSelect.value=state.execution_permission||'ask';syncMode();}$('#workspace-name').textContent=shortPath(state.workspace);$('#workspace-name').title=state.workspace;
 $('#empty-workspace').textContent=shortPath(state.workspace);$('#demo-badge').hidden=!state.demo;
 $('#title-sub').textContent=state.demo?tr('本地工作台 · 离线预览'):state.busy?tr('正在运行'):tr('本地工作台');
 $('#stop-button').hidden=!state.busy;$('#message-input').placeholder=state.busy?tr('继续输入，插话给OpenMoon…'):tr('输入消息…');
 $('#send-button').title=state.busy?tr('发送插话'):tr('发送消息');$('#send-button').setAttribute('aria-label',state.busy?tr('发送插话'):tr('发送消息'));
 updateStatus();syncItems();renderPermission();resizeInput();
 if(lastBusy&&!state.busy)refreshSessions().catch(report);lastBusy=state.busy;
}
function updateStatus(){
 if(!state)return;const elapsed=state.busy?Math.max(0,(Date.now()/1000-state.started)).toFixed(0)+'s':'';
 const status=state.error?tr('初始化失败'):!connected?tr('连接已断开'):state.needs_setup?tr('请配置模型'):!state.ready?tr('连接工具…'):state.permission?tr('等待确认'):state.pending?tr("插话已排队 · {0}",state.pending):state.busy?tr('正在处理'):tr('就绪');
 $('#status-text').textContent=status;$('#status-dot').className=`status-dot${state.busy?' busy':''}${!connected||state.error?' error':''}`;
 const stats=state.stats||{};const tokens=(stats.prompt_tokens||0)+(stats.completion_tokens||0);$('#run-meta').textContent=[elapsed,tokens?`${tokens.toLocaleString()} tokens`:''].filter(Boolean).join(' · ');
}
let setupShown=false;
async function poll(){
 for(;;){
  try{state=await api(`state?after=${revision}`);revision=state.revision;connected=true;renderState();if(state.needs_setup&&!setupShown){setupShown=true;await settings();}}
  catch(error){connected=false;$('#status-text').textContent=error.message;$('#status-dot').className='status-dot error';$('#send-button').disabled=true;await new Promise(r=>setTimeout(r,2500));}
 }
}
function renderPermission(){
 const dialog=$('#permission-dialog');if(!state.permission){if(dialog.open)dialog.close();permissionId=null;return;}
 permissionId=state.permission.id;$('#permission-title').textContent=tr(state.permission.action);$('#permission-detail').textContent=state.permission.detail;const root=!!state.permission.root;$('#root-password-row').hidden=!root;$('#permission-note').hidden=root;$('#permission-allow').textContent=root?tr('以 root 执行'):tr('允许执行');
 if(!dialog.open){dialog.showModal();root?$('#root-password-input').focus():$('#permission-deny').focus();}
}
async function permission(allow){if(!permissionId)return;if(allow&&state.permission?.root){const password=$('#root-password-input').value;if(!password){toast(tr('请输入 root 密码'));return;}await api('root-password',{id:permissionId,password});$('#root-password-input').value='';$('#permission-dialog').close();return;}await api('permission',{id:permissionId,allow});$('#permission-dialog').close();}
const picker=$('#permission-mode'), trigger=$('#permission-trigger'), menu=$('#mode-menu');
document.body.append(menu);
function syncMode(){
 $('#permission-caption').textContent=picker.selectedOptions[0]?.textContent||tr('需批准');
 for(const item of menu.children)item.setAttribute('aria-checked',String(item.value===picker.value));
}
function closeModes(){menu.hidden=true;trigger.setAttribute('aria-expanded','false');}
for(const option of picker.options){
 const item=el('button','',option.textContent);item.type='button';item.value=option.value;
 item.setAttribute('role','menuitemradio');menu.append(item);
 item.onclick=guarded(async()=>{
  closeModes();trigger.focus();if(trigger.disabled||picker.value===item.value)return;
  picker.disabled=trigger.disabled=true;
  try{await api('execution-permission',{mode:item.value});state.execution_permission=picker.value=item.value;syncMode();}
  finally{picker.disabled=trigger.disabled=false;}
 });
}
trigger.onclick=()=>{
 if(!menu.hidden)return closeModes();
 syncMode();menu.hidden=false;trigger.setAttribute('aria-expanded','true');
 const r=trigger.getBoundingClientRect();menu.style.left=Math.max(8,Math.min(innerWidth-menu.offsetWidth-8,r.left))+'px';
 menu.style.bottom=innerHeight-r.top+7+'px';menu.children[picker.selectedIndex]?.focus({preventScroll:true});
};
menu.onkeydown=e=>{
 if(e.key==='Escape'){closeModes();trigger.focus();e.stopPropagation();}
 if(['ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();const items=[...menu.children];items[(items.indexOf(e.target)+(e.key==='ArrowUp'?-1:1)+items.length)%items.length].focus();}
};
document.addEventListener('pointerdown',e=>{if(!menu.contains(e.target)&&!trigger.contains(e.target))closeModes();});
window.addEventListener('resize',closeModes);
const compactView=matchMedia('(max-width:1030px)');
compactView.addEventListener('change',e=>{if(e.matches)showInspector(false);});
$('#permission-allow').addEventListener('click',guarded(()=>permission(true)));$('#permission-deny').addEventListener('click',guarded(()=>permission(false)));
$('#permission-dialog').addEventListener('cancel',e=>{e.preventDefault();guarded(()=>permission(false))();});

async function refreshSessions(){sessions=await api('sessions');renderSessions();}
function renderSessions(){
 const query=$('#session-search').value.trim().toLocaleLowerCase(), box=$('#sessions');box.replaceChildren();
 const rows=sessions.filter(s=>(s.title||tr('未命名')).toLocaleLowerCase().includes(query));
 if(!rows.length){box.append(el('div','session-empty',query?tr('没有匹配的会话'):tr('暂无保存的会话')));return;}
 for(const session of rows){
  const row=el('div',`session-row${(session.path===state?.session_path||(state?.demo&&session.path==='demo'))?' current':''}`);
  const open=button('','session-open',async()=>{if(!busyGuard())return;await api('load',{path:session.path});closeMobileNav();bottom();});open.title=session.title;
  open.append(el('span','',session.title||tr('未命名')),el('small','',tr("{0} · {1} 轮对话",dateLabel(session.saved_at),session.turns)));
  const more=button('','icon-button small session-more',()=>sessionActions(session));more.setAttribute('aria-label',tr("管理会话：{0}",session.title));more.append(icon('more'));row.append(open,more);box.append(row);
 }
}
function sessionActions(session){
 openModal(tr('会话'));const label=el('label','field',tr('名称')), field=el('input');field.value=session.title;field.maxLength=100;label.append(field);modalBody.append(label);
 const actions=el('div','dialog-actions');actions.append(button(tr('删除会话'),'secondary-button danger-button',()=>{
  openModal(tr('删除会话'));modalBody.append(el('p','',tr("删除「{0}」？此操作无法撤销。",session.title)));
  const buttons=el('div','dialog-actions');buttons.append(button(tr('取消'),'secondary-button',closeModal),button(tr('确认删除'),'primary-button',async()=>{await api('delete',{path:session.path});closeModal();await refreshSessions();toast(tr('会话已删除'));}));modalBody.append(buttons);
 }),button(tr('保存名称'),'primary-button',async()=>{await api('rename',{path:session.path,title:field.value});closeModal();await refreshSessions();}));modalBody.append(actions);field.focus();
}
$('#session-search').addEventListener('input',renderSessions);

function resizeInput(){input.style.height='auto';input.style.height=Math.min(220,Math.max(58,input.scrollHeight))+'px';$('#send-button').disabled=sendInFlight||!connected||!state?.ready||(!input.value.trim()&&!attachments.length);}
input.addEventListener('input',()=>{resizeInput();try{sessionStorage.setItem(draftKey,input.value);}catch{/* no storage */}});
input.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('#composer').requestSubmit();}});
$('#composer').addEventListener('submit',guarded(async e=>{
 e.preventDefault();if(sendInFlight||!state?.ready||(!input.value.trim()&&!attachments.length))return;
 let text=input.value.trim();if(attachments.length)text+='\n\n'+attachments.map(a=>tr("附加文本：{0}\n\n{1}\n\n—— 文件结束 ——",a.name,a.text)).join('\n\n');
 sendInFlight=true;resizeInput();try{await api('send',{text});input.value='';attachments=[];renderAttachments();try{sessionStorage.removeItem(draftKey);}catch{/* no storage */}bottom();}finally{sendInFlight=false;resizeInput();input.focus();}
}));
function renderAttachments(){const box=$('#attachments');box.replaceChildren();attachments.forEach((file,index)=>{const n=el('div','attachment');n.append(el('span','',file.name),button('×','',()=>{attachments.splice(index,1);renderAttachments();resizeInput();}));$('button',n).setAttribute('aria-label',tr("移除附件 {0}",file.name));box.append(n);});}
async function readAttachments(files){
 for(const file of files){
  if(attachments.length>=8)throw new Error(tr('最多附加 8 个文本文件'));
  if(file.size>128000)throw new Error(tr("{0} 超过 128 KB",file.name));
  const raw=await file.arrayBuffer();let text;try{text=new TextDecoder('utf-8',{fatal:true}).decode(raw);}catch{throw new Error(tr("{0} 不是 UTF-8 文本",file.name));}
  if(text.includes('\0'))throw new Error(tr("{0} 是二进制文件",file.name));
  if(attachments.reduce((n,a)=>n+a.text.length,0)+text.length>150000)throw new Error(tr('附件总长度超过 150,000 字符'));
  attachments.push({name:file.name,text});renderAttachments();resizeInput();
 }
}
$('#file-input').addEventListener('change',guarded(async e=>{await readAttachments(e.target.files);e.target.value='';}));
$('#composer').addEventListener('dragover',e=>{e.preventDefault();});$('#composer').addEventListener('drop',guarded(async e=>{e.preventDefault();await readAttachments(e.dataTransfer.files);}));

let inspectorMotion;
function showInspector(show){
 const panel=$('#inspector'),toggle=$('#inspector-toggle');
 toggle.setAttribute('aria-expanded',String(show));savePref('moon.inspector',String(show));
 if(!inspectorMotion && panel.hidden===!show)return;
 inspectorMotion?.cancel();inspectorMotion=null;
 panel.hidden=!show;
 if(reduceMotion.matches||!panel.animate)return;
 panel.hidden=false;
 const offset=getComputedStyle(panel).position==='absolute'?0:-panel.offsetWidth;
 const motion=panel.animate([{transform:'translateX(100%)',marginRight:offset+'px'},{transform:'none',marginRight:'0px'}],
  {duration:motionMs(240),direction:show?'normal':'reverse',easing:'cubic-bezier(.22,.8,.25,1)'});
 inspectorMotion=motion;
 motion.onfinish=()=>{if(inspectorMotion===motion){panel.hidden=!show;inspectorMotion=null;}};
}
function setTab(tab){stopJump();jumpLog.hidden=true;requestAnimationFrame(updateJump);activeTab=tab;for(const key of ['activity','files']){$(`#tab-${key}`).setAttribute('aria-selected',String(key===tab));$(`#${key}-panel`).hidden=key!==tab;}if(tab==='files')loadFiles().catch(report);}
let parentDir='',fileRequest=0;
const useDir=$('#use-directory');
async function loadFiles(path=currentDir){
 const id=++fileRequest;useDir.disabled=true;closePreview();
 const data=await api(`browse?path=${encodeURIComponent(path)}`);
 if(id!==fileRequest)return;
 currentDir=data.path;parentDir=data.parent;
 $('#file-path').textContent=currentDir;$('#file-path').title=currentDir;$('#file-up').disabled=!parentDir;
 useDir.textContent=data.current?tr('当前工作目录'):tr('设置为工作目录');useDir.disabled=data.current;
 useDir.title=data.outsideWorkspace?tr('设为工作目录后可预览文件'):currentDir;
 const list=$('#file-list');list.replaceChildren();if(!data.entries.length)list.append(el('p','catalog-empty',tr('目录为空')));
 for(const f of data.entries){
  const n=button('','file-row',()=>{
   if(f.directory)return loadFiles(f.path);
   if(data.outsideWorkspace)return toast(tr('请先点击上方的“设置为工作目录”再预览文件'));
   return togglePreview(n,f);
  });
  if(!f.directory){n.setAttribute('aria-expanded','false');n.setAttribute('aria-controls','file-preview');}
  n.append(icon(f.directory?'folder':'file'),el('span','',f.name));n.title=f.name;list.append(n);
 }
}
const panelPreview=$('#file-preview'),previewBody=$('#preview-content');
let previewRow=null,previewVersion=0;
function closePreview(){
 previewVersion++;previewRow?.setAttribute('aria-expanded','false');previewRow=null;
 panelPreview.hidden=true;previewBody.onscroll=null;previewBody.replaceChildren();
 $('#files-panel').append(panelPreview);
}
function togglePreview(row,file){
 const same=row===previewRow;closePreview();if(same)return;
 previewRow=row;row.setAttribute('aria-expanded','true');row.after(panelPreview);
 const version=previewVersion,reference=$('#reference-file');
 $('#preview-name').textContent=file.name;reference.disabled=true;
 previewBody.textContent=tr('正在读取…');panelPreview.hidden=false;
 let first=0,last=-1,more=true,loading=false;
 async function readPage(page){
  if(loading)return;
  loading=true;
  try{
   const data=await api(`files?preview=1&page=${page}&path=${encodeURIComponent(file.path)}`);
   if(version!==previewVersion)return;
   const initial=last<0,back=page<first;
   if(initial){previewBody.replaceChildren();previewPath=data.path;reference.disabled=false;}
   const part=el('span','',data.text||tr('（空文件）'));
   // Keep a sliding window of three chunks; anchor the visible lines on eviction.
   const top=previewBody.scrollTop,height=previewBody.scrollHeight;
   if(back){
    previewBody.prepend(part);first=page;
    previewBody.scrollTop=top+previewBody.scrollHeight-height;
    if(last-first>2){previewBody.lastChild.remove();last--;more=true;}
   }else{
    previewBody.append(part);last=page;more=data.more;
    if(last-first>2){
     const before=previewBody.scrollHeight;previewBody.firstChild.remove();first++;
     previewBody.scrollTop=top+previewBody.scrollHeight-before;
    }
   }
   if(initial){
    previewBody.scrollTop=0;
    await Promise.allSettled(panelPreview.getAnimations().map(a=>a.finished));
    if(version===previewVersion)panelPreview.scrollIntoView({block:'nearest'});
   }
  }catch(error){if(version===previewVersion){previewBody.onscroll=null;if(last<0)previewBody.textContent=error.message;else report(error);}}
  finally{loading=false;}
 }
 previewBody.onscroll=()=>{
  if(first && previewBody.scrollTop<100)readPage(first-1);
  else if(more && previewBody.scrollHeight-previewBody.clientHeight-previewBody.scrollTop<100)readPage(last+1);
 };
 return readPage(0);
}
$('#file-up').addEventListener('click',guarded(()=>loadFiles(parentDir)));
useDir.addEventListener('click',guarded(async()=>{
 const path=currentDir;useDir.disabled=true;
 try{await api('set-workspace',{path});toast(tr('已切换工作目录'));await loadFiles(path);}
 catch(error){useDir.disabled=false;throw error;}
}));
$('#reference-file').addEventListener('click',()=>{input.value+=(input.value?'\n':'')+tr("请查看工作目录中的文件：{0}",previewPath);resizeInput();input.focus();});

async function openCatalog(kind){
 const titles={tools:tr('工具'),skills:tr('技能'),memory:tr('记忆'),mcp:tr('MCP 连接')};
 const sequence=openModal(titles[kind]);catalogKind=kind;modalBody.append(el('p','catalog-empty',tr('读取中…')));
 const rows=await api(`catalog?kind=${kind}`);if(sequence!==modalSequence)return;catalogRows=rows;modalBody.replaceChildren();
 const search=el('label','modal-search');search.append(icon('search'));const field=el('input');field.placeholder=tr("搜索{0}…",titles[kind]);field.setAttribute('aria-label',tr("搜索{0}",titles[kind]));search.append(field);modalBody.append(search,el('div','catalog-list'));
 field.addEventListener('input',()=>renderCatalog(field.value));renderCatalog('');field.focus();
}
function renderCatalog(query){
 const list=$('.catalog-list',modalBody);list.replaceChildren();const rows=catalogRows.filter(row=>JSON.stringify(row).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
 if(!rows.length)list.append(el('p','catalog-empty',tr('没有匹配的记录')));
 for(const row of rows){
  if(catalogKind==='memory'){
   const n=el('article','memory-row'),meta=el('div','memory-meta'),tags=el('div','memory-tags');
   const stamp=el('time','memory-date',row.recorded||row.created||tr('时间未知'));
   stamp.style.fontVariantNumeric='tabular-nums';
   meta.style.flexWrap='wrap';
   meta.append(stamp,el('small','',tr('{0} · 重要度 {1}',row.kind||'fact',row.importance||3)),button(tr('编辑'),'text-button',()=>editMemory(row,query)));
   for(const tag of Array.isArray(row.tags)?row.tags:[])tags.append(el('span','memory-tag',tag));
   n.append(el('p','',row.content||''),tags,meta);list.append(n);continue;
  }
  const details=el('details','catalog-row'), summary=el('summary');summary.append(el('span','',row.name||row.slug),el('span','tag',catalogKind==='tools'?(row.dangerous?tr('需确认'):tr('可调用')):catalogKind==='skills'?`${(row.size/1024).toFixed(1)} KB`:row.transport||''));details.append(summary);
  if(catalogKind==='tools')details.append(el('p','',row.description),el('pre','',JSON.stringify(row.parameters,null,2)));
  else if(catalogKind==='skills'){details.append(el('p','',row.summary||''),button(tr('阅读技能 ↗'),'text-button',async()=>{const data=await api(`skill?slug=${encodeURIComponent(row.slug)}`);openModal(row.name,'SKILL');const body=el('div','message-body');markdown(data.text,body);modalBody.append(body);}));}
  else {const statuses={connected:tr('已连接'),disabled:tr('已停用'),error:tr('连接失败'),connecting:tr('连接中')};details.append(el('p','',tr('{0} · {1} 个工具',statuses[row.status]||tr('未连接'),row.tools||0)));}
  list.append(details);
 }
 if(catalogKind==='mcp'&&state?.mcp_errors.length){list.append(el('pre','skill-content',state.mcp_errors.join('\n')));}
}
function editMemory(row,query=''){
 openModal(tr('编辑记忆'));const form=el('form','memory-editor');
 const contentLabel=el('label','field',tr('内容')),content=el('textarea','memory-content');content.value=row.content||'';content.rows=8;content.maxLength=2000;content.required=true;contentLabel.append(content);
 const counter=el('div','memory-counter');const count=()=>{counter.textContent=`${content.value.length} / 2000`;};content.addEventListener('input',count);count();
 const tagsLabel=el('label','field',tr('标签')),tags=el('input');tags.value=(row.tags||[]).join('，');tags.placeholder=tr('多个标签用逗号分隔');tags.maxLength=1600;tagsLabel.append(tags);
 const error=el('p','memory-edit-error');error.setAttribute('role','alert');
 const back=async()=>{await openCatalog('memory');const search=$('.modal-search input',modalBody);if(search){search.value=query;renderCatalog(query);}};
 const buttons=el('div','dialog-actions'),cancel=button(tr('取消'),'secondary-button',back),save=el('button','primary-button',tr('保存修改'));save.type='submit';buttons.append(cancel,save);
 form.append(contentLabel,counter,tagsLabel,error,buttons);modalBody.append(form);content.focus();
 form.addEventListener('submit',async event=>{
  event.preventDefault();error.textContent='';save.disabled=true;cancel.disabled=true;
  try{await api('memory-edit',{id:row.id,revision:row.revision,content:content.value,tags:tags.value.split(/[,，、\\n]+/).map(t=>t.trim()).filter(Boolean)});await back();toast(tr('记忆已更新'));}
  catch(exc){error.textContent=exc.message;}
  finally{save.disabled=false;cancel.disabled=false;}
 });
}
async function settings(initial='connection'){
 const sequence=openModal(tr('设置'));const data=await api('catalog?kind=settings');if(sequence!==modalSequence)return;
 const tabs=el('div','settings-tabs'),connection=el('div'),appearance=el('div'),language=el('div','language-pane');let appearanceStarted=false;
 const selectTab=key=>{language.hidden=key!=='language';connection.hidden=key!=='connection';appearance.hidden=key!=='appearance';for(const b of tabs.children)b.classList.toggle('active',b.dataset.settingsTab===key);if(key==='appearance'&&!appearanceStarted){appearanceStarted=true;settingsCleanup=window.MoonAppearance.editor(appearance,{el,button,api,toast});}};
 const tabNames={connection:'模型与连接',appearance:'外观与调色板',language:'语言'};
 for(const [key,label] of Object.entries(tabNames)){
  const b=button(tr(label),'',()=>selectTab(key));b.dataset.settingsTab=key;tabs.append(b);
 }
 const languageTitle=el('div','language-label',tr('界面语言'));
 const choices=el('div','language-options');choices.setAttribute('role','group');
 function syncLanguages(){
  choices.setAttribute('aria-label',tr('界面语言'));
  for(const b of choices.children)b.setAttribute('aria-pressed',String(b.lang===document.documentElement.lang));
 }
 for(const [code,name] of Object.entries(languages)){
  const option=button(name,'',async()=>{
   if(code===document.documentElement.lang||choices.hasAttribute('aria-busy'))return;
   choices.setAttribute('aria-busy','true');
   try{await api('language',{language:code});}finally{choices.removeAttribute('aria-busy');}
   document.documentElement.lang=code;
   localizeShell();
   for(const b of menu.children)b.textContent=picker.querySelector(`option[value="${b.value}"]`).textContent;
   for(const entry of [...itemCache.values(),...activityCache.values()]) entry.signature=null;
   renderState();renderSessions();renderAttachments();
   if(sequence!==modalSequence)return;
   $('#modal-title').textContent=tr('设置');
   for(const b of tabs.children)b.textContent=tr(tabNames[b.dataset.settingsTab]);
   languageTitle.textContent=tr('界面语言');syncLanguages();
   for(const refresh of refreshFields)refresh();
   settingsCleanup?.redraw?.();
  });
  option.lang=code;choices.append(option);
 }
 syncLanguages();language.append(languageTitle,choices);modalBody.append(tabs,connection,appearance,language);
 const refreshFields=[];

 const form=el('form'),grid=el('div','settings-grid'),fields={};
 for(const [name,label,type,wide] of [['base_url','API Base URL','url',true],['api_key','API Key','password',true],['model','模型 ID','text',true],['temperature','温度（0–2）','number',false],['max_tokens','输出上限','number',false],['workspace','工作目录','text',true]]){
  const wrapper=el('label',`field${wide?' wide':''}`,tr(label)),field=el('input');field.name=name;field.type=type;field.value=name==='api_key'?'':data[name];field.required=name!=='api_key';fields[name]=field;
  if(name==='api_key'){field.autocomplete='off';field.placeholder=data.has_key?tr('已配置 · 留空保留原 Key'):tr('输入 Key（仅保存在本机）');}
  if(name==='base_url')field.placeholder=tr('服务地址（含版本路径）');
  if(name==='temperature'){field.min=0;field.max=2;field.step=.1;}if(name==='max_tokens'){field.min=256;field.max=131072;field.step=1;}
  refreshFields.push(()=>{wrapper.firstChild.nodeValue=tr(label);if(name==='api_key')field.placeholder=tr(data.has_key?'已配置 · 留空保留原 Key':'输入 Key（仅保存在本机）');if(name==='base_url')field.placeholder=tr('服务地址（含版本路径）');});
  wrapper.append(field);grid.append(wrapper);
  if(name==='api_key'){const noKey=el('label','checkbox-row');const check=el('input');check.type='checkbox';check.name='clear_key';noKey.append(check,el('span','',tr('无 Key / 清除已保存 Key')));wrapper.append(noKey);refreshFields.push(()=>noKey.lastChild.textContent=tr('无 Key / 清除已保存 Key'));}
  if(name==='model'){
   const controls=el('div','connection-controls'),select=el('select');select.setAttribute('aria-label',tr('选择已拉取的模型'));select.disabled=true;select.append(new Option(tr('先拉取模型列表'),''));select.addEventListener('change',()=>{if(select.value)field.value=select.value;});
   const fetchButton=button(tr('拉取模型'),'secondary-button',async()=>{fetchButton.disabled=true;fetchButton.textContent=tr('拉取中…');status.textContent='';try{const values=Object.fromEntries(new FormData(form));values.clear_key=form.elements.clear_key.checked;const result=await api('models',values);select.replaceChildren(...result.models.map(m=>new Option(m,m)));select.disabled=false;if(result.models.includes(field.value))select.value=field.value;else{select.selectedIndex=-1;status.textContent=tr('请选择模型，或继续手动填写。');}status.textContent=tr("已拉取 {0} 个模型",result.models.length); }catch(error){status.textContent=error.message;}finally{fetchButton.disabled=false;fetchButton.textContent=tr('拉取模型');}});controls.append(select,fetchButton);wrapper.append(controls);refreshFields.push(()=>{select.setAttribute('aria-label',tr('选择已拉取的模型'));if(select.disabled)select.options[0].text=tr('先拉取模型列表');fetchButton.textContent=tr(fetchButton.disabled?'拉取中…':'拉取模型');});
  }
 }
 const temp=fields.temperature,autoTemp=el('input');
 autoTemp.readOnly=true;autoTemp.value=tr('自动（Claude）');autoTemp.setAttribute('aria-label',tr('温度'));temp.after(autoTemp);
 const syncTemperature=()=>{
  const automatic=/claude/i.test(fields.model.value);
  temp.hidden=automatic;temp.readOnly=automatic;autoTemp.hidden=!automatic;
  temp.style.display=automatic?'none':'';autoTemp.style.display=automatic?'':'none';
 };
 fields.model.addEventListener('input',syncTemperature);
 grid.querySelector('select').addEventListener('change',syncTemperature);
 syncTemperature();
 const status=el('div','connection-status');status.setAttribute('role','status');grid.append(status);
 form.append(grid,el('p','settings-note',tr('兼容 OpenAI 接口。模型连接、Key 与工作目录保存在本机 OpenMoon 配置中。')));
 const buttons=el('div','dialog-actions');buttons.append(button(tr('MCP 连接'),'secondary-button',()=>openCatalog('mcp')));const submit=el('button','primary-button',tr('保存并切换'));submit.type='submit';submit.disabled=state?.busy;buttons.append(submit);form.append(buttons);connection.append(form);
 form.addEventListener('submit',guarded(async e=>{e.preventDefault();submit.disabled=true;try{const values=Object.fromEntries(new FormData(form));values.clear_key=form.elements.clear_key.checked;await api('settings',values);fields.api_key.value='';currentDir='';closeModal();toast(tr('连接已保存，模型已切换'));}finally{submit.disabled=false;}}));
 refreshFields.push(()=>{
  autoTemp.value=tr('自动（Claude）');autoTemp.setAttribute('aria-label',tr('温度'));
  form.querySelector('.settings-note').textContent=tr('兼容 OpenAI 接口。模型连接、Key 与工作目录保存在本机 OpenMoon 配置中。');
  buttons.firstChild.textContent=tr('MCP 连接');submit.textContent=tr('保存并切换');
 });
 selectTab(initial);
}
const commands=()=>[
 [tr('新对话'),'plus','Ctrl / ⌘ N',()=>actions.new()],[tr('查找当前对话'),'search','',()=>actions.find()],[tr('工作区'),'terminal','',()=>actions.inspector()],[tr('文件'),'folder','',()=>actions.files()],
 [tr('工具'),'tool','',()=>openCatalog('tools')],[tr('技能'),'book','',()=>openCatalog('skills')],[tr('记忆'),'memory','',()=>openCatalog('memory')],[tr('模型与目录'),'sliders','',settings],[tr('导出 Markdown'),'download','',()=>actions.export()],[tr('切换主题'),'sun','',()=>actions.theme()]
];
function commandPalette(){
 openModal(tr('搜索与命令'));const search=el('label','modal-search');search.append(icon('search'));const field=el('input');field.placeholder=tr('输入命令或会话名称…');field.setAttribute('aria-label',tr('搜索命令与会话'));search.append(field);const list=el('div');modalBody.append(search,list);
 const draw=()=>{list.replaceChildren();for(const [title,name,key,fn] of commands().filter(c=>c[0].toLocaleLowerCase().includes(field.value.toLocaleLowerCase()))){const n=button('','command-row',async()=>{modalSequence++;modal.close();await fn();});n.append(icon(name),el('span','',title),el('kbd','',key));list.append(n);}
  for(const s of sessions.filter(s=>field.value&&s.title.includes(field.value))){const n=button('','command-row',async()=>{if(!busyGuard())return;await api('load',{path:s.path});closeModal();});n.append(icon('chat'),el('span','',s.title));list.append(n);}
  if(!list.children.length)list.append(el('p','catalog-empty',tr('没有匹配的结果')));
 };field.addEventListener('input',draw);field.addEventListener('keydown',e=>{if(e.key==='ArrowDown'){e.preventDefault();$('button',list)?.focus();}if(e.key==='Enter')$('button',list)?.click();});draw();field.focus();
}
function findMessages(scroll=true){const q=$('#find-input').value.toLocaleLowerCase();const found=[];for(const [id,entry] of itemCache){const row=state?.items.find(i=>i.id===id);const match=!!q&&['user','assistant'].includes(row?.kind)&&row.text.toLocaleLowerCase().includes(q);entry.node.classList.toggle('match',match);if(match)found.push(entry.node);}$('#find-count').textContent=q?tr("{0} 条",found.length):'';if(scroll)found[0]?.scrollIntoView({block:'center',behavior:'smooth'});}
$('#find-input').addEventListener('input',()=>findMessages());
function closeMobileNav(){$('#workspace').classList.remove('mobile-nav');}
const actions={
 new:async()=>{if(!busyGuard())return;await api('new',{});closeMobileNav();input.focus();await refreshSessions();},
 sidebar:()=>{if(innerWidth<=760)$('#workspace').classList.toggle('mobile-nav');else $('#workspace').classList.toggle('sidebar-hidden');},
 inspector:()=>showInspector($('#inspector-toggle').getAttribute('aria-expanded')!=='true'),files:()=>{showInspector(true);setTab('files');},
 settings,commands:commandPalette,theme:()=>settings('appearance'),
 attach:()=>$('#file-input').click(),stop:async()=>{await api('cancel',{});toast(tr('已请求停止'));},bottom,
 'close-modal':closeModal,'close-preview':closePreview,
 'refresh-sessions':refreshSessions,'refresh-files':()=>loadFiles(),
 find:()=>{$('#find-bar').hidden=false;$('#find-input').focus();},
 'close-find':()=>{$('#find-bar').hidden=true;$('#find-input').value='';findMessages(false);},
 export:async()=>{const data=await api('export');const text=`# ${data.title}\n\n`+data.messages.map(m=>`## ${m.role==='user'?tr('你'):'OpenMoon'}\n\n${m.content}`).join('\n\n---\n\n');const a=el('a');a.download=data.title.replace(/[\\/:*?"<>|]/g,'-')+'.md';a.href=URL.createObjectURL(new Blob([text],{type:'text/markdown;charset=utf-8'}));a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);toast(tr('已导出对话'));}
};
document.addEventListener('click',guarded(async e=>{
 const action=e.target.closest('[data-action]');if(action){const fn=actions[action.dataset.action];if(fn)await fn();return;}
 const catalog=e.target.closest('[data-catalog]');if(catalog){closeMobileNav();await openCatalog(catalog.dataset.catalog);return;}
 const tab=e.target.closest('[data-tab]');if(tab)setTab(tab.dataset.tab);
}));
document.addEventListener('keydown',guarded(async e=>{
 if((e.ctrlKey||e.metaKey)&&!e.shiftKey&&['k','n'].includes(e.key.toLowerCase())){e.preventDefault();if(modal.open||$('#permission-dialog').open)return;if(e.key.toLowerCase()==='k')commandPalette();else{if(modal.open)closeModal();await actions.new();}}
 if(e.key==='Escape'&&!modal.open&&!$('#permission-dialog').open){closeMobileNav();if(!$('#find-bar').hidden)actions['close-find']();}
}));
modal.addEventListener('cancel',e=>e.preventDefault());
transcript.addEventListener('scroll',()=>{$('#jump-bottom').hidden=nearBottom();},{passive:true});
window.addEventListener('beforeunload',e=>{if(state?.busy){e.preventDefault();e.returnValue='';}});
setInterval(updateStatus,1000);
showInspector(pref('moon.inspector',innerWidth>1200?'true':'false')==='true');resizeInput();
if(!token){$('#status-text').textContent=tr('请通过本机启动入口打开工作台');$('#status-dot').className='status-dot error';}
else{poll();refreshSessions().catch(report);}
