"use strict";
const languages = {"zh-CN":"简体中文", en:"English", ja:"日本語", ru:"Русский"};
function tr(key, ...values) {
 const locale = document.documentElement.lang;
 const index = ['en','ja','ru'].indexOf(locale);
 const template = Object.hasOwn(MoonMessages,key) ? MoonMessages[key][index] ?? key : key;
 return values.length ? template.replace(/\{(\d+)\}/g, (_,i)=>String(values[i])) : template;
}
// Register only static UI nodes, before the application mounts user content.
const localizeShell = (()=>{
 const bindings=[];
 function bind(root) {
  const nodes=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
  while(nodes.nextNode()) {
   const n=nodes.currentNode, original=n.nodeValue, key=original.trim();
   if(Object.hasOwn(MoonMessages,key)) bindings.push(()=>{n.nodeValue=original.replace(key,()=>tr(key));});
  }
  for(const n of root.querySelectorAll('[title],[aria-label],[placeholder],meta[name=description]')) {
   for(const attr of ['title','aria-label','placeholder','content']) {
    const key=n.getAttribute(attr);
    if(key && Object.hasOwn(MoonMessages,key)) bindings.push(()=>n.setAttribute(attr,tr(key)));
   }
  }
 }
 bind(document);
 return ()=>bindings.forEach(update=>update());
})();
localizeShell();
