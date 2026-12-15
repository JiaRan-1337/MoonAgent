'use strict';
window.MoonAppearance = (()=>{
 const colors={'logo-bg':'#83edc5','logo-mark':'#112820',paper:'#101725',sidebar:'#182332',surface:'#203041',hover:'#304454',ink:'#e7f5f0',muted:'#acc3c5',line:'#45596b',accent:'#83edc5','accent-soft':'#284b49',code:'#132635',error:'#ffa8af','aurora-1':'#21caa4','aurora-2':'#5379ee','aurora-3':'#bb63dc','shadow-color':'#030914','user-bg':'#243948','assistant-bg':'#122532',selection:'#447c80','button-text':'#112820',success:'#82e6b6',warning:'#efc780'};
 const labels=()=>({paper:tr('背景底色'),sidebar:tr('侧栏 / 工作区'),surface:tr('输入框 / 弹窗'),hover:tr('悬停'),'logo-bg':tr('Logo 背景'),'logo-mark':tr('Logo 图案'),ink:tr('文本颜色'),muted:tr('次要文字'),line:tr('边框 / 分隔线'),accent:tr('强调色'),'accent-soft':tr('选中背景'),code:tr('代码背景'),error:tr('错误'),'shadow-color':tr('阴影 / 遮罩'),'user-bg':tr('用户消息'),'assistant-bg':tr('回复消息'),selection:tr('文字选区'),'button-text':tr('主按钮文字'),success:tr('成功 / 在线'),warning:tr('警告')});
 const ranges=()=>({'panel-opacity':[tr('侧栏透明度'),25,100,78,'%'],'surface-opacity':[tr('输入 / 弹窗透明度'),25,100,86,'%'],'message-opacity':[tr('消息背景透明度'),0,100,66,'%'],'border-opacity':[tr('边框透明度'),0,100,55,'%'],'aurora-opacity':[tr('渐变强度'),0,100,42,'%'],blur:[tr('玻璃模糊'),0,1,1,''],'motion-speed':[tr('动画速度'),50,200,100,'%'],'gradient-angle':[tr('渐变角度'),0,360,135,'°']});
 function preset(theme='aurora'){
  const out={theme,colors:{...colors}};for(const [k,v]of Object.entries(ranges()))out[k]=v[3];
  if(theme==='light'){Object.assign(out.colors,{paper:'#f4f5f7',sidebar:'#f3f5f7',surface:'#ffffff',hover:'#e6ebef',ink:'#233141',muted:'#536674',line:'#aebcc8',accent:'#2b6870','accent-soft':'#d8ebeb',code:'#edf1f3',error:'#a13949','user-bg':'#e4ecf2','assistant-bg':'#f7fafc','button-text':'#ffffff',success:'#256d5c',warning:'#8d6016',selection:'#c2e8df'});out['aurora-opacity']=12;}
  if(theme==='dark'){Object.assign(out.colors,{paper:'#171d25',sidebar:'#1c2531',surface:'#242f3d',hover:'#354353',ink:'#e3eaf2',muted:'#a7b6c8',accent:'#94bce5','button-text':'#142132'});out['aurora-opacity']=8;}
  out.colors['logo-bg']=out.colors.accent;
  out.colors['logo-mark']=out.colors['button-text'];
  normalize(out);
  return out;
 }
 let current=preset(),editing=false;
 function normalize(v){
  v.gradients??=[1,2,3].map(i=>v.colors['aurora-'+i]||colors['aurora-'+i]);
  v.colors['logo-bg']??=v.colors.accent;
  v.colors['logo-mark']??=v.colors['button-text'];
  v.blur=Number(v.blur>0);
  v['motion-speed']??=100;
  return v;
 }
 let frame=0;
 function preview(){
  if(!frame)frame=requestAnimationFrame(()=>apply(current));
 }
 function apply(value){
  cancelAnimationFrame(frame);frame=0;
  current=value===current?value:normalize(structuredClone(value));
  const root=document.documentElement, style=root.style;
  const theme=current.theme.startsWith('custom:')?'aurora':current.theme;
  if(root.dataset.theme!==theme)root.dataset.theme=theme;
  function set(k,v){if(style.getPropertyValue('--'+k)!==v)style.setProperty('--'+k,v);}
  for(const k of Object.keys(colors))set(k,current.colors[k]||colors[k]);
  for(const k of Object.keys(ranges())){
   if(k==='blur'||k==='motion-speed')continue;
   const v=current[k];
   set(k,k==='gradient-angle'?v+'deg':k==='aurora-opacity'?String(v/100):v+'%');
  }
  const [first,second,...rest]=current.gradients,layers=[];
  if(first)layers.push(`radial-gradient(ellipse at 9% 5%,${first},transparent 54%)`);
  if(second)layers.push(`radial-gradient(ellipse at 92% 30%,${second},transparent 61%)`);
  if(rest.length)layers.push(`linear-gradient(var(--gradient-angle),transparent 25%,${rest.join(',')})`);
  set('gradient-fill',layers.join(',')||'none');
  set('glass',current.blur?'blur(12px)':'none');
  set('motion',String(100/current['motion-speed']));
 }
 function sync(value){if(!editing&&value)apply(value);}
 function editor(container,helpers){
  const {el,button,api,toast}=helpers;editing=true;const original=JSON.parse(JSON.stringify(current));let draft=JSON.parse(JSON.stringify(current));
  function init(){normalize(draft);draft.builtins??={};draft.customThemes??=[];draft.hiddenThemes??=[];}
  function stash(){
   const {theme,colors}=draft;
   const snapshot={theme,colors:{...colors},gradients:[...draft.gradients]};
   for(const k of Object.keys(ranges()))snapshot[k]=draft[k];
   const item=draft.customThemes.find(t=>t.id===theme);
   if(item)item.appearance=snapshot;else draft.builtins[theme]=snapshot;
  }
  init();stash();
  const draw=()=>{
   current=normalize(draft);container.replaceChildren();
   const presets=el('div','theme-presets');
   const builtins=[['aurora',tr('渐变')],['light',tr('浅色')],['dark',tr('深色')]];
   const all=()=>[...builtins.filter(([id])=>!draft.hiddenThemes.includes(id)),...draft.customThemes.map(t=>[t.id,t.name])];
   function select(id){
    const {builtins:values,hiddenThemes,customThemes}=draft;
    const saved=customThemes.find(t=>t.id===id)?.appearance || values[id] || preset(id);
    draft={...structuredClone(saved),theme:id,builtins:values,hiddenThemes,customThemes};
    apply(draft);draw();
   }
   for(const [id,label] of all()){
    presets.append(button(label,draft.theme===id?'active':'',()=>{stash();select(id);}));
    if(draft.theme===id)presets.append(button(tr('删除'),'theme-delete-button',()=>{
     if(all().length<=1){toast(tr('至少保留一个主题'));return;}
     if(!window.confirm(tr("删除主题“{0}”？",label)))return;
     if(id.startsWith('custom:'))draft.customThemes=draft.customThemes.filter(t=>t.id!==id);
     else {draft.hiddenThemes.push(id);delete draft.builtins[id];}
     select(all()[0][0]);
    }));
   }
   presets.append(button('+','theme-add-button',()=>{
    const name=window.prompt(tr('自定义主题名称'),tr('我的主题'));if(name===null)return;
    const clean=name.trim().slice(0,40);if(!clean){toast(tr('主题名称不能为空'));return;}
    stash();const id='custom:'+Date.now().toString(36);
    draft.customThemes.push({id,name:clean,appearance:preset()});select(id);
   }));container.append(presets);
   container.append(el('h3','palette-section-title',tr('配色')));const grid=el('div','palette-grid');
   function swatch(parent,label,values,key,remove){
    const row=el('div','palette-row'),color=el('input'),hex=el('input','palette-hex');
    const alpha=el('input'),line=el('div','palette-alpha'),output=el('output');
    color.type='color';alpha.type='range';alpha.max=100;
    for(const [node,name] of [[color,tr('颜色')],[hex,tr('HEX 或 RGB')],[alpha,tr('不透明度')]])node.setAttribute('aria-label',label+' '+name);
    function update(value){
     values[key]=value;hex.value=value;color.value=value.slice(0,7);
     alpha.value=Math.round(parseInt(value.slice(7)||'ff',16)*100/255);
     output.textContent=alpha.value+'%';
    }
    function parse(text){
     const t=text.trim();
     if(/^#[a-f\d]{6}([a-f\d]{2})?$/i.test(t))return t.length===7?t+values[key].slice(7):t;
     const m=t.match(/^(?:rgb\(\s*(.*?)\s*\)|([\d,，\s]+))$/i);
     if(!m)return;
     const nums=(m[1]||m[2]).split(/\s*[,，]\s*|\s+/);
     if(nums.length===3&&nums.every(n=>/^\d{1,3}$/.test(n)&&Number(n)<=255))
      return '#'+nums.map(n=>Number(n).toString(16).padStart(2,'0')).join('')+values[key].slice(7);
    }
    function commit(text){
     const v=parse(text);
     if(!v)toast(tr('请输入 #RRGGBB、#RRGGBBAA 或 rgb(0, 128, 255)'));
     update(v||values[key]);preview();
    }
    update(values[key]);
    hex.onchange=()=>commit(hex.value);
    hex.onpaste=e=>{e.preventDefault();commit(e.clipboardData.getData('text/plain'));};
    color.oninput=()=>{update(color.value+values[key].slice(7));preview();};
    alpha.oninput=()=>{
     const byte=Math.round(Number(alpha.value)*255/100);
     update(color.value+(byte===255?'':byte.toString(16).padStart(2,'0')));preview();
    };
    const copy=button(tr('复制 RGB'),'',async()=>{
     const rgb='rgb('+color.value.slice(1).match(/../g).map(n=>parseInt(n,16)).join(', ')+')';
     try{await navigator.clipboard.writeText(rgb);toast(tr('已复制 {0}',rgb));}
     catch{hex.value=rgb;hex.select();if(document.execCommand('copy')){hex.value=values[key];toast(tr('已复制 {0}',rgb));}else toast(tr('按 Ctrl+C 复制选中的 RGB'));}
    });
    const paste=button(tr('粘贴'),'',async()=>{
     try{commit(await navigator.clipboard.readText());}
     catch{hex.select();toast(tr('按 Ctrl+V 粘贴颜色'));}
    });
    line.append(el('span','',tr('不透明度')),alpha,output);
    const tools=el('div','palette-tools');tools.append(copy,paste);
    if(remove)tools.append(button(tr('移除'),'',remove));
    row.append(el('span','',label),color,hex,line,tools);parent.append(row);
   }
   for(const [key,label]of Object.entries(labels()))swatch(grid,label,draft.colors,key);
   const stops=el('div','palette-grid');
   function redrawStops(){
    stops.replaceChildren();
    draft.gradients.forEach((_,i)=>swatch(stops,tr('渐变 {0}',i+1),draft.gradients,i,()=>{
     draft.gradients.splice(i,1);redrawStops();preview();
    }));
   }
   redrawStops();
   container.append(grid,el('h3','palette-section-title',tr('渐变')),stops,button(tr('添加渐变色'),'gradient-add',()=>{
    if(draft.gradients.length>=128)return toast(tr('最多支持 128 色'));
    draft.gradients.push(draft.colors.accent);redrawStops();preview();
   }),el('h3','palette-section-title',tr('透明与光感')));
   for(const [key,[label,min,max,,unit]]of Object.entries(ranges())){
    const row=el('label','slider-row'),slider=el('input'),output=el('output');
    slider.type=key==='blur'?'checkbox':'range';slider.min=min;slider.max=max;slider.step=key==='motion-speed'?5:1;
    slider.checked=!!draft[key];slider.value=draft[key];
    function show(){output.textContent=slider.value+unit;}
    row.append(el('span','',label),slider);
    if(key==='blur')slider.setAttribute('role','switch');
    else{show();row.append(output);}
    slider.oninput=()=>{
     const v=Number(key==='blur'?slider.checked:slider.value);
     draft[key]=v;
     if(key!=='blur')show();
     // Keep native slider feedback immediate. Commit costly page-wide paints on release.
     if(window.moonNative && key!=='motion-speed' && key!=='blur')return;
     const style=document.documentElement.style;
     if(key==='motion-speed')style.setProperty('--motion',String(100/v));
     else if(key==='blur')style.setProperty('--glass',v?'blur(12px)':'none');
     else preview();
    };
    slider.onchange=()=>apply(draft);
    container.append(row);
   }
   container.append(el('p','settings-note',tr('玻璃模糊仅影响弹窗背后的内容。动画速度为 100% 时使用默认速度。')));
   const actions=el('div','dialog-actions settings-sticky-actions');
   actions.append(button(tr('恢复渐变'),'secondary-button',()=>{
    stash();draft.hiddenThemes=draft.hiddenThemes.filter(id=>id!=='aurora');
    draft.builtins.aurora=preset();select('aurora');
   }),button(tr('撤销修改'),'secondary-button',()=>{draft=structuredClone(original);init();apply(draft);draw();}),
   button(tr('保存外观'),'primary-button',async()=>{
    stash();const saved=structuredClone(draft);await api('appearance',saved);
    Object.assign(original,saved);toast(tr('外观已保存'));
   }));container.append(actions);
  };draw();return Object.assign(()=>{editing=false;apply(original);},{redraw:draw});
 }
 apply(current);return {apply,sync,editor,preset,get current(){return current;}};
})();
