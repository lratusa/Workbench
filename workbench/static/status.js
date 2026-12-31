import { ui, language, onLanguageChange } from "./locale.js";
import { feedback } from "./feedback.js";
/* On-screen only. The tiny reachability probe is independent of CPU/GPU sampling
   and the conversation poll. Do not persist readings or send them to third parties. */
import { $, el } from "./dom.js";

const valid=v=>Number.isFinite(v)&&v>=0;
const text=(tag,label,cls="")=>el(tag,{className:cls,textContent:label});
let numbers=new Intl.NumberFormat(language,{maximumFractionDigits:1});
const fmt=v=>numbers.format(v);
const pct=v=>valid(v)?Math.round(v)+"%":"—";
const gb=v=>valid(v)?fmt(v/2**30):"—";
const speed=v=>!valid(v)?ui("Sampling", "采样中"):v>=2**30?fmt(v/2**30)+" GB/s":v>=2**20?fmt(v/2**20)+" MB/s":
  v>=1024?fmt(v/1024)+" KB/s":Math.round(v)+" B/s";
const latency=n=>valid(n)?Math.max(1,Math.round(n))+" ms":"—";
let clock=new Intl.DateTimeFormat(language,{hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"});
onLanguageChange(() => {
  numbers=new Intl.NumberFormat(language,{maximumFractionDigits:1});
  clock=new Intl.DateTimeFormat(language,{hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"});
});
const stamp=n=>clock.format(n);
function set(node,value){if(node.textContent!==value)node.textContent=value;}
function uptime(seconds){
  if(!valid(seconds))return "—";
  const d=Math.floor(seconds/86400),h=Math.floor(seconds/3600)%24,m=Math.floor(seconds/60)%60;
  return (d?d+ui(" d ", " 天 "):"")+(h||d?h+ui(" hr ", " 小时 "):"")+m+ui(" min", " 分钟");
}
function icon(tag,attrs){
  const node=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [name,value] of Object.entries(attrs))node.setAttribute(name,String(value));
  return node;
}
function trend(field,max){
  const svg=icon("svg",{viewBox:"0 0 160 34",preserveAspectRatio:"none","aria-hidden":"true",class:"machine-trend"});
  svg.dataset.field=field;
  const graphics=field==="gpu"||field==="vram";
  const line=icon("path",{class:"line"}),dot=icon("circle",{r:"2.5"});
  svg.append(icon("path",{d:"M0 32H160 M0 17H160",class:"grid"}),line,dot);
  return {svg,draw(points,now){
    const scale=Math.max(max,...points.map(p=>p[field]).filter(valid));
    const span=Math.min(60000,Math.max(5000,now-(points[0]?.at??now)));
    let path="",last,lastAt;
    for(const pt of points){
      const at=graphics&&valid(pt.gpuAt)?pt.gpuAt:pt.at;
      if(!valid(pt[field])||at<now-60000){lastAt=null;continue;}
      // The same GPU sample can be returned several times between hardware reads.
      // Ignore subsecond request jitter instead of drawing a false flat segment.
      if(graphics&&lastAt&&at-lastAt<3000)continue;
      const x=Math.min(157,Math.max(3,157-(now-at)*154/span));
      const y=31-28*pt[field]/scale;
      path+=(lastAt&&at-lastAt<(graphics?16000:12000)?" L":" M")+x.toFixed(2)+" "+y.toFixed(2);
      lastAt=at;last=[x,y];
    }
    line.setAttribute("d",path);
    dot.setAttribute("visibility",last?"visible":"hidden");
    if(last){
      dot.setAttribute("cx",last[0]);dot.setAttribute("cy",last[1]);
    }
  }};
}
function meter(name){
  const bar=el("progress",{value:0,max:100});
  bar.setAttribute("aria-label",name);
  return bar;
}
function cell(name,chart=null){
  const value=el("strong"),description=el("small"),bar=chart?null:meter(name);
  const node=el("section",{className:"machine-cell"},
    el("div",{},text("span",name),value),chart?.svg||bar,description);
  return {node,show(percent,detail,warn){
    set(value,pct(percent));set(description,detail);
    node.classList.toggle("warn",warn);
    if(bar){bar.hidden=!valid(percent);if(!bar.hidden)bar.value=Math.min(100,percent);}
  }};
}
const signal=()=>el("span",{className:"machine-dot",ariaHidden:"true"});
const memoryLoad=g=>g?.total>0&&valid(g.used)?100*g.used/g.total:null;
const rate=(n,starting)=>valid(n)||starting?speed(n):"—";
const loads=()=>[["cpu","CPU",85],["ram",ui("RAM", "内存"),85],["gpu","GPU",90],["vram",ui("VRAM", "显存"),90]];

// Use the same sample and units on the project list, task, and live terminal.
// These are buttons, never links that could navigate away from a pending answer.
function overview(id,compact){
  const button=el("button",{id,type:"button",className:"machine-overview"+(compact?" compact":"")});
  const label=text("span","","machine-condition");
  const top=el("span",{className:"machine-caption"},signal(),text("strong",ui("PC status", "电脑状态")),label,text("span",ui("Details ›", "详情 ›"),"machine-more"));
  const link=el("b"),down=el("b"),up=el("b"),message=text("span","","machine-message");
  const network=el("span",{className:"machine-transfer"},
    el("span",{},compact&&signal(),text("small",ui("RTT", "往返")),link),
    el("span",{},text("small",compact?"↓":ui("↓ In", "↓ 下载")),down),
    el("span",{},text("small",compact?"↑":ui("↑ Out", "↑ 上传")),up),message);
  const cells=loads().map(([key,title,limit])=>{
    const value=el("b"),bar=compact?null:meter(title);
    if(bar)bar.setAttribute("aria-hidden","true");
    const cell=el("span",{},text("small",title),value,bar);
    cell.dataset.metric=key;
    return {cell,update(n,waiting){
      const shown=valid(n)?pct(n):waiting?"…":"—";
      set(value,shown);cell.classList.toggle("busy",n>=limit);
      if(bar){
        bar.hidden=!valid(n);
        if(!bar.hidden)bar.value=Math.min(100,n);
      }
      return title+" "+shown;
    }};
  });
  const resources=el("span",{className:"machine-resources"},...cells.map(c=>c.cell));
  return {button,clear(){
    button.replaceChildren();button.removeAttribute("aria-label");delete button.dataset.tone;
  },draw(state,brief,tone,ping,live,starting,gpuStarting){
    if(!button.childNodes.length)button.append(...(compact?[network,resources]:[top,network,resources]));
    button.dataset.tone=tone;set(label,brief);
    const net=live?.network,g=live?.gpu;
    const rx=net?.kind?rate(net.down,starting):"—",tx=net?.kind?rate(net.up,starting):"—";
    set(link,latency(ping));set(down,rx);set(up,tx);
    // A busy CPU or GPU does not imply a slow response to the phone.
    network.dataset.link=!valid(ping)?"unknown":ping>=450?"slow":"ok";
    const values=[live?.cpu,live?.memory?.percent,g?.percent,memoryLoad(g)];
    const details=cells.map((cell,i)=>cell.update(values[i],!!live&&(i>=2?gpuStarting:starting)));
    button.classList.toggle("without-load",!live);
    const attention=compact&&live&&state.split(" · ").filter(t=>/刷新慢|刷新失败|状态读取慢|磁盘余量低|延迟未测得|秒前/.test(t)).join(" · ");
    resources.hidden=!live;message.hidden=!!live&&!attention;
    set(message,live?attention||"":compact?state+" ›":state===ui("Update needed", "服务待更新")?ui("Update the phone service on the PC", "请在电脑上更新手机工作台"):ui("Waiting for data", "等待读数"));
    button.setAttribute("aria-label",[ui("View PC status", "查看电脑状态"),state,ui("Round trip ", "连接往返 ")+latency(ping),
      ...(live?[ui("Download ", "下载 ")+rx,ui("Upload ", "上传 ")+tx,...details]:[])].join(ui(", ", "，")));
  }};
}

const slowRead=(ping,reading)=>valid(reading)&&reading>=900&&(!valid(ping)||reading-ping>=500);
function dashboardStatus(data,ping,reading){
  const issues=[];
  if(ping>=450)issues.push(ui("High latency", "往返偏慢"));
  if(slowRead(ping,reading))issues.push(ui("Slow status check", "状态读取慢"));
  if(data?.cpu>=85)issues.push(ui("CPU busy", "CPU 繁忙"));
  if(data?.memory?.percent>=85)issues.push(ui("Low RAM", "内存紧张"));
  if(data?.gpu?.percent>=90)issues.push(ui("GPU busy", "GPU 繁忙"));
  if(data?.gpu?.total>0&&data.gpu.used>=data.gpu.total*.9)issues.push(ui("Low VRAM", "显存紧张"));
  if(data?.volumes?.some(v=>v.percent>=95))issues.push(ui("Low disk space", "磁盘余量低"));
  return issues;
}

function guidance(live,ping,reading){
  if(!live||!valid(ping))return "";
  if(slowRead(ping,reading))return ui("Reading PC status took longer than the round trip. Sign-in checks and collecting the readings can add time.", "状态读取慢，明显超过连接往返时间。身份核验和电脑采样也会增加等待时间。");
  const cpu=live.cpu>=85,ram=live.memory?.percent>=85;
  const busy=[cpu&&"CPU",ram&&ui("RAM", "内存")].filter(Boolean).join(ui(", ", "、"));
  if(ping>=450){
    if(busy)return ui("Slow response and high ", "响应偏慢，")+busy+ui(" usage. Compare response time with PC load.", "占用也高。可对照响应时间和电脑负载的变化。");
    if(valid(live.cpu)&&valid(live.memory?.percent))
      return ui("High latency with normal CPU and memory usage. Check the connections on your phone and PC. A busy Workbench service can also add delay.", "往返偏慢，CPU 和内存占用不高。可先检查手机网络和电脑连接，手机服务繁忙也会增加延迟。");
  }else if(busy)return ui("Fast connection, but high ", "连接往返较快，")+busy+ui(" usage. Check which tasks are running on your PC.", "占用偏高。可先检查电脑上正在运行的任务。");
  else if(live.gpu?.percent>=90||memoryLoad(live.gpu)>=90)
    return ui("Fast connection, but the GPU is busy. Tasks that need the GPU may have to wait.", "连接往返较快，显卡负载偏高。使用显卡的任务可能需要等待。");
  return "";
}

// Construct once per opening. Subsequent samples change only values, chart paths and indicators.
function makePanel(body){
  const state=el("b"),when=el("time"),help=text("p","","machine-help");
  const status=el("div",{className:"machine-condition machine-state",role:"status"},signal(),state,when);
  const delay=el("strong"),history=text("p","","machine-history"),readingTime=el("small");
  const pageTime=text("small","","machine-page-time");
  const link=trend("ping",80),load=trend("cpu",100),ram=trend("memory",100);
  const download=trend("down",1),upload=trend("up",1),graphics=trend("gpu",100),video=trend("vram",100);
  const adapter=el("small"),rx=el("span"),tx=el("span");
  const rates=el("div",{className:"machine-rates"},adapter,rx,tx,download.svg,upload.svg);
  const network=el("section",{className:"machine-network"},
    el("div",{className:"machine-link"},el("div",{},text("small",ui("Phone ↔ Workbench", "手机 ↔ 工作台")),delay,readingTime,pageTime),link.svg),history,rates);
  const cpu=cell("CPU",load),memory=cell(ui("RAM", "内存"),ram),gpu=cell("GPU",graphics),vram=cell(ui("VRAM", "显存"),video);
  const grid=el("div",{className:"machine-grid"},cpu.node,memory.node,gpu.node,vram.node);
  const read=el("span"),write=el("span"),io=el("div",{className:"machine-io"},read,write);
  const disks=el("section",{className:"machine-volumes"},text("h3",ui("Disk", "磁盘")),io);
  const volumes=[];
  const boot=text("p","","machine-foot");
  body.replaceChildren(status,help,network,grid,disks,boot,
    text("p",ui("Charts cover the last minute. Round-trip time includes the connection and the Workbench response. Status checks also include sign-in and sampling. The arrows show current PC traffic, which can be near zero when idle.", "曲线显示近 1 分钟的变化。往返时间包含手机到工作台的连接和服务响应，状态接口还包含登录核验和电脑采样。↓ 和 ↑ 是电脑实时收发流量，空闲时可以接近零。"),"machine-foot"));
  return (label,message,points,ping,data,last,stale,now,measuringSince,gpuSince,reading,page)=>{
    set(state,label);set(when,last?(stale?ui("Last update ", "上次更新 "):ui("Updated ", "更新于 "))+stamp(last):"");
    set(help,message);help.hidden=!message;
    set(delay,latency(ping));
    set(readingTime,ui("Status request ", "状态接口 ")+latency(reading));
    readingTime.hidden=!valid(reading);
    readingTime.classList.toggle("slow",slowRead(ping,reading));
    set(pageTime,page.text);
    pageTime.hidden=!page.text;
    pageTime.classList.toggle("slow",!!page.warning);
    link.draw(points,now);
    const missed=points.filter(p=>!valid(p.ping)).length;
    set(history,points.length?ui("Checks in the last minute · ", "近 1 分钟测量 ")+points.length+ui(" · ", " 次 · ")+(missed?missed+ui(" unanswered", " 次未响应"):ui("All responded", "均有响应")):ui("Measuring response time…", "正在测量响应时间…"));
    for(const area of [rates,grid,disks,boot]){
      area.hidden=!data;
      area.classList.toggle("stale",stale);
    }
    if(!data)return;
    const net=data.network,g=data.gpu,m=data.memory;
    const starting=!valid(data.cpu)&&now-measuringSince<8000;
    set(adapter,ui("PC ", "电脑 ")+(feedback(net.kind)||ui("Network", "网络"))+(stale?ui(" · Last reading", " · 上次流量"):ui(" · Live", " · 实时流量")));
    set(rx,"↓ "+(net.kind?rate(net.down,starting):"—"));
    set(tx,"↑ "+(net.kind?rate(net.up,starting):"—"));
    for(const chart of [load,ram,graphics,video,download,upload])chart.draw(points,now);
    cpu.show(data.cpu,valid(data.cpu)?ui("Load in the last minute", "近 1 分钟负载"):now-measuringSince<8000?ui("Sampling", "采样中"):ui("Unavailable", "暂不可用"),data.cpu>=85);
    memory.show(m?.percent,m?ui("Free ", "可用 ")+gb(m.available)+" / "+gb(m.total)+" GB":ui("Unavailable", "暂不可用"),m?.percent>=85);
    gpu.show(g?.percent,valid(g?.temperature)?fmt(g.temperature)+" °C":g?ui("Compute load", "计算负载"):now-gpuSince<7000?ui("Waiting for data", "等待读数"):ui("Unavailable", "暂不可用"),g?.percent>=90);
    const used=memoryLoad(g);
    vram.show(used,valid(used)?fmt(g.used/1024)+" / "+fmt(g.total/1024)+" GB":ui("No reading yet", "暂未取得"),used>=90);
    while(volumes.length>data.volumes.length){
      const {row,bar}=volumes.pop();row.remove();bar.remove();
    }
    data.volumes.forEach((v,i)=>{
      if(!volumes[i]){
        const title=el("span"),free=el("strong"),row=el("div",{},title,free),bar=meter(ui("Space used", "已用空间"));
        io.before(row,bar);
        volumes.push({row,title,free,bar});
      }
      const {row,title,free,bar}=volumes[i];
      set(title,[feedback(v.label),v.drive].filter(Boolean).join(" "));
      set(free,ui("Free ", "剩余 ")+gb(v.free)+" / "+gb(v.total)+" GB");
      row.classList.toggle("warn",v.percent>=95);
      bar.setAttribute("aria-label",title.textContent+ui(" used", " 已用空间"));
      bar.value=v.percent;
    });
    set(read,ui("Read ", "读取 ")+rate(data.io?.read,starting));set(write,ui("Write ", "写入 ")+rate(data.io?.write,starting));
    set(boot,ui("Uptime ", "本次开机 ")+uptime(data.uptime)+(valid(data.gpuAt)?ui(" · GPU sampled at ", " · 显卡采样于 ")+stamp(data.gpuAt):""));
  };
}

export function machineStatus(onLock){
  let summary=overview("machine-summary",false),quick=overview("desk-status",true);
  let terminal=overview("terminal-status",true);
  let strips=[summary,quick,terminal];
  const watched=new Set(["pc","desk","jobs","job","session"]);
  const loading=el("section",{id:"machine-loading",className:"page workspace",hidden:true},
    text("p",ui("Loading tasks and sessions. You can still view PC status.", "正在读取任务和会话，仍可查看电脑状态。"),"meta"));
  $("home").before(loading);
  const pcTop=document.querySelector("#pc .pc-top"),deskTop=$("desk-back").parentElement;
  pcTop.after(summary.button);deskTop.after(quick.button);
  document.querySelector("#tool-sheet .tool-head")?.after(terminal.button);
  const close=el("button",{id:"machine-close",type:"button",textContent:ui("Close", "关闭")});
  const refresh=el("button",{id:"machine-refresh",type:"button",textContent:ui("Refresh", "刷新")});
  const heading=el("div",{className:"machine-head"},el("h2",{id:"machine-title",textContent:ui("PC status", "电脑状态")}),refresh,close);
  const body=el("div",{className:"machine-body"});
  const panel=el("dialog",{id:"machine-panel",className:"workspace"},heading,body);
  panel.setAttribute("aria-labelledby","machine-title");
  document.body.append(panel);
  let frame=null,currentView="",loadingTimer=0,reading=null;
  let page={text:"",warning:""},pendingPage=null;
  let active=false,timer=0,request=null,data=null,last=0,rtt=null,pingAt=0,issue="",failed=0,points=[];
  let disconnected=navigator.onLine===false,measuringSince=0,gpuSince=0;
  const visible=()=>active&&!document.hidden&&!disconnected;
  const clear=()=>{
    clearTimeout(timer);request?.abort();request=null;
    refresh.disabled=false;
  };
  function resetPage(){
    clearTimeout(pendingPage?.timer);
    pendingPage=null;page={text:"",warning:""};
  }
  // Measure the existing view request. Do not make another listing or fetch
  // messages for diagnostics. A response from a previous navigation is ignored.
  function measure(view){
    if(!active||!watched.has(view))return ()=>{};
    clearTimeout(pendingPage?.timer);
    const name=["pc","jobs"].includes(view)?ui("List", "列表"):ui("Session", "会话");
    const item={start:performance.now()};
    pendingPage=item;
    item.timer=setTimeout(()=>{
      if(item!==pendingPage||!visible())return;
      page={text:ui("Waiting for ", "等待读取")+name+"…",warning:name+ui(" refresh slow", "刷新慢")};
      paint();
    },2000);
    return ok=>{
      if(item!==pendingPage)return;
      clearTimeout(item.timer);pendingPage=null;
      const elapsed=performance.now()-item.start,wasSlow=page.warning;
      page={text:name+ui(" refresh", "刷新")+(ok?" "+latency(elapsed):ui(" failed", "失败")),
            warning:name+ui(" refresh", "刷新")+(ok?ui(" slow", "慢"):ui(" failed", "失败"))};
      if(ok&&elapsed<2000)page.warning="";
      if(visible()&&(panel.open||wasSlow||page.warning))paint();
    };
  }
  function paint(){
    const fault={primary:ui("Workbench unavailable", "工作台暂时不可用"),timeout:ui("Status check timed out", "状态读取超时"),error:ui("Update failed", "更新失败")}[issue];
    const now=Date.now(),stale=!!last&&(now-last>14000||!!fault||disconnected);
    const ping=pingAt&&now-pingAt<14000&&!disconnected?rtt:null;
    const missing=issue==="legacy";
    const live=stale||missing?null:data;
    const problems=dashboardStatus(live,ping,live?reading:null);
    if(live&&page.warning)problems.unshift(page.warning);
    const gpuWait=live?.gpu&&live.gpu_age>10?ui("GPU ", "显卡 ")+Math.round(live.gpu_age)+ui(" sec ago", " 秒前"):"";
    const state=(disconnected?ui("Phone offline", "手机离线"):missing?ui("Update needed", "服务待更新"):issue==="denied"?ui("No access", "无权查看"):fault?fault:
      stale?ui("Out of date", "数据已过期"):!live?ui("Connecting", "正在连接"):!valid(ping)?[ui("Latency unknown", "延迟未测得"),...problems].join(" · "):
      problems.length?problems.join(" · "):ui("Connected", "已连接"))+(gpuWait?" · "+gpuWait:"");
    const tone=disconnected||fault||issue==="denied"?"bad":missing||stale||problems.length||issue==="link"?"warn":"ok";
    panel.dataset.tone=tone;
    const brief=live&&page.warning?page.warning:live&&slowRead(ping,reading)?ui("Slow status check", "状态读取慢"):gpuWait?gpuWait:
      live&&valid(ping)&&problems.length>1?(ping>=450?ui("High latency & load", "往返慢 · 负载高"):ui("High load", "多项负载偏高")):state;
    for(const strip of strips)strip.draw(state,brief,tone,ping,live,!valid(live?.cpu)&&now-measuringSince<8000,!live?.gpu&&now-gpuSince<10000);
    if(!panel.open)return;
    points=points.filter(point=>now-point.at<60000);
    const help=disconnected?ui("Your phone is offline. Workbench will reconnect automatically.", "手机网络已断开。恢复后会自动重连。"):missing?
      (valid(ping)?ui("Measured the response time from your phone to Workbench.", "已测得手机到工作台的响应时间。"):"")+ui("Update and restart Workbench on the PC.", "请更新并重启电脑上的 Workbench 服务。"):
      issue==="denied"?ui("Can’t view PC status. Check your Workbench permissions.", "无权查看电脑状态，请检查工作台访问权限。"):
      issue==="primary"?ui("Workbench is unavailable. Retrying sign-in check.", "工作台暂时不可用，无法核验登录。正在重试。"):
      issue==="timeout"?(valid(ping)?ui("The connection works, but the status check timed out. The PC or Workbench may be busy.", "连接测试成功，状态读取超时。工作台或电脑可能繁忙。"):ui("Request timed out. Check your connection and make sure Workbench is online.", "本次请求超时。请检查网络和工作台是否在线。")):
      issue==="error"||stale?(valid(ping)?ui("The test file loaded, but PC readings haven’t updated.", "能读取测试文件，电脑读数暂时无法更新。"):ui("Can’t reach Workbench. Check your phone’s connection, Tailscale, and your PC.", "暂时连不上工作台。请检查手机网络、Tailscale 和电脑是否在线。")):
      issue==="link"?ui("PC readings are available. The separate latency test didn’t finish.", "电脑读数正常返回，单独的往返测试未完成。"):!data?ui("Getting PC readings…", "正在获取电脑读数…"):guidance(live,ping,reading);
    frame??=makePanel(body);
    frame(state,help,points,ping,data,last,stale,now,measuringSince,gpuSince,live?reading:null,page);
  }
  async function poll(){
    clearTimeout(timer);
    if(!visible()||request)return;
    const attempt=new AbortController();
    request=attempt;
    const opt={signal:attempt.signal,cache:"no-store",credentials:"same-origin"};
    const deadline=setTimeout(()=>attempt.abort(),4800);
    refresh.disabled=true;
    const begin=performance.now();
    let readAt=0;
    const measure=async()=>{
      const res=await fetch("heartbeat.txt",opt);
      if(!res.ok||(await res.text()).trim()!=="wb-phone-1")throw Error("unreachable");
      return Math.max(1,performance.now()-begin);
    };
    const stats=async()=>{
      const res=await fetch("api/pc-status?full=1",opt);
      if(res.status===401)return "locked";
      if(res.status===403)return "denied";
      if(res.status===404)return "legacy";
      if(res.status===503)return "primary";
      if(!res.ok)throw Error("unavailable");
      const next=await res.json();
      if(!next?.network||!Array.isArray(next.volumes))throw Error("invalid");
      readAt=performance.now();
      return next;
    };
    try{
      const [link,host]=await Promise.allSettled([measure(),stats()]);
      if(request!==attempt||!visible())return;
      if(host.value==="locked"){onLock();return;}
      rtt=link.value??null;
      pingAt=Date.now();
      reading=readAt?Math.max(1,readAt-begin):null;
      if(host.status==="rejected"||host.value==="primary"){
        failed++;issue=host.value==="primary"?"primary":attempt.signal.aborted?"timeout":"error";
      }else if(host.value==="legacy"||host.value==="denied"){
        // A running companion can be updated while this screen stays open.
        if(issue!==host.value&&data){
          frame=null;body.replaceChildren();
          points=points.map(({at,ping})=>({at,ping}));
        }
        failed=0;data=null;last=0;issue=host.value;
      }else{
        if(!data||pingAt-last>14000)gpuSince=pingAt;
        if(!data || pingAt-last>14000 || valid(data.cpu))measuringSince=pingAt;
        failed=0;data=host.value;
        const received=pingAt-Math.max(0,performance.now()-readAt);
        last=received-1000*(data.sample_age||0);
        data.gpuAt=data.gpu?received-1000*(data.gpu_age||0):null;
        issue=valid(rtt)?"":"link";
      }
      points=points.filter(pt=>pingAt-pt.at<60000).slice(-59);
      const sample=host.value;
      points.push({at:pingAt,ping:rtt,cpu:sample?.cpu,memory:sample?.memory?.percent,
        down:sample?.network?.down,up:sample?.network?.up,
        gpuAt:sample?.gpuAt,gpu:sample?.gpu?.percent,vram:memoryLoad(sample?.gpu)});
      paint();
    }finally{
      clearTimeout(deadline);
      if(attempt===request){
        request=null;refresh.disabled=false;
        const warming=data&&(data.cpu===null||!data.gpu)&&Date.now()-gpuSince<3500;
        let interval=panel.open?3000:4800;
        if(valid(data?.gpu_age)){
          // Catch the next hardware sample soon after it becomes available.
          const untilNext=8400-data.gpu_age*1000;
          interval=Math.min(interval,Math.max(1850,untilNext));
        }
        if(visible())timer=setTimeout(()=>poll(),failed>2?10000:warming?1850:interval);
      }
    }
  }
  function open(){
    if(!active)return;
    // Do not briefly redisplay an old snapshot as a fresh reading on re-entry.
    frame=null;body.replaceChildren(text("p",ui("Checking PC status…", "正在读取电脑状态…"),"machine-help"));
    if(!panel.open)panel.showModal();
    panel.scrollTop=0;
    clear();if(visible())poll();else paint();
  }
  function resume(){
    if(!active)return;
    clear();
    if(!visible()||!panel.open||!last||Date.now()-last>14000)paint();
    if(visible())poll();
  }
  function begin(view,hidePrevious){
    // A cold project index or a long transcript must not gate the health check.
    // No task data is rendered in the waiting view, even when switching accounts.
    clearTimeout(loadingTimer);
    resetPage();
    if(!watched.has(view)){show(view);return;}
    if(panel.open)panel.close();
    if(!active){active=true;resume();}else paint();
    loadingTimer=setTimeout(()=>{
      hidePrevious();
      if($("home").hidden)$("home").before(loading);
      else document.querySelector("#home .bar").after(loading);
      loading.append(summary.button);
      currentView="";loading.hidden=false;
    },650);
  }
  function show(view){
    clearTimeout(loadingTimer);loading.hidden=true;
    if(!watched.has(view)){
      currentView="";
      active=false;clear();resetPage();
      if(panel.open)panel.close();
      if(view==="login"){
        data=null;rtt=reading=null;last=pingAt=failed=0;points=[];issue="";
        frame=null;body.replaceChildren();strips.forEach(s=>s.clear());
      }
      return;
    }
    if(currentView!==view){
      if(currentView&&panel.open)panel.close();
      if(view==="pc")pcTop.after(summary.button);
      else if(view==="desk")deskTop.after(quick.button);
      else $(view).prepend(view==="jobs"?summary.button:quick.button);
      currentView=view;
      if(active&&!request&&(failed>0||issue==="link"||last&&Date.now()-last>14000))poll();
    }
    if(active)return;
    active=true;resume();
  }
  strips.forEach(s=>s.button.onclick=open);
  onLanguageChange(() => {
    const previous=strips;
    summary=overview("machine-summary",false);
    quick=overview("desk-status",true);
    terminal=overview("terminal-status",true);
    strips=[summary,quick,terminal];
    previous.forEach((old,i)=>{
      old.button.replaceWith(strips[i].button);
      strips[i].button.onclick=open;
    });
    frame=null;
    loading.querySelector("p").textContent=ui("Loading tasks and sessions. You can still view PC status.", "正在读取任务和会话，仍可查看电脑状态。");
    close.textContent=ui("Close", "关闭");
    refresh.textContent=ui("Refresh", "刷新");
    $("machine-title").textContent=ui("PC status", "电脑状态");
  });
  close.onclick=()=>panel.close();
  refresh.onclick=()=>{disconnected=navigator.onLine===false;resume();};
  document.addEventListener("visibilitychange",resume);
  window.addEventListener("offline",()=>{disconnected=true;resume();});
  window.addEventListener("online",()=>{disconnected=false;resume();});
  return {show,begin,measure,get showingLoader(){return !loading.hidden;}};
}
