import { ui, language } from "./locale.js";
import { $, el } from "./dom.js";

const PROVIDERS = {claude:"Claude",gemini:"Gemini",codex:"Codex",kimi:"Kimi",get file() { return ui("Files", "文件"); }};
const SOURCE = {get turn() { return ui("This turn", "本轮记录"); },get settings() { return ui("Thread settings", "线程设置"); },get response() { return ui("Reply history", "回复记录"); },get requested() { return ui("Launch setting", "启动指定"); },get session() { return ui("Session history", "会话记录"); }};

export function modelTag(row,compact=false) {
  if (!row?.model) return null;
  const source=SOURCE[row.model_source] || ui("Model", "模型");
  const prefix=row.model_source==="requested" ? ui("Requested ", "指定 ") : "";
  return el("span",{
    className:"pc-model"+(compact?" small":""),
    title:source+" · "+row.model,
    ariaLabel:source+" "+row.model,
    textContent:prefix+row.model,
  });
}

export function detailModel(row) {
  if(row.type==="archive") return null;
  const extra=Object.entries(row.review_peers||{}).map(([key,count])=>
    (PROVIDERS[key]||key)+" "+count).join(" · ");
  const tag=modelTag(row);
  const info=extra || (tag && row.model_source!=="requested" ? SOURCE[row.model_source] : "");
  const last=row.last_review;
  let link=null;
  if(last && !location.hash.endsWith("/review") && $("desk-mode").querySelector('[data-mode="all"]').getAttribute("aria-pressed")==="true") {
    const who=PROVIDERS[last.peer]||"AI";
    const at=last.time?new Date(last.time*1000):null;
    const today=at && at.toDateString()===new Date().toDateString();
    const clock=at?at.toLocaleString(language,{hour:"2-digit",minute:"2-digit",hour12:false,...(today?{}:{month:"numeric",day:"numeric"})}):"";
    link=el("button",{type:"button",id:"desk-latest-review",textContent:ui("Recent reviews · ", "最近互审 · ")+who+" "+clock+" ›",
       onclick:()=>$("desk-mode").querySelector('[data-mode="review"]').click()});
  }
  return el("div",{className:"pc-model-meta"},tag||el("span",{textContent:ui("Model not recorded", "模型未记录"),className:"pc-model-unknown"}),
    link || (info && el("span",{className:"pc-peer-total",textContent:info})));
}

export function reviewCount(row) {
  const count=Number(row.review_count)||0;
  const chip=$("desk-review-count");
  chip.hidden=!count;
  chip.textContent=count ? String(count) : "";
  chip.parentElement.setAttribute("aria-label",count ? ui("Reviews · ", "互审，共 ")+count+ui(count===1?" message":" messages", " 条消息") : ui("Reviews", "互审"));
}

export function reviewBody(node,body,item,expanded,render=text=>{body.textContent=text;}) {
  if(item.unavailable) node.classList.add("missing");
  if(item.source==="file"){
    node.insertBefore(el("small",{className:"review-source",textContent:ui("Review files · ", "互审文件 · ")+item.filename}),body);
  }
  const text=item.text;
  if(text.length<300 && text.split("\n").length<=7) return render(text);
  const more=el("button",{type:"button",className:"review-expand"});
  const lines=text.split("\n",7);
  const preview=Array.from(lines.join("\n")).slice(0,205).join("").trimEnd()+"…";
  function show(open) {
    node.toggleAttribute("data-expanded",open);
    render(open?text:preview);
    more.textContent=open?ui("Collapse", "收起全文"):ui("Show all · ", "展开全文 · ")+text.length.toLocaleString(language)+ui(" characters", " 字符");
    more.setAttribute("aria-expanded",String(open));
  }
  more.onclick=()=>{
    const wasOpen=node.hasAttribute("data-expanded");
    const y=node.getBoundingClientRect().top;
    show(!wasOpen);
    if (wasOpen || y<$("desk-scroll").getBoundingClientRect().top) {
      node.scrollIntoView({block:"start",behavior:"instant"});
    }
  };
  node.append(more);
  show(expanded);
}

export function terminalBatch(item,agent,opened,api,session,render) {
  const host=el("div",{className:"pc-batch-data"});
  const time=item.time?new Date(item.time*1000).toLocaleTimeString(language,{hour12:false,hour:"2-digit",minute:"2-digit"}):"";
  const summary=el("summary",{},el("strong",{textContent:ui("Terminal", "终端")}),
    el("span",{textContent:item.count+ui(" commands and outputs", " 条命令和输出")}),el("time",{textContent:time}));
  const box=el("details",{className:"desk-event terminal-batch"},summary,host);
  box.dataset.event=item.id;
  let pending=false,done=false;
  box.ontoggle=async()=>{
    if(!box.open || pending || done) return;
    pending=true;
    host.textContent=ui("Loading…", "读取中…");
    try {
      const url="pc/"+session.key+"?mode=terminal&before="+encodeURIComponent(item.until);
      const detail=await api(url);
      if(!box.isConnected)return;
      if(detail.key!==session.key || detail.version!==session.version) throw new Error();
      const expected=new Set(item.ids);
      const rows=detail.items.filter(e=>expected.has(e.id) && ["command","output"].includes(e.kind));
      if(!rows.length) throw new Error();
      host.replaceChildren(...rows.map(row=>render(row,agent,opened)));
      if(rows.length!==item.ids.length)host.append(el("small",{textContent:ui("Some output is unavailable. Check the terminal.", "部分输出暂时不可读，请查看终端。")}));
      done=true;
    }catch{host.textContent=ui("Couldn’t load this section. Collapse and reopen it to retry.", "未能读取这一段，收起后可重试。");}
    finally{pending=false;}
  };
  box.open=opened.has(item.id);
  return box;
}
