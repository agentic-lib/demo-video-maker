"use strict";
const $=s=>document.querySelector(s);
const node=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
function makeId(){
  const c=globalThis.crypto;
  if(c&&typeof c.randomUUID==="function")return c.randomUUID();
  if(c&&typeof c.getRandomValues==="function"){
    const b=new Uint8Array(16);
    c.getRandomValues(b);
    b[6]=(b[6]&0x0f)|0x40;
    b[8]=(b[8]&0x3f)|0x80;
    const h=[...b].map(v=>v.toString(16).padStart(2,"0")).join("");
    return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`;
  }
  return Date.now().toString(36)+"-"+Math.random().toString(36).slice(2,10);
}
const groups=[
  {id:"product_analysis",title:"产品分析",stages:["product_analysis","feature_selection"]},
  {id:"story_design",title:"故事大纲",stages:["story_design"]},
  {id:"shot_script",title:"分镜与素材",stages:["shot_script","material_preparation"]},
  {id:"video_production",title:"视频制作",stages:["video_production"]}
];
const groupOf=id=>groups.find(g=>g.stages.includes(id))?.id||id;

let projectId=null,selected=null,project=null,liveProject=null,projectsList=[],draft=null,editorRevision=null;
let dirty=false,busy=false,feedbackDirty=false,following=true,sceneIndex=0,confirmRequest=null,changeRequest=null;
let feedbackScope="video";
const viewId=makeId();
let viewKind="workbench",chooseModeData=null,loginGateData=null,initialSnapshot=null,initialRequestedStage=null;
let theme="auto",hostTheme=null,displayMode="inline",collapsed=false,collapseUserOverridden=false;
let inlineConfirmed=false,inlineConfirmLabel=null;
let availableDisplayModes=null;
let initialized=false,lastFocusSeq=0;
let autoFullscreenAttempted=false,pendingAutoFullscreen=false;
let pendingInlineConfirm=null;
let lastReportedHeight=0,sizeReportScheduled=false,hostMaxHeight=null;

const assetBlobCache=new Map();
const assetLoadPromises=new Map();
const localPreviewCache=new Map();

// --- MCP Apps JSON-RPC 2.0 postMessage bridge ---
let rpcSeq=1;
const pendingRpc=new Map();

function sendRequest(method,params){
  const id=rpcSeq++;
  return new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>{pendingRpc.delete(id);reject(new Error("MCP bridge timeout: "+method));},30000);
    pendingRpc.set(id,{resolve:v=>{clearTimeout(timer);resolve(v);},reject:e=>{clearTimeout(timer);reject(e);}});
    window.parent.postMessage({jsonrpc:"2.0",id,method,params:params||{}},"*");
  });
}

function sendNotification(method,params){
  window.parent.postMessage({jsonrpc:"2.0",method,params:params||{}},"*");
}

function parseToolResult(res,depth=0){
  if(!res||typeof res!=="object")return res||null;
  if(res.isError){
    const errText=res.content?.find(c=>c.type==="text")?.text||res.structuredContent?.error?.message||"Tool call failed";
    throw new Error(errText);
  }
  if(res.structuredContent&&typeof res.structuredContent==="object")return res.structuredContent;
  const text=res.content?.find(c=>c.type==="text")?.text;
  if(text){
    try{
      const parsed=JSON.parse(text);
      if(depth<2&&parsed&&typeof parsed==="object"&&(parsed.isError||(parsed.structuredContent&&typeof parsed.structuredContent==="object")||Array.isArray(parsed.content))){
        return parseToolResult(parsed,depth+1);
      }
      return parsed;
    }catch(e){
      if(e instanceof SyntaxError)return {text};
      throw e;
    }
  }
  return res;
}

async function callTool(name,args){
  const res=await sendRequest("tools/call",{name,arguments:args||{}});
  return parseToolResult(res);
}

async function sendHostMessage(text){
  if(!text)return false;
  try{
    await sendRequest("ui/message",{role:"user",content:[{type:"text",text}]});
    return true;
  }catch{
    return false;
  }
}

async function openExternalLink(url){
  if(!url)return;
  try{
    await sendRequest("ui/open-link",{url});
  }catch{
    try{window.open(url,"_blank","noopener,noreferrer");}catch{}
  }
}

async function toggleDisplayMode(){
  const prev=displayMode;
  const target=displayMode==="fullscreen"?"inline":"fullscreen";
  try{
    const res=await sendRequest("ui/request-display-mode",{mode:target});
    displayMode=res?.mode||target;
    applyDisplayMode();
    if(displayMode==="fullscreen")refresh(true,{forceReportView:true}).catch(()=>{});
    else if(prev==="fullscreen")reportViewState(true);
  }catch{
    notify("当前宿主不支持切换显示模式",true);
  }
}

function reportViewState(forceReportView=false){
  if(!initialized||!projectId)return;
  if(!forceReportView&&displayMode!=="fullscreen")return;
  refresh(false,{forceReportView}).catch(()=>{});
}

async function maybeAutoOpenFullscreen(shouldTry){
  if(viewKind!=="workbench"||!shouldTry||autoFullscreenAttempted)return;
  if(!initialized||!projectId){
    pendingAutoFullscreen=true;
    return;
  }
  pendingAutoFullscreen=false;
  autoFullscreenAttempted=true;
  try{
    const res=await callTool("dvm_get_project",{project_id:projectId,claim_auto_fullscreen:true});
    if(res?.auto_fullscreen_granted!==true||displayMode==="fullscreen")return;
    const modeRes=await sendRequest("ui/request-display-mode",{mode:"fullscreen"});
    const nextMode=modeRes?.mode||"fullscreen";
    if(nextMode==="fullscreen"){
      displayMode="fullscreen";
      applyDisplayMode();
      applyCollapsed();
      refresh(true,{forceReportView:true}).catch(()=>{});
    }
  }catch{}
}

function applyViewKind(){
  document.documentElement.dataset.viewKind=viewKind;
  updateDisplayModeButton();
}

function updateDisplayModeButton(){
  const btn=$("#display-mode");
  if(!btn)return;
  btn.textContent="在侧边栏查看";
  btn.hidden=displayMode==="fullscreen"||viewKind!=="workbench";
}

function modeDisplayLabel(mode){
  return mode==="automatic"?"一键成片":"逐步骤审阅";
}

function collapsedSummaryText(){
  if(viewKind==="choose_mode"){
    if(chooseModeData?.scope==="project"){
      if(chooseModeData.decision==="switched")return "项目模式 · 已切换为"+modeDisplayLabel(chooseModeData.target_mode);
      if(chooseModeData.decision==="kept")return "项目模式 · 保持"+modeDisplayLabel(chooseModeData.current_mode);
      if(chooseModeData.stale)return "项目模式 · "+modeDisplayLabel(chooseModeData.liveMode||chooseModeData.current_mode);
      return "确认切换当前项目模式";
    }
    const mode=chooseModeData?.chosenMode||chooseModeData?.preferences?.default_mode;
    if(mode==="interactive")return "制作方式 · 逐步骤审阅";
    if(mode==="automatic")return "制作方式 · 一键成片";
    return "选择默认制作方式";
  }
  if(viewKind==="login_gate"){
    if(loginGateData?.actionTaken==="logged_in")return "登录确认 · 已完成登录";
    if(loginGateData?.actionTaken==="no_login")return "登录确认 · 无需登录";
    if(project?.source_access?.state==="ready")return "登录确认 · 已就绪";
    return "登录确认 · 等待登录";
  }
  const title=groups.find(g=>g.id===selected)?.title||project?.name||"工作台";
  if(inlineConfirmed)return title+" · "+(inlineConfirmLabel||"已确认");
  const targetStageId=initialRequestedStage||(initialSnapshot?.kind==="workbench"?initialSnapshot.stageId:null);
  const s=(targetStageId?liveStage(targetStageId):null)||(project?current():null);
  if(!s)return title;
  const st=s.state==="accepted"?"已确认":s.state==="awaiting_review"?"等待审阅":"制作中";
  return title+" · "+st;
}

function shouldAutoCollapseInline(){
  if(displayMode!=="inline")return false;
  if(viewKind==="choose_mode"){
    if(chooseModeData?.scope==="project"){
      return Boolean(chooseModeData.decision||chooseModeData.stale);
    }
    const liveMode=chooseModeData?.chosenMode||chooseModeData?.preferences?.default_mode||null;
    return Boolean(liveMode||(initialSnapshot?.kind==="choose_mode"&&liveMode!==initialSnapshot.default_mode));
  }
  if(viewKind==="login_gate"){
    if(loginGateData?.actionTaken)return true;
    const liveAccess=project?.source_access?.state||null;
    return Boolean(initialSnapshot?.kind==="login_gate"&&liveAccess!==initialSnapshot.access_state);
  }
  if(inlineConfirmed)return true;
  if(!project&&!liveProject)return false;
  const targetStageId=initialRequestedStage||(initialSnapshot?.kind==="workbench"?initialSnapshot.stageId:null)||selected;
  const live=targetStageId?liveStage(targetStageId):null;
  if(!live)return false;
  if(targetStageId==="video_production"){
    return Boolean(initialSnapshot?.kind==="workbench"&&initialSnapshot.stageId==="video_production"&&(live.state!==initialSnapshot.state||live.revision!==initialSnapshot.revision));
  }
  if(live.state==="accepted")return true;
  return Boolean(initialSnapshot?.kind==="workbench"&&initialSnapshot.stageId===targetStageId&&(live.state!==initialSnapshot.state||live.revision!==initialSnapshot.revision));
}

function applyCollapsed(){
  if(displayMode==="fullscreen")collapsed=false;
  document.documentElement.dataset.collapsed=collapsed?"true":"false";
  const btn=$("#toggle-collapse");
  if(btn){
    btn.textContent=collapsed?"展开卡片":"折叠卡片";
    btn.setAttribute("aria-expanded",collapsed?"false":"true");
  }
  const summary=$("#collapsed-summary");
  if(summary){
    summary.textContent=collapsedSummaryText();
    summary.hidden=!(displayMode==="inline"&&collapsed);
  }
  if(displayMode==="inline"){
    lastReportedHeight=0;
    scheduleSizeReport();
  }
}

function updateHostMaxHeight(ctx){
  const maxH=ctx?.containerDimensions?.maxHeight;
  if(typeof maxH==="number"&&Number.isFinite(maxH)&&maxH>0){
    hostMaxHeight=Math.floor(maxH);
  }
}

function scheduleSizeReport(){
  if(!initialized||displayMode!=="inline"||sizeReportScheduled)return;
  sizeReportScheduled=true;
  const run=()=>{
    sizeReportScheduled=false;
    if(!initialized||displayMode!=="inline")return;
    const raw=Math.ceil(document.body.getBoundingClientRect().height);
    let height=Math.max(44,raw);
    if(hostMaxHeight&&height>hostMaxHeight)height=hostMaxHeight;
    if(Math.abs(height-lastReportedHeight)<2)return;
    lastReportedHeight=height;
    sendNotification("ui/notifications/size-changed",{height});
  };
  if(typeof requestAnimationFrame==="function")requestAnimationFrame(run);
  else setTimeout(run,16);
}

function applyDisplayMode(){
  document.documentElement.dataset.displayMode=displayMode;
  updateDisplayModeButton();
  if(displayMode==="fullscreen"){
    collapsed=false;
    lastReportedHeight=0;
  }else{
    lastReportedHeight=0;
  }
  applyCollapsed();
}
applyViewKind();
applyDisplayMode();

if(typeof ResizeObserver==="function"&&document.body){
  new ResizeObserver(()=>scheduleSizeReport()).observe(document.body);
}

// --- Theme ---
const colorPreference=matchMedia("(prefers-color-scheme: dark)");
function applyTheme(){
  const resolved=theme==="auto"?(hostTheme||(colorPreference.matches?"dark":"light")):theme;
  document.documentElement.dataset.theme=resolved;
}
applyTheme();
colorPreference.addEventListener("change",applyTheme);
const themeSelect=$("#theme");
themeSelect.value=theme;
themeSelect.onchange=()=>{theme=themeSelect.value;applyTheme();};
$("#display-mode").onclick=toggleDisplayMode;
const collapseBtn=$("#toggle-collapse");
if(collapseBtn)collapseBtn.onclick=()=>{collapseUserOverridden=true;collapsed=!collapsed;applyCollapsed();};

// --- Notifications & inline confirmation (sandbox-safe, no window.confirm) ---
let noticeTimer;
function notify(text,level=false){
  clearTimeout(noticeTimer);
  const n=$("#notice");
  n.textContent=text;
  const isError=level===true||level==="error";
  const isWarn=level==="warn";
  n.className=isError?"error":isWarn?"warn":"";
  n.hidden=false;
  if(!isError&&!isWarn)noticeTimer=setTimeout(()=>n.hidden=true,7000);
}

function requestInlineConfirm(message,onAccept){
  pendingInlineConfirm={message,onAccept};
  renderConfirmBanner();
}

function clearInlineConfirm(){
  pendingInlineConfirm=null;
  renderConfirmBanner();
}

function renderConfirmBanner(){
  const existing=$("#inline-confirm-bar");
  if(existing)existing.remove();
  if(!pendingInlineConfirm)return;
  const bar=node("div","inline-confirm");
  bar.id="inline-confirm-bar";
  bar.append(
    node("span","muted",pendingInlineConfirm.message),
    button("继续",()=>{const fn=pendingInlineConfirm.onAccept;clearInlineConfirm();fn();},"primary small"),
    button("取消",()=>clearInlineConfirm(),"small")
  );
  const app=$("#app");
  if(app)app.prepend(bar);
}

// --- State helpers ---
const stage=id=>project?.stages?.find(s=>s.id===id);
const liveStage=id=>(liveProject||project)?.stages?.find(s=>s.id===id);
const current=()=>selected==="product_analysis"&&stage("feature_selection")&&stage("product_analysis")?.state==="accepted"?stage("feature_selection"):stage(selected);
const canEdit=()=>!!current()&&["accepted","awaiting_review"].includes(current().state)&&project.control!=="cancelled";
function button(text,fn,cls=""){const b=node("button",cls,text);b.type="button";b.onclick=fn;return b;}
function markDirty(){dirty=true;updateActions();}
function get(path){return path.reduce((v,k)=>v?.[k],draft);}
function set(path,value){let o=draft;for(const k of path.slice(0,-1)){if(o[k]===undefined)o[k]={};o=o[k];}o[path.at(-1)]=value;markDirty();syncScenario();}

function input(label,path,type="text",options,ariaLabel){
  const wrap=node("label","field");
  if(label)wrap.append(node("span","field-label",label));
  let control;
  if(options){
    control=node("select");
    for(const [value,text]of options)control.append(new Option(text,value));
    control.value=get(path)??"";
  }else if(type==="line"){
    control=node("input");
    control.type="text";
    control.value=get(path)??"";
  }else{
    control=node(type==="number"?"input":"textarea");
    if(type==="number"){control.type="number";control.min="0.0416667";control.max="300";control.step="any";}
    else control.rows=path.at(-1)==="story"?4:2;
    control.value=get(path)??"";
  }
  control.id="f_"+path.join("_");
  if(!label&&ariaLabel)control.setAttribute("aria-label",ariaLabel);
  control.disabled=!canEdit();
  control.oninput=()=>set(path,type==="number"?Number(control.value):control.value);
  wrap.append(control);
  return wrap;
}

function radioGroup(label,path,options,asHeading=false){
  const row=node("div","inline-field");
  row.append(asHeading?node("h3","",label):node("span","field-label",label));
  const group=node("div","radio-group");
  group.setAttribute("role","radiogroup");
  group.setAttribute("aria-label",label);
  group.id="f_"+path.join("_");
  const name="radio_"+path.join("_");
  const currentVal=get(path)??options[0]?.[0]??"";
  for(const [value,text]of options){
    const opt=node("label","radio-option");
    const r=node("input");
    r.type="radio";r.name=name;r.value=value;r.checked=currentVal===value;r.disabled=!canEdit();
    r.onchange=()=>{if(r.checked)set(path,value);};
    opt.append(r,node("span","",text));
    group.append(opt);
  }
  row.append(group);
  return row;
}

function renderExportVideoButton(assetId){
  const btn=button("导出视频",async()=>{
    if(!project?.id)return;
    btn.disabled=true;
    try{
      const args={project_id:project.id};
      if(assetId)args.asset_id=assetId;
      const res=await callTool("dvm_export_video",args);
      notify("已导出并在文件管理器中定位："+(res?.filename||res?.path||""));
    }catch(err){
      notify(err?.message||"导出视频失败。",true);
    }finally{
      btn.disabled=false;
    }
  },"small");
  return btn;
}

function block(title,subtitle){const n=node("section","section");if(title){const h=node("h3","",title);if(subtitle)h.append(" ",node("span","muted",subtitle));n.append(h);}return n;}
function waiting(text,spinning=true){const n=node("div","waiting");n.setAttribute("role","status");if(spinning)n.append(node("span","spinner"));n.append(node("span","",text));return n;}

function setDraft(){
  const s=current();
  editorRevision=s?.revision;
  draft=structuredClone(s?.content||s?.template||{});
  if(selected==="story_design"){
    const chosen=draft.scenarios?.find(v=>v.id===draft.selected_scenario_id);
    if(chosen)for(const k of ["product_user","pain","outcome"])if(draft[k]===undefined)draft[k]=chosen[k]||"";
  }
  sceneIndex=Math.min(sceneIndex,Math.max(0,(draft.scenes?.length||1)-1));
}

function syncScenario(){
  if(selected!=="story_design"||!draft.selected_scenario_id)return;
  const s=draft.scenarios?.find(v=>v.id===draft.selected_scenario_id);
  if(s){
    s.title=draft.story_title;s.story=draft.story;s.steps=structuredClone(draft.outline);
    for(const k of ["product_user","pain","outcome"])if(draft[k]!==undefined)s[k]=draft[k];
  }
}

function chooseScenario(s){
  syncScenario();
  draft.selected_scenario_id=s.id;draft.story_title=s.title;draft.story=s.story;draft.outline=structuredClone(s.steps);
  for(const k of ["product_user","pain","outcome"])draft[k]=s[k]||"";
  markDirty();renderEditor();
}

// --- Chunked MCP asset loading (for scene clips, final video fallback & images) ---
const MCP_CHUNK_LENGTH=524288;
const MAX_INLINE_VIDEO_BYTES=32*1024*1024;
const MAX_DATA_URL_BYTES=8*1024*1024;

function base64ToBytes(b64){
  const bin=atob(b64);
  const out=new Uint8Array(bin.length);
  for(let i=0;i<bin.length;i++)out[i]=bin.charCodeAt(i);
  return out;
}

function bytesToBase64(parts,totalSize){
  const merged=new Uint8Array(totalSize);
  let pos=0;
  for(const p of parts){merged.set(p,pos);pos+=p.length;}
  const chunks=[];
  for(let i=0;i<merged.length;i+=0x8000){
    chunks.push(String.fromCharCode.apply(null,merged.subarray(i,i+0x8000)));
  }
  return btoa(chunks.join(""));
}

function ensureEntryDataUrl(entry){
  if(entry.dataUrl)return entry.dataUrl;
  if(!entry.parts||entry.size>MAX_DATA_URL_BYTES)return null;
  entry.dataUrl="data:"+entry.mime+";base64,"+bytesToBase64(entry.parts,entry.size);
  return entry.dataUrl;
}

function shouldSeekSceneStart(asset,sourceStart,duration){
  if(!(sourceStart>0))return false;
  if(asset?.metadata?.source_asset_id)return false;
  return Number.isFinite(duration)&&sourceStart<duration-0.1;
}

async function loadAssetBlobUrl(projId,assetId,maxBytes=null){
  const key=projId+":"+assetId;
  const checkLimit=size=>{
    if(maxBytes&&typeof size==="number"&&size>maxBytes){
      throw new Error("视频体积超过内联播放上限（"+Math.round(maxBytes/(1024*1024))+" MB）");
    }
  };
  if(assetBlobCache.has(key)){
    const cached=assetBlobCache.get(key);
    checkLimit(cached.size);
    return cached;
  }
  if(assetLoadPromises.has(key)){
    const entry=await assetLoadPromises.get(key);
    checkLimit(entry.size);
    return entry;
  }
  const promise=(async()=>{
    const parts=[];
    let offset=0,mime="application/octet-stream",done=false,totalBytes=0;
    while(!done){
      const chunk=await callTool("dvm_read_asset_chunk",{project_id:projId,asset_id:assetId,offset,length:MCP_CHUNK_LENGTH});
      checkLimit(chunk.total_size);
      mime=chunk.mime_type||mime;
      if(chunk.data_base64){
        const bytes=base64ToBytes(chunk.data_base64);
        parts.push(bytes);
        totalBytes+=bytes.length;
        checkLimit(totalBytes);
      }
      offset=chunk.next_offset;
      done=Boolean(chunk.done)||chunk.length===0;
    }
    const blob=new Blob(parts,{type:mime});
    const url=URL.createObjectURL(blob);
    const entry={url,mime,size:totalBytes,parts:totalBytes<=MAX_DATA_URL_BYTES?parts:null,dataUrl:null};
    assetBlobCache.set(key,entry);
    return entry;
  })();
  assetLoadPromises.set(key,promise);
  try{return await promise;}finally{assetLoadPromises.delete(key);}
}

function mountVideoWithFallback(slot,assetId,preview,{streamLabel,fallbackReason,onMediaReady,showExportButton=false}){
  if(!assetId&&(!preview||!preview.available||!preview.video_stream_url)){
    renderLocalPreviewFallback(slot,preview?.workbench_url,fallbackReason,showExportButton?renderExportVideoButton(assetId):null);
    return;
  }
  slot.replaceChildren();
  const media=node("video","preview");
  media.controls=true;
  media.preload="metadata";
  const bar=node("div","video-preview-bar");
  const statusSpan=node("span","muted",streamLabel);
  bar.append(statusSpan);
  const barActions=node("div","video-preview-actions");
  let blobEntry=null;
  if(preview?.workbench_url){
    const openLink=node("a","muted","点击打开本地预览");
    openLink.href=preview.workbench_url;
    openLink.target="_blank";
    openLink.rel="noopener noreferrer";
    openLink.onclick=e=>{e.preventDefault();openExternalLink(preview.workbench_url);};
    barActions.append(openLink);
  }
  if(showExportButton)barActions.append(renderExportVideoButton(assetId));
  if(barActions.childNodes.length)bar.append(barActions);
  slot.append(media,bar);

  let mode="init";
  let degraded=false;
  const degrade=reason=>{
    if(degraded)return;
    degraded=true;
    mode="degraded";
    renderLocalPreviewFallback(slot,preview?.workbench_url,reason||fallbackReason,showExportButton?renderExportVideoButton(assetId):null);
  };
  const isDegraded=()=>degraded;

  const loadViaMcpChannel=()=>{
    if(!assetId){degrade(fallbackReason);return;}
    mode="loading_blob";
    statusSpan.textContent="宿主沙箱限制本地流式地址，正在通过 MCP 通道加载视频…";
    loadAssetBlobUrl(project.id,assetId,MAX_INLINE_VIDEO_BYTES)
      .then(entry=>{
        if(degraded)return;
        blobEntry=entry;
        mode="blob";
        statusSpan.textContent="视频已通过 MCP 通道加载";
        media.src=entry.url;
        media.load();
      })
      .catch(err=>{
        const msg=err?.message?err.message+"，请点击下方链接打开本地预览。":fallbackReason;
        degrade(msg);
      });
  };

  media.addEventListener("error",()=>{
    if(degraded)return;
    if(mode==="stream"){
      loadViaMcpChannel();
      return;
    }
    if(mode==="blob"){
      const dataUrl=blobEntry&&ensureEntryDataUrl(blobEntry);
      if(dataUrl){
        mode="data";
        media.src=dataUrl;
        media.load();
        return;
      }
      degrade(fallbackReason);
      return;
    }
    if(mode==="data"){
      degrade(fallbackReason);
    }
  });

  media.addEventListener("loadedmetadata",()=>scheduleSizeReport());
  if(onMediaReady)onMediaReady(media,isDegraded);

  if(preview&&preview.available&&preview.video_stream_url){
    mode="stream";
    media.src=preview.video_stream_url;
  }else{
    loadViaMcpChannel();
  }
}

function mcpSceneMediaPreview(assetId,sourceStart){
  const asset=project.assets.find(a=>a.id===assetId);
  if(!asset)return waiting("素材准备中…");
  const container=node("div","scene-media-slot");
  const localKey=project.id+":shot:"+asset.id;

  const attachSeek=media=>{
    if(!sourceStart)return;
    let sought=false;
    media.addEventListener("loadedmetadata",()=>{
      if(sought)return;
      if(shouldSeekSceneStart(asset,sourceStart,media.duration)){
        sought=true;
        try{media.currentTime=sourceStart;}catch{}
      }
    });
  };

  const mountLocalStream=(preview,fallbackReason)=>{
    if(asset.kind!=="image"){
      mountVideoWithFallback(container,asset.id,preview,{
        streamLabel:"片段由本机 Web 服务流式播放",
        fallbackReason:fallbackReason||"当前宿主沙箱限制直接播放本地片段，点击下方链接打开本地预览。",
        onMediaReady:media=>attachSeek(media),
      });
      return;
    }
    if(!preview||!preview.available||!preview.video_stream_url){
      renderLocalPreviewFallback(container,preview?.workbench_url,fallbackReason||"本地预览服务暂不可用，请点击打开本地预览查看素材。");
      return;
    }
    container.replaceChildren();
    const img=node("img","preview");
    img.alt=asset.label||"素材预览";
    let degraded=false;
    img.addEventListener("error",()=>{
      if(degraded)return;
      degraded=true;
      renderLocalPreviewFallback(container,preview.workbench_url,"当前宿主沙箱限制直接显示本地图片，点击下方链接打开本地预览。");
    });
    img.src=preview.video_stream_url;
    container.append(img);
  };

  const loadViaLocalPreview=fallbackReason=>{
    if(localPreviewCache.has(localKey)){
      mountLocalStream(localPreviewCache.get(localKey),fallbackReason);
      return;
    }
    container.replaceChildren(waiting("正在连接本地视频预览服务…"));
    callTool("dvm_ensure_local_preview",{project_id:project.id,asset_id:asset.id,stage:"shot_script",theme,start_server:true})
      .then(preview=>{localPreviewCache.set(localKey,preview);mountLocalStream(preview,fallbackReason);})
      .catch(()=>mountLocalStream(null,fallbackReason));
  };

  // All videos try localhost Range bridge first, then fall back to MCP blob/data URL, then external link.
  if(asset.kind!=="image"){
    loadViaLocalPreview("当前宿主沙箱限制直接播放本地片段，请点击打开本地预览。");
    return container;
  }

  // Lightweight image assets still load directly via MCP chunks with data-URL & local fallback.
  const key=project.id+":"+asset.id;
  const renderImage=entry=>{
    container.replaceChildren();
    const img=node("img","preview");
    img.alt=asset.label||"素材预览";
    let triedDataUrl=false;
    img.addEventListener("error",()=>{
      if(!triedDataUrl){
        triedDataUrl=true;
        const dataUrl=ensureEntryDataUrl(entry);
        if(dataUrl){img.src=dataUrl;return;}
      }
      loadViaLocalPreview("当前宿主沙箱限制直接显示内联图片，请点击打开本地预览。");
    });
    img.src=entry.url;
    container.append(img);
  };
  if(assetBlobCache.has(key)){
    renderImage(assetBlobCache.get(key));
  }else{
    container.append(waiting("正在加载图片预览…"));
    loadAssetBlobUrl(project.id,asset.id)
      .then(entry=>renderImage(entry))
      .catch(()=>loadViaLocalPreview("图片预览加载失败，请点击打开本地预览。"));
  }
  return container;
}

// --- Stage editors ---
function analysisEditor(body){
  const mode=block();
  mode.append(radioGroup("介绍方式",["presentation_mode"],[["feature","按功能介绍"],["scenario","按场景介绍"]],true));
  body.append(mode);
  const catalog=block("功能清单","（勾选要介绍的功能）"),list=node("div","feature-list");
  (draft.features||[]).forEach((feature,i)=>{
    const card=node("article","feature-card"),head=node("div","feature-head"),check=node("input");
    check.type="checkbox";check.setAttribute("aria-label","采用功能 "+(i+1));
    check.checked=(draft.selected_ids||[]).includes(feature.id);check.disabled=!canEdit();
    check.onchange=()=>{const ids=new Set(draft.selected_ids||[]);check.checked?ids.add(feature.id):ids.delete(feature.id);draft.selected_ids=[...ids];markDirty();};
    head.append(check,input(null,["features",i,"title"],"line",null,"功能名称"));
    card.append(head,input(null,["features",i,"description"],"text",null,"功能说明"));
    list.append(card);
  });
  const add=button("＋ 添加功能清单",()=>{draft.features.push({id:"f_"+makeId(),title:"",description:"",evidence:[]});markDirty();renderEditor();},"small");
  add.disabled=!canEdit();catalog.append(list,add);body.append(catalog);
}

function storyEditor(body){
  const analysis=stage("feature_selection")?.content||stage("product_analysis")?.content;
  if(analysis?.presentation_mode==="scenario"){
    const candidates=block("备选场景"),grid=node("div","scenario-grid");
    (draft.scenarios||[]).forEach((s,i)=>{
      const chosen=s.id===draft.selected_scenario_id;
      const card=button("",()=>chooseScenario(s),"scenario-card"+(chosen?" chosen":""));
      card.disabled=!canEdit();
      card.setAttribute("aria-pressed",chosen?"true":"false");
      const main=node("span","scenario-main");
      main.append(node("strong","scenario-title",s.title||""));
      const desc=s.product_user||s.story;
      if(desc)main.append(node("span","muted scenario-desc",desc));
      card.append(node("span","scenario-index",String(i+1).padStart(2,"0")),main);
      grid.append(card);
    });
    candidates.append(grid);body.append(candidates);
  }
  const detail=block();detail.append(input("简介",["story_title"],"line"));
  if(analysis?.presentation_mode==="scenario"){const row=node("div","two-column");row.append(input("产品使用者",["product_user"]),input("主要痛点",["pain"]));detail.append(row);}
  detail.append(input("场景故事",["story"]));
  if(analysis?.presentation_mode==="scenario")detail.append(input("预期业务结果",["outcome"]));
  const outline=block("演示大纲");
  (draft.outline||[]).forEach((s,i)=>{
    const row=node("div","outline-row");
    row.append(node("span","muted",String(i+1).padStart(2,"0")),input("步骤 "+(i+1),["outline",i,"title"],"line"));
    for(const [label,action]of [["↑",()=>{if(i)[draft.outline[i-1],draft.outline[i]]=[draft.outline[i],draft.outline[i-1]];}],["↓",()=>{if(i<draft.outline.length-1)[draft.outline[i+1],draft.outline[i]]=[draft.outline[i],draft.outline[i+1]];}],["×",()=>draft.outline.splice(i,1)]]){
      const b=button(label,()=>{action();markDirty();syncScenario();renderEditor();},"small quiet");
      b.disabled=!canEdit();row.append(b);
    }
    outline.append(row);
  });
  const add=button("＋ 添加步骤",()=>{draft.outline.push({id:"step_"+makeId(),title:""});markDirty();syncScenario();renderEditor();},"small");
  add.disabled=!canEdit();outline.append(add);detail.append(outline);body.append(detail);
}

function shotEditor(body){
  const scenes=draft.scenes||[],material=stage("material_preparation"),layout=node("div","shot-layout"),nav=node("nav","scene-nav");
  nav.setAttribute("aria-label","分镜列表");
  const isShotOnlyInline=displayMode==="inline"&&initialRequestedStage==="shot_script";
  const reusable=project.scene_materials?.reusable_materials||[];
  const shotAccepted=!isShotOnlyInline&&current().state==="accepted";
  const makingMaterials=shotAccepted&&material?.state==="running"&&project.control!=="paused"&&project.control!=="cancelled";
  scenes.forEach((s,i)=>{
    const ready=!isShotOnlyInline&&reusable.some(m=>m.scene_id===s.id);
    const sceneLoading=makingMaterials&&!ready;
    const b=button("",()=>{sceneIndex=i;renderEditor();},"scene-button"+(i===sceneIndex?" active":"")+(sceneLoading?" loading":""));
    const metaText=ready?s.duration_seconds+" 秒 · 素材就绪":makingMaterials?s.duration_seconds+" 秒 · 素材制作中":s.duration_seconds+" 秒";
    b.append(node("span","scene-index",String(i+1).padStart(2,"0")),node("strong","",s.title||"未命名分镜"),node("small","muted",metaText));
    nav.append(b);
  });
  const add=button("＋ 添加镜头",()=>{draft.scenes.push({id:"scene_"+makeId(),title:"",visual_description:"",duration_seconds:3,narration:"",caption:"",direction:{},recording_script:{}});sceneIndex=draft.scenes.length-1;markDirty();renderEditor();},"small");
  add.disabled=!canEdit();nav.append(add);layout.append(nav);
  const scene=scenes[sceneIndex];
  if(!scene){layout.append(waiting("等待 Agent 生成分镜…",current().state==="running"));body.append(layout);return;}
  const i=sceneIndex,main=block(),m=isShotOnlyInline?null:reusable.find(v=>v.scene_id===scene.id);
  const changed=dirty&&JSON.stringify(scene)!==JSON.stringify(current().content?.scenes?.find(v=>v.id===scene.id));
  if(m&&!changed){
    main.append(mcpSceneMediaPreview(m.asset_id,m.source_start));
  }else if(makingMaterials){
    main.append(waiting("素材制作中，准备好后自动展示…",true));
  }
  const titleRow=node("div","shot-title-row");
  titleRow.append(input("镜头名称",["scenes",i,"title"],"line"),input("时长（秒）",["scenes",i,"duration_seconds"],"number"));
  main.append(titleRow,input("旁白",["scenes",i,"narration"]),input("字幕",["scenes",i,"caption"]),input("画面与动作",["scenes",i,"visual_description"]));
  if(shotAccepted){
    const redo=button("保存并重制此镜头素材",()=>confirmCurrent(true),"small");
    redo.id="remake-scene";redo.disabled=!dirty||busy;main.append(redo);
  }
  const side=block("录制脚本 · 执行细节");
  side.append(
    input("起始画面",["scenes",i,"direction","start_state"]),
    input("操作顺序",["scenes",i,"recording_script","actions"]),
    input("确切输入 / 指令",["scenes",i,"recording_script","input_text"]),
    input("等待与结果停留",["scenes",i,"recording_script","waits"]),
    input("结束画面",["scenes",i,"direction","end_state"]),
    input("必须展示的事件",["scenes",i,"direction","required_event"]),
    input("高亮区域",["scenes",i,"direction","focal_target"]),
    input("镜头与取景",["scenes",i,"direction","motion_intent"])
  );
  const details=node("details"),more=block();details.append(node("summary","muted","节奏与连续性"));
  for(const [label,key]of [["镜头目的","story_goal"],["剪辑时机","timing_note"],["必须保留","must_keep"],["连续性","continuity_note"]])more.append(input(label,["scenes",i,"direction",key]));
  details.append(more);side.append(details);
  layout.append(main,side);body.append(layout);
  if(makingMaterials){
    body.append(waiting("正在根据已确认分镜准备素材，完成后在本页确认进入视频制作。",true));
  }
}

// --- Large final video player with local Web service + CSP fallback ---
function renderLocalPreviewFallback(slot,workbenchUrl,reasonText,extraAction){
  slot.replaceChildren();
  const box=node("div","video-fallback");
  box.append(node("p","muted",reasonText||"当前宿主沙箱限制直接播放本地大视频，请打开本地预览查看完整成片。"));
  const actions=node("div","video-fallback-actions");
  if(workbenchUrl){
    const link=node("a","video-fallback-link","点击打开本地预览");
    link.href=workbenchUrl;
    link.target="_blank";
    link.rel="noopener noreferrer";
    link.onclick=e=>{e.preventDefault();openExternalLink(workbenchUrl);};
    actions.append(link);
    const copyBtn=button("复制预览链接",async()=>{
      try{await navigator.clipboard.writeText(workbenchUrl);notify("本地预览链接已复制");}
      catch{notify("链接："+workbenchUrl);}
    },"small");
    actions.append(copyBtn);
  }else{
    actions.append(node("p","muted","本地预览服务暂不可用，请通过 CLI 运行 demovideo workbench open 查看成片。"));
  }
  if(extraAction)actions.append(extraAction);
  box.append(actions);
  slot.append(box);
}

function videoPlayer(){
  const wrap=node("div","video-player");
  const playerSlot=node("div","video-slot");
  playerSlot.append(waiting("正在连接本地视频预览服务…"));
  wrap.append(playerSlot);
  const chapters=project.video_chapters||[];
  const assetId=draft.video_asset_id;
  const cacheKey=project.id+":"+(assetId||"");

  const mountVideo=preview=>{
    mountVideoWithFallback(playerSlot,assetId,preview,{
      streamLabel:"大视频由本机 Web 服务流式播放",
      fallbackReason:"当前宿主沙箱限制直接播放本地大视频，点击下方链接打开本地预览。",
      showExportButton:true,
      onMediaReady:(media,isDegraded)=>{
        if(!chapters.length)return;
        const nav=node("nav","video-chapters");
        nav.setAttribute("aria-label","成片分镜导航");
        const fmt=t=>Math.floor(t/60)+":"+String(Math.floor(t%60)).padStart(2,"0");
        const buttons=chapters.map((c,i)=>{
          const b=button(String(i+1).padStart(2,"0")+" · "+c.title+"  "+fmt(c.start_seconds),()=>{
            if(isDegraded())return;
            const seek=()=>{media.currentTime=c.start_seconds;highlight();};
            if(media.readyState>=1)seek();
            else{media.addEventListener("loadedmetadata",seek,{once:true});media.load();}
          },"chapter-button small");
          b.dataset.sceneId=c.scene_id;b.title=c.title;nav.append(b);return b;
        });
        function highlight(){
          let active=-1;
          for(let i=0;i<chapters.length;i++)if(media.currentTime+0.001>=chapters[i].start_seconds&&media.currentTime<chapters[i].start_seconds+chapters[i].duration_seconds)active=i;
          buttons.forEach((b,i)=>{b.classList.toggle("active",i===active);if(i===active)b.setAttribute("aria-current","true");else b.removeAttribute("aria-current");});
        }
        media.addEventListener("timeupdate",highlight);
        media.addEventListener("seeked",highlight);
        highlight();
        playerSlot.append(nav);
      },
    });
  };

  if(localPreviewCache.has(cacheKey)){
    mountVideo(localPreviewCache.get(cacheKey));
  }else{
    callTool("dvm_ensure_local_preview",{project_id:project.id,asset_id:assetId,stage:"video_production",theme,start_server:true})
      .then(info=>{localPreviewCache.set(cacheKey,info);mountVideo(info);})
      .catch(()=>mountVideo(null));
  }
  return wrap;
}

function videoEditor(body){
  const s=current();
  if(!["accepted","awaiting_review"].includes(s.state)||!s.revision){
    body.append(
      s.state==="running"
        ?waiting("视频制作中，完成后自动展示…",true)
        :s.state==="ready"
          ?waiting("等待 Agent 开始合成视频（如未自动推进，请在对话中回复“继续”）",false)
          :waiting("等待前置阶段完成…",false)
    );
  }else{
    body.append(videoPlayer());
  }
  if(["awaiting_review","accepted"].includes(s.state)){
    const panel=block("修改意见"),scope=node("select"),feedback=node("textarea");
    scope.id="change-scope";scope.setAttribute("aria-label","修改范围");
    scope.append(
      new Option("仅调整视频剪辑 / 音画 / 字幕","video"),
      new Option("调整全部分镜","shots"),
      new Option("调整故事大纲","story")
    );
    for(const [i,scene]of (stage("shot_script").content?.scenes||[]).entries()){
      scope.append(new Option("片段 "+String(i+1).padStart(2,"0")+" · "+scene.title,"scene:"+scene.id));
    }
    feedback.id="change-feedback";feedback.rows=3;
    feedback.placeholder="选择修改范围，在这里填写修改内容";
    feedback.setAttribute("aria-label","修改意见");
    feedback.oninput=()=>{feedbackDirty=!!feedback.value;updateActions();};
    const submit=button("提交修改并继续",()=>submitChange(scope.value,feedback.value),"primary");
    submit.id="request-change";submit.disabled=busy||project.control!=="running";
    const scopeRow=node("div","inline-field"),scopeLabel=node("label","field-label","修改范围");
    scopeLabel.htmlFor="change-scope";
    scopeRow.append(scopeLabel,scope);
    panel.append(scopeRow,feedback,submit);
    body.append(panel);
  }
}

// --- Rendering & Actions ---
function renderEditor(){
  const body=$("#editor");if(!body)return;
  body.replaceChildren();
  body.classList.toggle("video-layout",selected==="video_production");
  const s=current();if(!s)return;
  if(s.stale)body.append(node("p","warning","上游已变化，正在等待更新。旧成果仅供参考。"));
  if(!s.revision&&selected!=="video_production"){
    body.append(
      s.state==="running"
        ?waiting("Agent 制作中，成果将自动载入…",true)
        :s.state==="ready"
          ?waiting("等待 Agent 开始制作（如未自动推进，请在对话中回复“继续”）",false)
          :waiting("等待前置阶段完成…",false)
    );
    updateActions();scheduleSizeReport();return;
  }
  if(selected==="product_analysis")analysisEditor(body);
  else if(selected==="story_design")storyEditor(body);
  else if(selected==="shot_script")shotEditor(body);
  else videoEditor(body);

  const feedback=$("#change-feedback"),scope=$("#change-scope");
  if(feedback){
    feedback.oninput=()=>{feedbackDirty=!!feedback.value;updateActions();};
    scope.value=feedbackScope;if(!scope.value)scope.value="video";
    scope.onchange=()=>feedbackScope=scope.value;
  }
  $(".actionbar").hidden=selected==="video_production";
  if(selected==="video_production"){
    $(".workspace-head>.muted").textContent=s.state==="accepted"?"已交付 · 可按范围提交修改":s.state==="awaiting_review"?"等待审阅":s.state==="running"?"制作中":s.state==="ready"?"等待 Agent 开始":"未开始";
  }
  updateActions();
  scheduleSizeReport();
}

function actionTarget(){
  if(selected==="shot_script"&&!dirty&&current().state==="accepted"&&stage("material_preparation").state==="awaiting_review"){
    return stage("material_preparation");
  }
  return current();
}

function updateActions(){
  const save=$("#save"),approve=$("#confirm");
  if(!save)return;
  const target=actionTarget();
  save.hidden=selected==="video_production";
  save.disabled=busy||!canEdit()||!dirty;
  approve.disabled=busy||feedbackDirty||project.control==="cancelled"||!(target?.state==="awaiting_review"||(dirty&&canEdit()));
  approve.textContent=selected==="shot_script"&&target?.id==="shot_script"?"确认分镜并制作素材":dirty?"保存、确认并继续":"确认并继续";
  $("#save-state").textContent=busy?"正在提交…":dirty?"有未保存修改":feedbackDirty?"有未提交修改意见":"修改会保存在本机";
  const redo=$("#remake-scene");
  if(redo)redo.disabled=!dirty||busy;
}

async function perform(fn,message,{autoCollapseOnSend=false,collapsedLabel="已确认"}={}){
  if(busy)return;
  busy=true;updateActions();
  try{
    const result=await fn();
    dirty=false;feedbackDirty=false;
    let sentContinuation=false;
    if(result?.continuation_message){
      sentContinuation=await sendHostMessage(result.continuation_message);
      if(!sentContinuation&&autoCollapseOnSend&&displayMode==="inline")collapseUserOverridden=true;
    }
    const resolved=typeof message==="function"?message(result,{sentContinuation}):message;
    let msgText=typeof resolved==="string"?resolved:(resolved?.text||"");
    let msgLevel=typeof resolved==="object"&&resolved!==null?(resolved.level||false):false;
    if(result?.continuation_message&&!sentContinuation){
      if(typeof message!=="function")msgText+="（未自动通知 Agent，请在对话中回复“继续”）";
      if(!msgLevel)msgLevel="warn";
    }
    if(displayMode==="fullscreen"){
      following=!result?.continuation_message||sentContinuation;
      await refresh(true);
    }else{
      if(result?.revision!==undefined&&result?.revision!==null)editorRevision=result.revision;
      if(autoCollapseOnSend&&sentContinuation){
        inlineConfirmed=true;
        inlineConfirmLabel=collapsedLabel;
        collapsed=true;
        applyCollapsed();
      }
    }
    notify(msgText,msgLevel);
  }catch(e){
    notify(e.message,true);
  }finally{
    busy=false;updateActions();
  }
}

function confirmationBody(){
  const target=actionTarget(),content=target.id===current().id?draft:target.content;
  const rev=target.id===current().id?(editorRevision??target.revision):target.revision;
  const signature=JSON.stringify([target.id,rev,content]);
  if(!confirmRequest||confirmRequest.signature!==signature)confirmRequest={signature,id:makeId()};
  const args={project_id:project.id,stage:target.id,revision:rev,content,request_id:confirmRequest.id};
  if(displayMode==="inline"||displayMode==="fullscreen")args.display_mode=displayMode;
  return {stage:target.id,args};
}

function confirmCurrent(sceneOnly=false){
  if(sceneOnly){
    const original=current().content?.scenes||[];
    const otherChanged=(draft.scenes||[]).some((s,i)=>i!==sceneIndex&&JSON.stringify(s)!==JSON.stringify(original.find(v=>v.id===s.id)));
    if(otherChanged||draft.scenes.length!==original.length)return notify("还有其他镜头修改，请使用底部确认按钮一并提交。",true);
  }
  return perform(()=>{
    const req=confirmationBody();
    return callTool("dvm_confirm_stage",req.args);
  },(result,{sentContinuation})=>{
    if(result?.next?.next_action==="completed")return "内容已保存并确认，视频交付已完成。";
    if(result?.next?.next_action==="paused"||project.control==="paused")return "内容已保存并确认；项目已暂停，不发送继续请求。";
    if(result?.continuation_message){
      return sentContinuation
        ?"内容已保存并确认，已通知 Agent 继续。"
        :{text:"内容已保存并确认，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复“继续”推进下一步。",level:"warn"};
    }
    return "内容已保存并确认。";
  },{autoCollapseOnSend:true,collapsedLabel:"已确认"});
}

function submitChange(value,feedback){
  if(!feedback.trim())return notify("请填写修改意见",true);
  const [scope,scene_id]=value.split(":");
  const payload={project_id:project.id,revision:editorRevision??current().revision,feedback,scope,scene_id:scene_id||null};
  const signature=JSON.stringify(payload);
  if(!changeRequest||changeRequest.signature!==signature)changeRequest={signature,id:makeId()};
  const args={...payload,request_id:changeRequest.id};
  if(displayMode==="inline"||displayMode==="fullscreen")args.display_mode=displayMode;
  return perform(
    ()=>callTool("dvm_request_change",args),
    (_result,{sentContinuation})=>sentContinuation
      ?"修改意见已保存，已通知 Agent 按范围修改。"
      :{text:"修改意见已保存，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复“继续”按反馈修改。",level:"warn"},
    {autoCollapseOnSend:true,collapsedLabel:"已提交修改"}
  );
}

function activeGroup(p){return groupOf(p.stages.find(s=>s.state!=="accepted")?.id||"video_production");}
function progressState(g){
  const states=g.stages.map(id=>stage(id)).filter(Boolean);
  if(states.every(s=>s.state==="accepted"))return "done";
  if(g.id==="video_production"&&stage("video_production")?.revision)return "current";
  if(g.id===activeGroup(project)&&states.some(s=>s.state!=="locked"))return "current";
  return "future";
}
function isGroupInProgress(g){
  if(!project||project.control==="paused"||project.control==="cancelled")return false;
  const states=g.stages.map(id=>stage(id)).filter(Boolean);
  return states.some(s=>s.state==="running");
}

function buildProjectList(){
  const app=$("#app");app.replaceChildren();
  app.append(node("h1","","制作项目"));
  if(!projectsList.length){
    app.append(node("p","empty","当前数据目录暂无项目，请先由 Agent 创建项目。"));
    return;
  }
  for(const p of projectsList){
    const card=button(p.name+" ("+p.id+")",()=>{projectId=p.id;selected=null;following=true;refresh(true);},"list-card");
    app.append(card);
  }
}

function buildProject(){
  const app=$("#app");app.replaceChildren();
  const head=node("div","project-head");
  head.append(node("h1","",project.name),node("span","muted host-status","MCP Apps 模式 · 确认后自动通知 Agent 继续"));
  app.append(head);
  const nav=node("nav","stages");nav.setAttribute("aria-label","制作阶段");
  groups.forEach((g,i)=>{
    const switchStage=()=>{dirty=false;feedbackDirty=false;following=false;selected=g.id;sceneIndex=0;setDraft();buildProject();};
    const b=button("",()=>{
      if(dirty||feedbackDirty)return requestInlineConfirm("放弃未保存修改并切换阶段？",switchStage);
      switchStage();
    },"stage-button "+progressState(g)+(isGroupInProgress(g)?" loading":"")+(selected===g.id?" active":""));
    b.append(node("span","stage-number",String(i+1)),node("span","",g.title));
    nav.append(b);
  });
  app.append(nav);
  const work=node("section","workspace"),header=node("div","workspace-head");
  header.append(node("h2","",groups.find(g=>g.id===selected)?.title||"制作"));
  const material=stage("material_preparation");
  const stageStatusLabel=s=>s?.state==="awaiting_review"?"等待审阅":s?.state==="accepted"?"已确认":s?.state==="running"?"制作中":s?.state==="ready"?"等待 Agent 开始":"未开始";
  if(selected==="shot_script"){
    const cur=current();
    const shotStatus=cur?.state==="awaiting_review"?"先确认分镜，再制作素材"
      :cur?.state==="accepted"&&material?.state==="ready"?"分镜已确认，等待 Agent 开始制作素材"
      :cur?.state==="accepted"&&material?.state==="running"?"素材制作中"
      :material?.state==="awaiting_review"?"素材已就绪，可确认进入视频制作"
      :cur?.state==="accepted"?"逐镜查看与修改"
      :stageStatusLabel(cur);
    header.append(node("span","muted",shotStatus));
  }else{
    header.append(node("span","muted",stageStatusLabel(current())));
  }
  work.append(header);
  const editor=node("div","editor-body");editor.id="editor";work.append(editor);
  const actions=node("div","actionbar"),status=node("span","muted");status.id="save-state";
  const save=button("保存草稿",()=>perform(()=>callTool("dvm_save_stage",{project_id:project.id,stage:current().id,base_revision:editorRevision,content:draft}),"草稿已保存，尚未确认。"));
  save.id="save";
  const approve=button("确认并继续",()=>confirmCurrent(),"primary");
  approve.id="confirm";
  actions.append(status,save,approve);
  work.append(actions);
  app.append(work);
  renderEditor();
  renderConfirmBanner();
  applyCollapsed();
  scheduleSizeReport();
}

async function selectReviewMode(mode){
  if(busy)return;
  busy=true;
  buildChooseModeCard();
  try{
    const res=await callTool("dvm_set_preferences",{default_mode:mode});
    chooseModeData={
      ...(chooseModeData||{}),
      preferences:res?.preferences||{default_mode:mode},
      chosenMode:mode,
    };
    const msg=res?.continuation_message||(mode==="interactive"?"已选择「逐步骤审阅」作为默认制作方式，请继续。":"已选择「一键成片」作为默认制作方式，请继续。");
    const sent=await sendHostMessage(msg);
    busy=false;
    buildChooseModeCard();
    if(sent&&displayMode==="inline"){
      collapsed=true;
      applyCollapsed();
      notify("已保存默认制作方式，正在继续…");
    }else if(!sent){
      collapseUserOverridden=true;
      notify("已保存默认制作方式，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复继续。","warn");
    }
  }catch(e){
    busy=false;
    buildChooseModeCard();
    notify(e.message,true);
  }
}

async function confirmProjectModeSwitch(){
  const data=chooseModeData;
  if(busy||!data||data.scope!=="project"||data.decision||data.stale)return;
  busy=true;
  buildChooseModeCard();
  try{
    const res=await callTool("dvm_confirm_project_mode_change",{
      project_id:data.project_id,
      request_id:data.request_id,
      target_mode:data.target_mode,
      base_version:data.base_version,
    });
    chooseModeData={
      ...data,
      decision:"switched",
      liveMode:res?.mode||data.target_mode,
      liveVersion:res?.version,
    };
    const msg=res?.continuation_message||`已确认将当前项目（${data.project_id}）切换为「${modeDisplayLabel(data.target_mode)}」模式（仅影响本项目，全局偏好不变），请继续。`;
    const sent=await sendHostMessage(msg);
    busy=false;
    buildChooseModeCard();
    if(sent&&displayMode==="inline"){
      collapsed=true;
      applyCollapsed();
      notify("已切换当前项目模式（全局偏好不变），正在继续…");
    }else if(!sent){
      collapseUserOverridden=true;
      notify("已切换当前项目模式（全局偏好不变），但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复继续。","warn");
    }
  }catch(e){
    busy=false;
    if(/already been used|expired|changed|version mismatch/i.test(e.message||"")){
      chooseModeData={...(chooseModeData||{}),stale:true};
    }
    buildChooseModeCard();
    notify(e.message,true);
  }
}

async function keepProjectMode(){
  const data=chooseModeData;
  if(busy||!data||data.scope!=="project"||data.decision||data.stale)return;
  busy=true;
  buildChooseModeCard();
  try{
    const res=await callTool("dvm_confirm_project_mode_change",{
      project_id:data.project_id,
      request_id:data.request_id,
      target_mode:data.target_mode,
      base_version:data.base_version,
      decision:"keep",
    });
    chooseModeData={
      ...data,
      decision:"kept",
      liveMode:res?.mode||data.current_mode,
      liveVersion:res?.version,
    };
    const msg=res?.continuation_message||`已确认保持当前项目（${data.project_id}）的「${modeDisplayLabel(data.current_mode)}」模式（全局偏好不变），请继续。`;
    const sent=await sendHostMessage(msg);
    busy=false;
    buildChooseModeCard();
    if(sent&&displayMode==="inline"){
      collapsed=true;
      applyCollapsed();
      notify("已保持当前项目模式，正在继续…");
    }else if(!sent){
      collapseUserOverridden=true;
      notify("已保持当前项目模式，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复继续。","warn");
    }
  }catch(e){
    busy=false;
    if(/already been used|expired|changed|version mismatch/i.test(e.message||"")){
      chooseModeData={...(chooseModeData||{}),stale:true};
    }
    buildChooseModeCard();
    notify(e.message,true);
  }
}

function buildChooseModeCard(){
  const app=$("#app");app.replaceChildren();
  const data=chooseModeData||{};
  if(data.scope==="project"){
    const card=node("section","inline-card choose-mode-card project-mode-card");
    const head=node("div","inline-card-head");
    head.append(node("h2","","确认切换当前项目制作方式"));
    const projLabel=data.project_name||data.project_id||"当前项目";
    const reasonSuffix=data.reason?` · ${data.reason}`:"";
    head.append(node("p","inline-card-sub",`项目：${projLabel}（当前：${modeDisplayLabel(data.current_mode)}）· 仅修改当前项目模式，不更改全局默认偏好${reasonSuffix}`));
    card.append(head);

    const locked=busy||Boolean(data.decision)||Boolean(data.stale);
    const grid=node("div","choice-grid");
    const targetDesc=data.target_mode==="automatic"
      ?"仅对当前项目生效：后续阶段自动完成分析、大纲、录屏配音与合成（已有待审阶段仍需你确认）"
      :"仅对当前项目生效：产品分析、故事大纲、分镜与素材每一步先由你把关再继续";
    const switchBtn=button("",()=>confirmProjectModeSwitch(),"choice-card"+(data.decision==="switched"?" chosen":""));
    switchBtn.id="confirm-project-mode-switch";
    switchBtn.disabled=locked;
    switchBtn.setAttribute("aria-pressed",data.decision==="switched"?"true":"false");
    switchBtn.append(
      node("span","choice-title",`切换到「${modeDisplayLabel(data.target_mode)}」`),
      node("span","choice-desc",targetDesc)
    );
    const keepBtn=button("",()=>keepProjectMode(),"choice-card"+(data.decision==="kept"?" chosen":""));
    keepBtn.id="keep-project-mode";
    keepBtn.disabled=locked;
    keepBtn.setAttribute("aria-pressed",data.decision==="kept"?"true":"false");
    keepBtn.append(
      node("span","choice-title",`保持「${modeDisplayLabel(data.current_mode)}」`),
      node("span","choice-desc","不修改当前项目模式，继续按当前方式执行")
    );
    grid.append(switchBtn,keepBtn);
    card.append(grid);
    if(data.stale){
      card.append(node("p","muted","项目设置已变化或此确认卡已过期，如需切换请重新发起。"));
    }
    app.append(card);
    applyCollapsed();
    scheduleSizeReport();
    return;
  }
  const ctx=data.context||{};
  const activeMode=data.chosenMode||data.preferences?.default_mode||null;
  const card=node("section","inline-card choose-mode-card");
  const head=node("div","inline-card-head");
  head.append(node("h2","","选择默认制作方式"));
  const ctxLabel=ctx.project_name||ctx.source||"";
  const subText=ctxLabel
    ?`当前对象：${ctxLabel} · 后续任务将默认沿用此习惯，也可随时在对话中修改。`
    :"后续任务将默认沿用此习惯，也可随时在对话中修改。";
  head.append(node("p","inline-card-sub",subText));
  card.append(head);

  const grid=node("div","choice-grid");
  const options=[
    {
      mode:"interactive",
      title:"逐步骤审阅（推荐）",
      desc:"产品分析、故事大纲、分镜与素材每一步先由你把关，再继续下一步",
    },
    {
      mode:"automatic",
      title:"一键成片",
      desc:"自动完成分析、大纲、录屏配音与合成，直接交付最终演示视频",
    },
  ];
  for(const opt of options){
    const chosen=activeMode===opt.mode;
    const btn=button("",()=>selectReviewMode(opt.mode),"choice-card"+(chosen?" chosen":""));
    btn.disabled=busy;
    btn.setAttribute("aria-pressed",chosen?"true":"false");
    btn.append(node("span","choice-title",opt.title),node("span","choice-desc",opt.desc));
    grid.append(btn);
  }
  card.append(grid);
  app.append(card);
  applyCollapsed();
  scheduleSizeReport();
}

function browserDisplayName(name){
  if(name==="msedge")return "Microsoft Edge (msedge)";
  if(name==="chrome")return "Google Chrome (chrome)";
  if(name==="chromium")return "Chromium (chromium)";
  return name||"chromium";
}

async function submitLoginGate(action){
  if(busy||!projectId)return;
  busy=true;
  buildLoginGateCard();
  try{
    const text=action==="logged_in"
      ?`已在独立窗口完成登录，请检查页面并继续（项目 ${projectId}）`
      :`当前产品无需登录，请直接按未登录页面继续分析制作（项目 ${projectId}）`;
    const sent=await sendHostMessage(text);
    busy=false;
    if(sent){
      loginGateData={...(loginGateData||{}),actionTaken:action};
      buildLoginGateCard();
      if(displayMode==="inline"){
        collapsed=true;
        applyCollapsed();
      }
      notify(action==="logged_in"?"已通知 Agent 检查登录状态并继续。":"已通知 Agent 无需登录直接继续。");
    }else{
      collapseUserOverridden=true;
      buildLoginGateCard();
      notify("当前宿主不支持自动发送继续消息，请在对话中回复 Agent 继续。",true);
    }
  }catch(e){
    busy=false;
    buildLoginGateCard();
    notify(e.message,true);
  }
}

function buildLoginGateCard(){
  const app=$("#app");app.replaceChildren();
  const data=loginGateData||{};
  const card=node("section","inline-card login-gate-card");
  const head=node("div","inline-card-head");
  head.append(node("h2","","请在独立浏览器窗口中完成登录"));
  head.append(node("p","inline-card-sub","登录态会自动保存在本机，后续同产品无需重复登录。"));
  card.append(head);

  const meta=node("div","login-meta");
  if(data.url){
    const urlRow=node("div","login-meta-row");
    urlRow.append(node("span","login-meta-label","目标地址"),node("span","login-url",data.url));
    meta.append(urlRow);
  }
  const browserRow=node("div","login-meta-row");
  browserRow.append(node("span","login-meta-label","浏览器窗口"),node("span","login-browser-badge",browserDisplayName(data.browser)));
  meta.append(browserRow);
  if(data.reason){
    const reasonRow=node("div","login-meta-row");
    reasonRow.append(node("span","login-meta-label","说明"),node("span","",data.reason));
    meta.append(reasonRow);
  }
  card.append(meta);

  const actions=node("div","login-actions");
  const ready=project?.source_access?.state==="ready";
  const doneBtn=button("已完成登录，继续",()=>submitLoginGate("logged_in"),"primary");
  doneBtn.id="login-done";
  doneBtn.disabled=busy||ready;
  const skipBtn=button("不需要登录，直接继续",()=>submitLoginGate("no_login"));
  skipBtn.id="login-skip";
  skipBtn.disabled=busy||ready;
  actions.append(doneBtn,skipBtn);
  if(ready)actions.append(node("span","muted","页面访问已就绪"));
  card.append(actions);

  app.append(card);
  applyCollapsed();
  scheduleSizeReport();
}

async function refreshChooseModePreferences(){
  if(!initialized||viewKind!=="choose_mode")return;
  if(chooseModeData?.scope==="project"){
    if(!chooseModeData.project_id)return;
    try{
      const res=await callTool("dvm_get_project",{project_id:chooseModeData.project_id});
      const live=res?.project;
      if(!live||viewKind!=="choose_mode"||chooseModeData?.scope!=="project")return;
      const pending=live.pending_mode_change;
      const stillPending=Boolean(pending&&pending.request_id===chooseModeData.request_id);
      const versionMoved=typeof live.version==="number"&&live.version!==chooseModeData.base_version;
      const modeMoved=live.mode&&live.mode!==chooseModeData.current_mode;
      chooseModeData={
        ...chooseModeData,
        liveMode:live.mode,
        liveVersion:live.version,
        stale:Boolean(!stillPending||versionMoved||modeMoved),
      };
      if(!collapseUserOverridden&&displayMode==="inline"){
        collapsed=shouldAutoCollapseInline();
      }
      buildChooseModeCard();
    }catch{}
    return;
  }
  try{
    const res=await callTool("dvm_set_preferences",{});
    const prefs=res?.preferences;
    if(!prefs||viewKind!=="choose_mode")return;
    chooseModeData={
      ...(chooseModeData||{}),
      preferences:prefs,
      chosenMode:prefs.default_mode||null,
    };
    if(!collapseUserOverridden&&displayMode==="inline"){
      collapsed=shouldAutoCollapseInline();
    }
    buildChooseModeCard();
  }catch{}
}

function applyInitialPayload(payload){
  if(!payload)return;
  if(Array.isArray(payload.projects))projectsList=payload.projects;
  if(payload.theme&&["auto","light","dark"].includes(payload.theme)){
    theme=payload.theme;themeSelect.value=theme;applyTheme();
  }
  if(payload.view_kind==="choose_mode"){
    viewKind="choose_mode";
    applyViewKind();
    project=null;
    if(payload.scope==="project"){
      projectId=payload.project_id||null;
      if(!initialSnapshot){
        initialSnapshot={
          kind:"choose_mode",
          scope:"project",
          current_mode:payload.current_mode||null,
          base_version:payload.base_version??null,
        };
      }
      chooseModeData={
        scope:"project",
        project_id:payload.project_id||null,
        project_name:payload.project_name||"",
        current_mode:payload.current_mode||"interactive",
        target_mode:payload.target_mode||"automatic",
        base_version:payload.base_version,
        request_id:payload.request_id||"",
        reason:payload.reason||"",
        decision:null,
        stale:false,
      };
    }else{
      projectId=null;
      if(!initialSnapshot){
        initialSnapshot={kind:"choose_mode",default_mode:payload.preferences?.default_mode||null};
      }
      chooseModeData={
        scope:"global",
        preferences:payload.preferences||{},
        context:payload.context||{},
        chosenMode:payload.preferences?.default_mode||null,
      };
    }
    buildChooseModeCard();
    if(!collapseUserOverridden&&displayMode==="inline"){
      collapsed=shouldAutoCollapseInline();
      applyCollapsed();
    }
    $("#connection").textContent="● MCP 已连接";
    if(initialized)refreshChooseModePreferences();
    return;
  }
  if(payload.view_kind==="login_gate"){
    viewKind="login_gate";
    applyViewKind();
    project=payload.project||null;
    projectId=project?.id||payload.project_id||null;
    if(!initialSnapshot){
      initialSnapshot={kind:"login_gate",access_state:project?.source_access?.state||null};
    }
    loginGateData={
      url:payload.url||project?.source||"",
      browser:payload.browser||"chromium",
      reason:payload.reason||"",
      actionTaken:null,
    };
    buildLoginGateCard();
    if(!collapseUserOverridden&&displayMode==="inline"){
      collapsed=shouldAutoCollapseInline();
      applyCollapsed();
    }
    $("#connection").textContent="● MCP 已连接";
    if(initialized&&projectId)refresh().catch(()=>{});
    return;
  }
  viewKind="workbench";
  applyViewKind();
  if(typeof payload.focus_seq==="number"&&payload.focus_seq>lastFocusSeq){
    lastFocusSeq=payload.focus_seq;
  }
  if(payload.project){
    project=payload.project;
    liveProject=payload.project;
    projectId=project.id;
    if(payload.stage&&!initialRequestedStage)initialRequestedStage=payload.stage;
    const activeStageId=project.stages?.find(s=>s.state!=="accepted")?.id||"video_production";
    const snapStageId=initialRequestedStage||payload.stage||activeStageId;
    if(!initialSnapshot){
      const snapStage=project.stages?.find(s=>s.id===snapStageId);
      initialSnapshot={
        kind:"workbench",
        stageId:snapStageId,
        state:snapStage?.state||null,
        revision:snapStage?.revision||null,
      };
    }
    const effectiveStage=initialRequestedStage||payload.stage;
    if(effectiveStage){selected=groupOf(effectiveStage);following=false;}
    else{selected=activeGroup(project);following=displayMode==="fullscreen";}
    dirty=false;feedbackDirty=false;
    setDraft();
    buildProject();
    if(!collapseUserOverridden&&displayMode==="inline"){
      collapsed=shouldAutoCollapseInline();
      applyCollapsed();
    }
    $("#connection").textContent="● MCP 已连接";
    if(displayMode==="fullscreen")reportViewState();
    else if(initialized)refresh().catch(()=>{});
    if(payload.auto_fullscreen===true)maybeAutoOpenFullscreen(true);
  }else{
    if(!projectId&&typeof payload.text==="string"){
      const m=payload.text.match(/\b(p_[a-f0-9]{8,})\b/);
      if(m)projectId=m[1];
    }
    $("#connection").textContent="● MCP 已连接";
    if(projectId){
      if(!project&&initialized)refresh(true).catch(()=>{});
    }else{
      buildProjectList();
    }
  }
}

async function refresh(force=false,{forceReportView=false}={}){
  if(viewKind==="choose_mode")return;
  if(!projectId)return;
  if(viewKind==="login_gate"){
    const res=await callTool("dvm_get_project",{project_id:projectId});
    const next=res?.project;
    if(!next)return;
    $("#connection").textContent="● MCP 已连接";
    const prevState=project?.source_access?.state;
    const nextState=next?.source_access?.state;
    if(!force&&prevState===nextState)return;
    project=next;
    if(!collapseUserOverridden&&displayMode==="inline"){
      collapsed=shouldAutoCollapseInline();
    }
    buildLoginGateCard();
    return;
  }
  const reqArgs={project_id:projectId};
  if(displayMode==="fullscreen"||forceReportView){
    reqArgs.view_id=viewId;
    reqArgs.display_mode=displayMode;
  }
  const res=await callTool("dvm_get_project",reqArgs);
  const next=res?.project;
  if(!next)return;
  $("#connection").textContent="● MCP 已连接";
  liveProject=next;
  if(displayMode==="inline"&&project){
    if(!collapseUserOverridden){
      const nextCollapsed=shouldAutoCollapseInline();
      if(nextCollapsed!==collapsed||collapsed){
        collapsed=nextCollapsed;
        applyCollapsed();
      }
    }else if(collapsed){
      applyCollapsed();
    }
    return;
  }
  const hasFocusUpdate=typeof res.focus_seq==="number"&&res.focus_seq>lastFocusSeq;
  if(hasFocusUpdate)lastFocusSeq=res.focus_seq;
  if((dirty||feedbackDirty)&&!force){
    if(hasFocusUpdate&&res.focus_stage){
      notify("Agent 已更新至新阶段，当前有未保存修改，已保留草稿。",true);
      return;
    }
    const remote=next.stages.find(s=>s.id===current()?.id);
    if(remote?.revision!==editorRevision)notify("服务端成果已变化，当前修改已保留，请核对后保存。",true);
    return;
  }
  let focusChanged=false;
  if(displayMode==="inline"){
    if(initialRequestedStage)selected=groupOf(initialRequestedStage);
    else if(!selected)selected=activeGroup(next);
  }else if(hasFocusUpdate&&res.focus_stage){
    const targetGroup=groupOf(res.focus_stage);
    if(selected!==targetGroup){
      selected=targetGroup;
      sceneIndex=0;
      focusChanged=true;
    }
    following=false;
  }else if(!selected||following){
    selected=activeGroup(next);
  }
  if(!force&&!focusChanged&&JSON.stringify(project)===JSON.stringify(next))return;
  project=next;
  setDraft();
  if(!collapseUserOverridden&&displayMode==="inline"){
    collapsed=shouldAutoCollapseInline();
  }
  buildProject();
}

// --- Incoming MCP host messages ---
window.addEventListener("message",event=>{
  const msg=event.data;
  if(!msg||msg.jsonrpc!=="2.0")return;
  if(msg.id!==undefined&&pendingRpc.has(msg.id)){
    const entry=pendingRpc.get(msg.id);
    pendingRpc.delete(msg.id);
    if(msg.error)entry.reject(new Error(msg.error.message||"MCP RPC error"));
    else entry.resolve(msg.result);
    return;
  }
  if(msg.method==="ui/notifications/tool-result"){
    try{applyInitialPayload(parseToolResult(msg.params));}
    catch(e){notify(e.message,true);}
  }else if(msg.method==="ui/notifications/tool-input"){
    const args=msg.params?.arguments||{};
    if(args.stage&&!initialRequestedStage)initialRequestedStage=args.stage;
    if(args.project_id&&!projectId)projectId=args.project_id;
    if(args.stage&&(displayMode==="inline"||!selected)){selected=groupOf(args.stage);following=false;}
    if(args.project_id&&!args.target_mode&&!project&&initialized)refresh(true).catch(()=>{});
  }else if(msg.method==="ui/notifications/host-context-changed"){
    const ctx=msg.params||{};
    if(ctx.theme){hostTheme=ctx.theme;applyTheme();}
    if(Array.isArray(ctx.availableDisplayModes)){availableDisplayModes=ctx.availableDisplayModes;}
    updateHostMaxHeight(ctx);
    if(ctx.displayMode){
      const prev=displayMode;
      const changed=prev!==ctx.displayMode;
      displayMode=ctx.displayMode;
      applyDisplayMode();
      if(changed&&displayMode==="fullscreen")refresh(true,{forceReportView:true}).catch(()=>{});
      else if(changed&&prev==="fullscreen")reportViewState(true);
    }else if(displayMode==="inline"){
      scheduleSizeReport();
    }
  }
});

async function boot(){
  try{
    const init=await sendRequest("ui/initialize",{
      appInfo:{name:"demovideo-maker",version:"1.0.0"},
      appCapabilities:{},
      protocolVersion:"2025-11-21"
    });
    const ctx=init?.hostContext||{};
    if(ctx.theme){hostTheme=ctx.theme;applyTheme();}
    if(Array.isArray(ctx.availableDisplayModes)){availableDisplayModes=ctx.availableDisplayModes;}
    updateHostMaxHeight(ctx);
    if(ctx.displayMode){displayMode=ctx.displayMode;applyDisplayMode();}
    sendNotification("ui/notifications/initialized",{});
    initialized=true;
    scheduleSizeReport();
    $("#connection").textContent="● MCP 已连接";
    if(viewKind==="choose_mode")refreshChooseModePreferences();
    else if(projectId&&displayMode==="fullscreen")reportViewState();
    else if(projectId)refresh().catch(()=>{});
    if(pendingAutoFullscreen&&projectId)maybeAutoOpenFullscreen(true);
    // If no tool-result arrived yet after a short wait, fetch project list automatically.
    setTimeout(()=>{
      if(viewKind==="workbench"&&!project&&!projectId){
        callTool("dvm_list_projects",{}).then(res=>{
          if(viewKind==="workbench"&&!project){
            projectsList=res?.projects||[];
            if(projectsList.length){projectId=projectsList[0].id;refresh(true);}
            else buildProjectList();
          }
        }).catch(()=>{});
      }
    },400);
    setInterval(()=>{
      if(displayMode!=="fullscreen"||viewKind!=="workbench"||!projectId)return;
      refresh().catch(()=>$("#connection").textContent="MCP 连接中断");
    },2500);
  }catch(e){
    $("#connection").textContent="连接失败";
    notify("MCP Apps 初始化失败："+e.message,true);
  }
}

boot();
