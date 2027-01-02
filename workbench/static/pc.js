import { ui, language, onLanguageChange } from "./locale.js";
/* All routes are relative to Workbench. Never turn console text into HTML. */
import { $, el } from "./dom.js";
import { markdown } from "./markdown.js";
import { tools } from "./controls.js";
import { AGENTS } from "./pair.js";
import { showReadOnly, launchConflict } from "./access.js";
import { channel, syncNative, inputIssue } from "./native.js";
import { agentWords } from "./feedback.js";
import { modelTag, detailModel, reviewCount, reviewBody, terminalBatch } from "./trace.js";

const STATES = {
  get blocked() { return [ui("Blocked", "已拦截"), "need"]; },
  get working() { return [ui("Running", "运行中"), "work"]; }, get running() { return [ui("Running", "运行中"), "work"]; }, get "needs you"() { return [ui("Needs approval", "等你确认"), "need"]; },
  get "gone quiet"() { return [ui("No updates", "暂停更新"), "need"]; }, get queued() { return [ui("Queued", "排队中"), "work"]; }, get routing() { return [ui("Preparing", "准备中"), "work"]; },
  get archived() { return [ui("Archived", "已归档"), ""]; }, get idle() { return [ui("Idle", "空闲"), ""]; }, get open() { return [ui("Open", "已打开"), ""]; }, get done() { return [ui("Done", "已完成"), "good"]; }, get failed() { return [ui("Failed", "失败"), "bad"]; },
  get needs_choice() { return [ui("Choose a tool", "待选择"), "need"]; }, get cancelled() { return [ui("Stopped", "已停止"), ""]; },
};
const ATTENTION = new Set(["needs you","gone quiet","needs_choice","failed","blocked"]);
const WINDOWS = {get open() { return ui("PC window connected", "电脑窗口已连接"); }, get opening() { return ui("Connecting to PC window", "正在连接电脑窗口"); }, get failed() { return ui("Window didn’t open. Task saved.", "窗口未打开，任务已保留"); }, get unconfirmed() { return ui("PC window connection unconfirmed", "电脑窗口未确认连接"); }};
const PROVIDERS = { codex:">_", claude:"✳︎", kimi:"K", gemini:"✦" };
const name = a => a==="gemini" ? "agy · Gemini" : Object.hasOwn(AGENTS,a) ? AGENTS[a] : a || ui("Choose a tool", "待选择");
const badge = a => el("span",{className:"pc-badge "+(Object.hasOwn(PROVIDERS,a) ? a : ""), textContent:PROVIDERS[a] || "·", ariaHidden:"true"});
const label = value => {
  const [text,tone] = STATES[value] || [value,""];
  return el("span",{className:"pc-state "+tone,textContent:text});
};
const age = stamp => {
  if (!stamp) return "";
  const m=Math.max(0,Math.floor((Date.now()/1000-stamp)/60));
  return m < 1 ? ui("Just now", "刚刚") : m < 60 ? m + ui(" min ago", " 分钟前") : m < 1440 ? Math.floor(m/60) + ui(" hr ago", " 小时前") : Math.floor(m/1440) + ui(" d ago", " 天前");
};
const timeOpts={hour:"2-digit",minute:"2-digit",hour12:false};
let timeToday=new Intl.DateTimeFormat(language,timeOpts);
let timeDated=new Intl.DateTimeFormat(language,{...timeOpts,month:"numeric",day:"numeric"});
onLanguageChange(() => {
  timeToday=new Intl.DateTimeFormat(language,timeOpts);
  timeDated=new Intl.DateTimeFormat(language,{...timeOpts,month:"numeric",day:"numeric"});
});
const clock = stamp => {
  if (!stamp) return "";
  const t = new Date(typeof stamp === "number" && stamp < 1e12 ? stamp * 1000 : stamp);
  if (!Number.isFinite(t.getTime())) return "";
  const today = t.toDateString() === new Date().toDateString();
  return (today?timeToday:timeDated).format(t);
};
const handle = item => item.key ? item.key.slice(item.key.indexOf("-")+1).slice(-6) : "";
const route = key => "#/desk/"+key;
const viewing = key => !!key && [route(key),route(key)+"/review",route(key)+"/notice"].includes(location.hash);
const mark = (box, value, field) => {
  for (const b of box.querySelectorAll("button")) b.setAttribute("aria-pressed",String(b.dataset[field]===value));
};
const noticeCount=s=>Math.max(0,(Number(s.notice_count)||0)-(s.answered_notice_count||0)-(s.queued_notice_count||0));
const unsynced=s=>s.type==="session"&&s.agent==="codex"&&s.pending_question_count===undefined&&!!s.last_notice?.question;
const unreadNotice=s=>s.key && noticeCount(s)>0 && s.last_notice?.id && s.last_notice.id!==stored("read-"+s.key);
const attention=s=>ATTENTION.has(s.status) || unreadNotice(s) || s.pending_question_count>0 || s.unconfirmed_notice_count>0 || s.prompt_count>0 || !!s.prompts?.length;
function sessionRow(s,showReviews=false) {
  const link = el(s.key?"a":"div", {className:"pc-row", ...(s.key?{href:route(s.key)+(showReviews?"/review":"")}:{})});
  if (s.key) link.dataset.key=s.key;
  const desc = [s.lead && name(s.lead)+" →", name(s.agent)].filter(Boolean).join(" ");
  const capability = s.native ? channel(s) : s.can_terminal ? ui("Interactive", "可控终端") : s.stale ? ui("Offline history", "离线记录") : s.window==="open" ? ui("Linked", "双端") :
    s.type==="archive" ? ui("Reviews", "互审") : s.type==="job" ? ui("Tasks", "任务") : s.can_send ? ui("Original thread", "原线程") : s.key ? ui("Read-only", "只读") : ui("No history", "无记录");
  link.append(badge(s.agent),el("div",{className:"pc-body"},
    el("div",{className:"pc-meta"},el("strong",{textContent:desc}),el("span",{textContent:capability,className:"pc-kind"}),
      s.background && el("span",{className:"pc-kind",textContent:ui("Background", "后台")}),label(s.status)),
    el("div",{className:"pc-title",textContent:s.title || s.project}),
    (s.model || !!s.review_count || !!noticeCount(s) || !!s.prompt_count) && el("div",{className:"pc-model-meta"},modelTag(s),
      !!(s.prompt_count||s.pending_question_count) && el("span",{className:"pc-notice-total",textContent:(s.prompt_kind==="permission"?ui("Confirm ", "待确认 "):ui("Pending ", "待答 "))+((s.prompt_count||0)+(s.pending_question_count||0))}),
      !!s.unconfirmed_notice_count && el("span",{className:"pc-notice-total",textContent:ui("Check ", "待核对 ")+s.unconfirmed_notice_count}),
      !!noticeCount(s) && ((!s.pending_question_count&&!s.unconfirmed_notice_count) || (unreadNotice(s)&&!s.last_notice.question)) && el("span",{className:"pc-notice-total",textContent:unreadNotice(s)?
        (s.last_notice.question?ui("Unread question", "未读提问"):ui("Unread alert", "未读提醒"))+" · "+clock(s.last_notice.time):ui("Alerts ", "提醒 ")+noticeCount(s)+ui("", " 条")}),
      !!s.review_count && el("span",{className:"pc-peer-total",textContent:ui("Reviews ", "互审 ")+s.review_count+ui("", " 条")})),
    !(s.summary && s.title && s.key && s.summary.startsWith(s.title)) && el("div",{className:"pc-excerpt",textContent:s.key ? s.summary || ui("No messages yet", "还没有可见消息") : ui("No matching session history yet", "暂未匹配到公开的会话记录")}),
    el("div",{className:"pc-foot"},el("span",{textContent:s.key?"#"+handle(s):ui("Process detected", "已检测到进程")}),
      s.waiting && s.waiting>0 ? el("span",{textContent:s.waiting+ui(" queued", " 条等待发送")}):"",el("span",{textContent:age(s.updated)}))));
  return link;
}

const storeKey = k => "wb-mobile-pc:"+k;
const volatileState=new Map();
function stored(k) {
  if(volatileState.has(k))return volatileState.get(k);
  try {return JSON.parse(sessionStorage.getItem(storeKey(k))||"null");} catch {return null;}
}
function remember(k,v) {
  try {
    if(v)sessionStorage.setItem(storeKey(k),JSON.stringify(v));
    else sessionStorage.removeItem(storeKey(k));
    volatileState.delete(k);
  }catch{
    // Quota or privacy settings must not turn an explicit answer into an
    // unrelated plain message. Fall back to this page only.
    volatileState.set(k,v);
    try{sessionStorage.removeItem(storeKey(k));}catch{}
  }
}

// A new page can be served before the companion restarts. During that gap
// remember only this tab's confirmed, explicit form receipts, never answer text.
const legacyKey=(key,version)=>"sent-answer-"+key+"-"+version;
function withFormReceipts(s){
  if(s.open_questions||s.pending_question_count!==undefined||!s.version||!s.notice_count)return s;
  const states=stored(legacyKey(s.key,s.version));
  if(!states)return s;
  const statuses=Object.values(states);
  return {...s,reply_states:states,last_notice:states[s.last_notice?.id]?null:s.last_notice,
    answered_notice_count:statuses.filter(x=>x==="replied").length,
    queued_notice_count:statuses.filter(x=>x==="queued").length};
}

function codeTools(pre) {
  const copy=el("button",{className:"md-copy",type:"button",textContent:ui("Copy code", "复制代码")});
  const code=pre.querySelector("code");
  let timer;
  copy.onclick=async()=>{
    clearTimeout(timer);
    try{
      await navigator.clipboard.writeText(code.textContent);
      copy.textContent=ui("Copied", "已复制");
    }catch{
      if(!pre.isConnected)return;
      const range=document.createRange(), selection=window.getSelection();
      range.selectNodeContents(code);
      selection?.removeAllRanges();selection?.addRange(range);
      copy.textContent=ui("Copy manually", "请手动复制");
    }
    timer=setTimeout(()=>{copy.textContent=ui("Copy code", "复制代码");},2200);
  };
  const wrap=el("div",{className:"md-code"});
  pre.replaceWith(wrap);
  pre.tabIndex=0;
  wrap.append(copy,pre);
}

// Parse public messages only. Keep a reversible, exact view of the displayed
// text, including when a review switches between its preview and full body.
function messageReader(node,header,body,raw) {
  let text="",formatted=null;
  const toggle=el("button",{type:"button",className:"md-toggle"});
  function display(){
    node.toggleAttribute("data-raw",raw);
    toggle.textContent=raw?ui("Preview", "排版"):ui("Source", "原文");
    toggle.setAttribute("aria-label",raw?ui("Show formatted Markdown", "查看 Markdown 排版"):ui("Show Markdown source", "查看 Markdown 原文"));
    body.replaceChildren(raw?el("pre",{className:"md-source",textContent:text}):formatted);
  }
  toggle.onclick=()=>{raw=!raw;display();};
  return (value,reading=value)=>{
    text=value;
    try{
      formatted=markdown(reading);
      formatted.querySelectorAll("pre").forEach(codeTools);
      const marked=formatted.childElementCount>1 || formatted.querySelector(":scope > :not(p), p > *");
      if(marked||raw||reading!==text)header.append(toggle);
      else toggle.remove();
      display();
    }catch{
      // A damaged or incomplete message must not hide the rest of the thread.
      toggle.remove();
      body.replaceChildren(el("pre",{textContent:text}));
    }
  };
}

const questionLabels={get answered() { return ui("Answered", "已回答"); },get replied() { return ui("Replied", "已回复"); },get queued() { return ui("Queued", "已排队"); },get sending() { return ui("Sending", "提交中"); },get unconfirmed() { return ui("Unconfirmed", "待核对"); },
  get draft() { return ui("Check draft", "草稿待核对"); },get history() { return ui("Past question", "历史提问"); },get record() { return ui("Sync pending", "状态待同步"); }};
// Mirror the server's require_reply for instant feedback on edited drafts.
// Only the server can validate the current question revision and reserve it.
function hasAnswers(text,titles){
  if(!titles)return true; // older drafts are validated on the PC
  let rest=text;
  for(const [i,title] of titles.entries()){
    const marker=title+" ",start=rest.indexOf(marker);
    if(start<0||(i&&!rest.slice(0,start).split("\n",1)[0].trim()))return false;
    rest=rest.slice(start+marker.length);
  }
  return !!titles.length&&!!rest.split("\n",1)[0].trim();
}
function questionView(item,data){
  if(!item.notice||!item.questions?.length)return item;
  const slots=data.open_questions?.[item.id];
  const state=data.reply_states?.[item.id] || (data.open_questions!=null?
    (!slots?.length?"answered":slots.length===item.questions.length?"open":"partial"):item.question_state||"record");
  return {...item,question_state:state,remaining:slots??item.questions.map((_,i)=>i),
    reply_parts:data.reply_parts?.[item.id],
    reply_token:data.reply_tokens?.[item.id]||item.reply_token};
}

function eventNode(item,agent,opened,raw=false) {
  const isReview = item.kind === "review";
  const direction = item.direction === "in" ? [item.peer,agent] : [agent,item.peer];
  const title = item.notice ? name(agent)+(item.question_turn?ui(" · Turn ", " · 第 ")+item.question_turn+ui("", " 轮"):"")+(item.questions?.length?ui(" · Question", " · 提问"):ui(" · Alert", " · 提醒")) : item.source==="file" ? (item.direction==="out"?ui("Codex wrote", "Codex 写入"):ui("Codex read · ", "Codex 读取 · ")+name(item.peer)) : isReview ? direction.map(name).join(" → ") :
    item.who === "user" ? (item.pending ? ui("You · Queued", "你 · 等待发送") : ui("You", "你")) :
      item.who === "assistant" ? name(agent) : ({command:ui("Log", "命令"),output:ui("Output", "输出"),error:ui("Command failed", "执行错误")})[item.kind] || ui("History", "记录");
  const header = el("div",{className:"event-by"},el("strong",{textContent:title}), modelTag(item,true), item.approved && el("span",{textContent:ui("Approved", "已通过")}),
    item.time && el("time",{textContent:clock(item.time)}));
  const state=item.question_state;
  const folded=Object.hasOwn(questionLabels,state);
  if(state==="partial"||state==="open"){
    header.firstChild.textContent=title.replace(/(?:Question|提问)$/,state==="partial"?ui("Questions left · ", "剩余 ")+item.remaining.length+ui("", " 题待答"):ui("Awaiting reply", "待回答"));
  }
  let node;
  if (item.kind==="output" || item.kind==="command"){
    const summary = el("summary",{},el("strong",{textContent:title}), el("code",{textContent:item.text.split("\n",1)[0].slice(0,90)}));
    node=el("details",{open:opened.has(item.id)},summary,el("pre",{textContent:item.text}));
  } else if(item.kind==="chat" || isReview){
    const body=el("div",{className:"desk-body"});
    if(folded){
      const done=["answered","replied"].includes(state);
      const summary=el("summary",{},el("strong",{textContent:(done?"✓ ":"")+questionLabels[state]}),
        el("span",{className:"question-title",textContent:item.questions.map(q=>q.title).join(" · ")}),
        item.time && el("time",{textContent:clock(item.time)}));
      node=el("details",{open:opened.has(item.id)},summary,header,body);
      if(state==="record")node.append(el("small",{textContent:ui("Still syncing answers. No need to resend answers you’ve already given.", "回答状态尚未同步。已答过的题无需重发。")}));
      if(state==="queued")node.append(el("small",{textContent:ui("Answer queued. Delivery isn’t confirmed yet. Don’t resend it.", "回答在队列中，尚未确认送达。无需重复发送。")}));
      if(state==="unconfirmed")node.append(el("small",{textContent:ui("Delivery unconfirmed. Check the receipt or the original chat first.", "未确认送达，请先查回执或核对原对话。")}));
      if(state==="draft")node.append(el("small",{textContent:ui("The answer may still be in the original input box. Check the terminal before sending it again.", "答案可能还在原窗口输入框内，请先检查终端，避免重复发送。")}));
      if(state==="history")node.append(el("small",{textContent:ui("History only. Go to the latest turn in this session to answer open questions.", "此处仅供回看。同一会话的未答问题可在最新轮次处理。")}));
    }else node=el("article",{},header,body);
    const render=messageReader(node,header,body,raw);
    if(isReview)reviewBody(node,body,item,opened.has(item.id),render);
    else if(state==="partial"){
      // Display exactly the same slots as the form. The original view retains the entire notice.
      const remaining=item.remaining.map(i=>{
        const q=item.questions[i];
        return [q.title,...(q.options||[]).map(option=>"- "+option)].join("\n");
      }).join("\n\n");
      render(item.text,remaining);
    }
    else render(item.who==="user"?item.text:agentWords(item.text));
    const parts=Object.entries(item.reply_parts||{});
    if(parts.length&&(state==="partial"||parts.some(([,v])=>v!==state))){
      const labels=parts.map(([i,v])=>ui("Q", "第 ")+(Number(i)+1)+ui(" ", " 题")+(questionLabels[v]||ui("Unconfirmed", "待核对")));
      node.append(el("small",{className:"reply-parts",textContent:labels.join(" · ")}));
    }
  } else {
    node=el("article",{},header,el("pre",{textContent:item.text}));
  }
  if (item.truncated) node.append(el("small",{textContent:ui("This entry was shortened.", "此条过长，已截断。")}));
  node.dataset.event=item.id;
  node.className="desk-event "+item.kind+(item.who==="user"?" me":"")+(isReview?" "+item.direction:"")+(item.notice?" notice":"")+(folded?" question-history "+state:"");
  return node;
}

export function projectDesk(api, refresh) {
  let index = {projects:[],agents:[]}, filter="live", drawKey="", selected="", forcedFolder="";
  let current=null, mode="all", target="", turn="", rows=[], before=null, itemsKey="", paging=false;
  const pictures=new Map();
  const rendered=new WeakMap();
  let busy=false, loadingFolders=false, invalid=false, epoch=0, pageSerial=0;
  const error = (msg,ok=false) => {
    $("desk-receipt").textContent=msg;
    $("desk-receipt").classList.toggle("success",ok);
  };
  const pcError = msg => { $("pc-create-error").textContent=msg; };
  const agency = s => s.native ? channel(s) : s.can_terminal ? ui("Interactive", "可控终端") : s.can_send ? (s.type==="job"?ui("Same task", "同一任务"):ui("Original thread", "原线程")) : ui("Read-only", "只读");

  // A lookup never contains the command, even if the original POST did not reach the PC.
  // After locking, keep only opaque ticket numbers so re-authentication can recover them.
  let receipts=stored("receipts") || [],closingMessage="";
  if(!Array.isArray(receipts)) receipts=[];
  const pendingFor = key => key && receipts.find(r=>r.target===key);
  const notices={
    get blocked() { return ui("Blocked before reaching the AI. Check the task for details and retry manually.", "已拦截，指令未发给 AI。请在任务中查看原因并手动重试。"); },
    get rejected() { return ui("The CLI declined the message. Check whether the session is still running.", "CLI 拒绝了这条指令，请核对会话是否仍在运行。"); },
    get draft() { return ui("Not submitted automatically. Check the PC input box for a draft.", "未自动提交，原窗口可能留有草稿，请先核对电脑输入框。"); }
  };
  const draftHold=s=>!!s&&stored("check-draft-"+s.key)===s.version;
  const checked=el("button",{id:"desk-checked",type:"button",className:"desk-link",textContent:ui("I checked the PC window", "已核对原窗口"),
    onclick:()=>{
      if(!active(current)||busy||!draftHold(current))return;
      remember("check-draft-"+current.key,null);
      error(ui("Ready to send again. Nothing was resent.", "已解除发送保护。没有自动重发。"),true);
      composer();
    }});
  const checkDraft=el("div",{id:"desk-check-draft",hidden:true,role:"alert"},el("span",{textContent:notices.draft}),checked);
  $("desk-pending").after(checkDraft);
  function keepNotice(item,status,source){
    if(!item.version||!item.target)return;
    if(status==="draft")remember("check-draft-"+item.target,item.version);
    else if(source!=="desk"&&Object.hasOwn(notices,status))
      remember("return-notice-"+item.target,{version:item.version,status});
  }
  const accepted={get steered() { return ui("Added to the current turn.", "已插入当前这一轮。"); },get redirecting() { return ui("Stop requested. The task will continue in the same session.", "已请求中断，随后在原会话继续。"); },
    get closing() { return ui("Requested to close this CLI.", "已请求关闭这个 CLI。"); },get closed() { return ui("CLI closed.", "已关闭这个 CLI。"); },get interrupting() { return ui("Requested to stop this turn.", "已请求停止当前一轮。"); },
    get stored() { return ui("Saved on the PC. The AI hasn’t been notified.", "文件已存到电脑，尚未通知 AI。"); },get pressed() { return ui("Key sent.", "按键已发送。"); },get typed() { return ui("Typed in the original terminal. Press Enter to submit.", "已输入到原终端，未自动回车。"); },get answered() { return ui("Codex received your answer.", "Codex 已收到回答。"); }};
  const uncertain = result => !["accepted","queued","rejected","blocked","submitted","draft"].includes(result?.status)
    && !Object.hasOwn(accepted,result?.status);
  function track(item) {
    receipts.push(item);
    remember("receipts",receipts);
    showReceipts();
  }
  function clearTicket(item) {
    receipts=receipts.filter(r=>r.ticket!==item.ticket);
    remember("receipts",receipts);
    showReceipts();
  }
  function abandon(item) {
    if(!item || busy || !confirm(ui("Stop checking? This won’t undo a delivered command. Sending it again could run it twice.", "放弃查询不会撤回已送达的指令。再次发送可能会重复执行。确认放弃？"))) return;
    clearTicket(item);
    if(item.target===target) {error("");composer();}
    if(item.target==="launch") {pcError("");launchControls();}
  }
  function showReceipts() {
    const panel=$("pc-outstanding");
    panel.hidden=!receipts.length;
    panel.replaceChildren(...receipts.map(item=>{
      const check=el("button",{type:"button",className:"desk-link",textContent:ui("Check receipt", "查回执"),onclick:()=>verifyTicket(item,"list")});
      const drop=el("button",{type:"button",className:"desk-link",textContent:ui("Stop checking", "放弃查询"),onclick:()=>abandon(item)});
      return el("div",{},el("span",{textContent:(item.target==="launch"?ui("One launch", "有一次启动"):ui("One message", "有一条指令"))+ui(" unconfirmed · ", "尚未确认 · ")+item.ticket.slice(-6)}),check,drop);
    }));
  }
  function locateReceipt(result, item, source) {
    if(uncertain(result)) {
      if(source==="away")return;
      if (result?.status==="unknown" && item.target.startsWith("native-")) {
        announce(source,ui("Submission unconfirmed. Check the original window before sending again.", "未能确认是否提交，请核对电脑原窗口，勿重复发送。"));
        if(source==="desk")refresh();
        return;
      }
      const msg=result?.status==="missing"?ui("No receipt yet. Check the project history first. Checking won’t resend anything.", "电脑暂未查到回执。请先核对项目记录，查询不会重发。"):ui("Result unconfirmed. Check the receipt later. Checking won’t resend anything.", "结果未确认。请稍后查回执，查询不会重发。");
      announce(source,msg); return;
    }
    clearTicket(item);
    keepNotice(item,result.status,source);
    panel.result(item,result);
    if(item.operation==="reply" && ["steered","queued","submitted","accepted"].includes(result.status)){
      const key="draft-"+item.target,d=stored(key);
      // A direct answer supersedes only its own inserted form. Preserve
      // the user's text before/after it, attachments and unrelated answers.
      if(item.reply_to&&d?.reply_to===item.reply_to&&d.version===item.version&&d.formText&&
         JSON.stringify(item.reply_slots)===JSON.stringify(d.reply_slots)){
        const place=d.text.lastIndexOf(d.formText);
        if(place>=0){
          const left=d.text.slice(0,place).replace(/(?:\n|  )$/,"");
          const text=left+d.text.slice(place+d.formText.length);
          remember(key,text?{version:d.version,text}:null);
          if(source==="desk"&&target===item.target&&current?.version===item.version&&$("desk-text").value===d.text)
            $("desk-text").value=text;
        }
      }
      if(item.legacyNotice && result.key===item.target){
        const k=legacyKey(item.target,item.version);
        remember(k,{...stored(k),[item.legacyNotice]:["queued","accepted"].includes(result.status)?"queued":"replied"});
      }
      const message=result.status==="steered"?ui("Answer sent to the current turn.", "已回复到当前这一轮。"):result.status==="queued"?ui("Answer queued. No need to send it again.", "回答已排队，无需再次插话。"):
        result.status==="submitted"?ui("Answer submitted to the original window.", "回答已提交到原窗口。"):ui("Workbench received your answer.", "工作台已接收回答。");
      announce(source,message,true,result.key);
      if(source==="desk")refresh();
      return;
    }
    if(["closing","closed","interrupting","stored","pressed","typed","answered"].includes(result.status)){
      const exited=["closed","closing"].includes(result.status) && !result.key?.startsWith("job-");
      if(exited && source==="desk" && !current?.job_id && item.target===target){
        closingMessage=[current?.project,current&&name(current.agent),"#"+target.slice(-6),accepted[result.status]].filter(Boolean).join(" · ");
        location.replace("#/pc");
        return;
      }
      announce(source,accepted[result.status],true,exited?"":result.key);
      if(source==="desk" && !["pressed","typed"].includes(result.status))refresh();
      return;
    }
    if(result.status==="blocked") {
      const message=notices.blocked;
      if(source==="launch") {
        $("pc-create").close();
        location.hash=route(result.key);
      } else {
        announce(source,message,false,result.key);
        if(source==="desk")refresh();
      }
      return;
    }
    if(result.status==="draft") {
      if(source!=="desk")announce(source,notices.draft,false,result.key);
      else error("");
      if(source==="desk")refresh();
      return;
    }
    if(result.status==="rejected") {
      announce(source,notices.rejected);
      return;
    }
    const msg=accepted[result.status] || (result.status==="submitted"?ui("Submitted to the PC window. Waiting for the CLI.", "已提交到电脑原窗口，等待 CLI 回复。"):result.status==="queued"?ui("Queued for Codex to read in the original thread.", "已加入 Codex 队列，等待原线程读取。"):ui("Workbench received your message.", "Workbench 已收取指令。"));
    const draft=stored("draft-"+item.target);
    if(draft && draft.version===item.version) remember("draft-"+item.target,null);
    if(source==="away")return;
    if(source==="list"){
      announce("list",msg,true,result.key); return;
    }
    if(source==="launch") {
      $("pc-prompt").value="";
      $("pc-create").close();
    } else {
      if(current?.version===item.version) $("desk-text").value="";
      if(result.key===target) {
        error(msg,true);
        if(!invalid){
          if(turn){turn="";change();}
          refresh();
        }
        return;
      }
    }
    if(result.window) remember("opened-"+result.key,result.window);
    location.hash=route(result.key);
  }
  function announce(source,msg,ok=false,id="") {
    if(source==="away")return;
    if(source==="list"){
      showReceipts();
      const panel=$("pc-outstanding");
      panel.hidden=false;
      panel.append(el("p",{role:"status",className:ok?"success":""},msg,id && el("a",{href:route(id),className:"desk-link",textContent:ui(" Open session ›", " 打开会话 ›")})));
    } else if(source==="launch") pcError(msg);
    else error(msg,ok);
  }
  function controls() {
    composer();
    launchControls();
  }
  async function verifyTicket(item,source) {
    if(!item || busy)return;
    const stamp=epoch;
    busy=true;controls();
    const visible=()=>source==="list"?location.hash==="#/pc":source==="launch"?$("pc-create").open:target===item.target && viewing(target);
    try {
      const result=await api("pc/receipts/lookup",{ticket:item.ticket});
      if(stamp===epoch)locateReceipt(result,item,visible()?source:receiptView(item));
    } catch {
      if(stamp===epoch && visible()) announce(source,ui("Couldn’t check delivery. The receipt ID was saved. Try again later.", "查询失败。回执编号已保留，请稍后再查。"));
    } finally {
      if(stamp===epoch){busy=false;controls();}
    }
  }
  // Only definitive, first-attempt validation failures can release a new ticket.
  const refused = ex => [400,404,409,422].includes(ex.status);
  $("pc-check").onclick=()=>verifyTicket(pendingFor("launch"),"launch");
  $("pc-forget").onclick=()=>abandon(pendingFor("launch"));
  $("desk-check").onclick=()=>verifyTicket(pendingFor(target),"desk");
  $("desk-forget").onclick=()=>abandon(pendingFor(target));


  function list() {
    const q=$("pc-search").value.trim().toLocaleLowerCase();
    const visible=[];
    let total=0,live=0,working=0;
    for (const group of index.projects) {
      const shown=group.items.filter(s=>{
        if(s.active) live++;
        if(["working","running"].includes(s.status)) working++;
        if(filter==="review" && !s.lead && !s.review_count && s.type!=="archive")return false;
        if(filter==="live" && !s.active || filter==="attention" && !attention(s)) return false;
        return !q || [group.name,group.path,name(s.agent),s.agent==="gemini"?"Antigravity":"",s.agent,s.model,
                      s.title,s.summary,s.last_notice?.text,s.key].join(" ").toLocaleLowerCase().includes(q);
      });
      if(shown.length){visible.push({...group,items:shown});total+=shown.length;}
    }
    $("pc-count").textContent=working?"("+working+")":"";
    $("pc-summary").textContent=visible.length+ui(visible.length===1?" project · ":" projects · ", " 个项目 · ")+total+ui(total===1?" session":" sessions", " 条会话");
    const reviewNote=$("pc-review-note");
    reviewNote.hidden=filter!=="review";
    reviewNote.textContent=filter==="review" ? ui("Original threads, shared tasks, and archived discussions with reviews. Open a session to see the exchange.", "这里汇总有互审往来的原线程、协作任务和已归档的问答。点会话直接查看。")+
      (index.invalid_archives ? ui("Unreadable archives · ", "有 ")+index.invalid_archives+ui(". These files are too large or in an unexpected format.", " 份本地归档格式异常或超出限制。") : "") : "";
    $("pc-empty").hidden=!!visible.length;
    $("pc-empty").textContent=filter==="review"?ui("No matching reviews.", "没有匹配的互审任务。"):q?ui("No matching projects or sessions.", "没有匹配的项目或会话。"):filter==="attention"?ui("No sessions need attention.", "没有待处理的会话。"):
      live?ui("No matching sessions.", "没有匹配的会话。"):ui("No open sessions. Choose All to see previous tasks.", "当前没有打开的会话。选择「含历史」查看已有任务。");
    $("pc-list").replaceChildren(...visible.map(g=>{
      const start = el("button",{type:"button",className:"pc-plus",textContent:"＋",title:ui("Start a CLI in this project", "在此项目新开 CLI"),ariaLabel:ui("Start a CLI in ", "在 ")+g.name+ui("", " 新开 CLI"),
        onclick:()=>launchForm(g.name)});
      return el("section",{className:"pc-group"},
        el("div",{className:"pc-project-title"},el("h2",{textContent:g.name,title:g.path}),
           el("span",{textContent:g.items.length}),start),...g.items.map(s=>sessionRow(s,filter==="review")));
    }));
  }
  function drawIndex(data) {
    index={...data,projects:data.projects.map(g=>({...g,items:g.items.map(withFormReceipts)}))};
    if(closingMessage){announce("list",closingMessage,true);closingMessage="";}
    const sync=index.projects.some(g=>g.items.some(unsynced));
    $("pc-upgrade").hidden=Array.isArray(data.interactive)&&!sync;
    $("pc-upgrade").querySelector("summary").textContent=sync?ui("Update the phone service to sync answered questions", "手机服务待更新 · 已回答的问题暂未同步"):ui("Update the phone service for Codex alerts and new controls", "手机服务待更新 · 暂时看不到 Codex 提醒和新控制");
    if($("pc-create").open)launchControls();
    const sig = language+JSON.stringify(index)+Math.floor(Date.now()/60000);
    if(drawKey!==sig){drawKey=sig;list();}
  }
  $("pc-search").addEventListener("input",list);
  $("pc-filter").addEventListener("click",e=>{
    if(!e.target.dataset.filter) return;
    filter=e.target.dataset.filter;
    mark($("pc-filter"),filter,"filter");
    list();
  });

  let folders=[],interactive=false;
  const agents=()=>interactive?(index.interactive||[]):index.agents;
  function choices(prefer="") {
    const pick=$("pc-project"), q=$("pc-project-query").value.trim().toLocaleLowerCase();
    const options=folders.filter(n=>n.toLocaleLowerCase().includes(q));
    pick.replaceChildren(new Option(options.length?ui("Choose a project", "选择项目"):ui("No matching projects", "没有匹配的项目"),""),
      ...options.map(n=>new Option(n,n)));
    if(options.includes(prefer)) pick.value=prefer;
    else if(options.length===1) pick.value=options[0];
  }
  function providers(available) {
    if(!available.includes(selected)) selected=available.includes("codex")?"codex":available[0]||"";
    $("pc-provider").replaceChildren(...Object.keys(AGENTS).map(a=>{
      const b=el("button",{type:"button",value:a,disabled:!available.includes(a)},badge(a),a==="gemini"?"agy":name(a));
      b.dataset.provider=a;
      b.onclick=()=>{selected=a;mark($("pc-provider"),a,"provider");};
      return b;
    }));
    mark($("pc-provider"),selected,"provider");
  }
  function launchControls() {
    const pending=pendingFor("launch");
    $("pc-pending").hidden=!pending;
    $("pc-check").disabled=$("pc-forget").disabled=busy;
    const conflict=launchConflict(index,$("pc-project").value,pending);
    $("pc-start-mode").hidden=!index.interactive?.length;
    $("pc-managed").disabled=$("pc-interactive").disabled=busy||loadingFolders||!!pending;
    $("pc-managed").setAttribute("aria-pressed",String(!interactive));
    $("pc-interactive").setAttribute("aria-pressed",String(interactive));
    $("pc-prompt").hidden=$("pc-prompt-label").hidden=interactive;
    $("pc-prompt").required=!interactive;
    $("pc-launch").textContent=interactive?ui("Open native terminal", "打开原生终端"):ui("Start and show on PC", "启动并在电脑显示");
    $("pc-launch-hint").textContent=interactive?ui("This opens the CLI on your PC. Use Terminal to view it, type, or answer questions. Closing the CLI stops the task.", "电脑会打开真实 CLI。点「终端」看画面、答题或输入，关闭 CLI 会停止任务。"):
      ui("This session will open on your PC. Closing the window won’t stop the task. Avoid running two tasks that edit the same project.", "电脑会打开同一会话，关掉窗口后任务会继续。请避免同时运行多个会改动同一项目的任务。");
    $("pc-launch").disabled=busy || loadingFolders || !agents().length || !!pending || conflict;
    for(const id of ["pc-project-query","pc-project","pc-prompt"]) $(id).disabled=busy || !!pending;
    for(const b of $("pc-provider").querySelectorAll("button")) b.disabled=busy || !!pending || !agents().includes(b.value);
  }
  function setLaunchMode(value){
    if(busy||loadingFolders||pendingFor("launch"))return;
    interactive=value;providers(agents());launchControls();pcError("");
  }
  $("pc-interactive").onclick=()=>setLaunchMode(true);
  $("pc-managed").onclick=()=>setLaunchMode(false);
  async function launchForm(prefer="",provider="") {
    if (loadingFolders || busy) return;
    const stamp=epoch;
    interactive=false;forcedFolder=prefer;
    selected=provider || selected;
    $("pc-project-query").value="";
    $("pc-prompt").value="";
    $("pc-project").replaceChildren();
    $("pc-provider").replaceChildren();
    pcError(pendingFor("launch")?ui("Previous launch unconfirmed. Check its receipt first. Checking won’t launch a task.", "上次启动尚未确认。请先查回执，查回执不会新开任务。"):"");
    loadingFolders=true;
    launchControls();
    $("pc-create").showModal();
    try {
      const [catalog,capabilities] = await Promise.all([api("projects"),index.agents.length ? index : api("pc")]);
      if(stamp!==epoch || !$("pc-create").open) return;
      folders=catalog.map(row=>row.name).filter(n=>!n.startsWith("("));
      index=capabilities;
      choices(forcedFolder);
      providers(index.agents);
      if(!pendingFor("launch")){
        if(!index.agents.length) pcError(ui("No available CLI found.", "没有找到可用的 CLI。"));
        if(forcedFolder && !folders.includes(forcedFolder)) pcError(ui("This folder can’t launch a CLI. Choose another project.", "此会话不在可启动的项目目录内，请另选项目。"));
      }
    } catch(e) {if(stamp===epoch)pcError(e.message);}
    finally {if(stamp===epoch){loadingFolders=false;launchControls();}}
  }
  $("pc-project-query").oninput=()=>{choices($("pc-project").value);launchControls();};
  $("pc-project").onchange=()=>{pcError("");launchControls();};
  $("pc-new").onclick=()=>launchForm();
  $("pc-close").onclick=()=>{if(!busy)$("pc-create").close();};
  $("pc-create").addEventListener("cancel",e=>{if(busy)e.preventDefault();});
  $("pc-new-form").onsubmit=async e=>{
    e.preventDefault();
    if(busy || loadingFolders || !selected || pendingFor("launch")) return;
    const stamp=epoch;
    const msg={project:$("pc-project").value,agent:selected,...(interactive?{}:{text:$("pc-prompt").value.trim()})};
    if(launchConflict(index,msg.project,null))return;
    if(!msg.project||(!interactive&&!msg.text)) return pcError(interactive?ui("Choose a project.", "请选择项目。"):ui("Choose a project and enter instructions.", "请选择项目并输入指令。"));
    const item={target:"launch",ticket:crypto.randomUUID()};
    track(item);busy=true;launchControls();pcError("");
    try {
      const reply=await api(interactive?"pc/open-terminal":"pc",{...msg,ticket:item.ticket});
      if(stamp===epoch)locateReceipt(reply,item,$("pc-create").open?"launch":"away");
    } catch(ex) {
      if(stamp!==epoch)return;
      if(refused(ex))clearTicket(item);
      pcError(refused(ex)?ex.message:ui("Launch unconfirmed. Check the receipt first. This won’t start another task.", "启动未确认。请先查回执，查询不会再启动任务。"));
    } finally {if(stamp===epoch){busy=false;launchControls();}}
  };



  const requestPath = id => "pc/"+id+"?mode="+mode+(turn?"&turn="+turn:"");
  function change() {
    before=null;rows=[];itemsKey="";paging=false;++pageSerial;
    pictures.clear();
    $("desk-more").disabled=false;
    $("desk-events").replaceChildren();
    $("desk-more").hidden=$("desk-latest").hidden=$("desk-empty").hidden=true;
    mark($("desk-mode"),mode,"mode");
  }
  $("desk-mode").onclick=e=>{
    const next=e.target.closest("button[data-mode]")?.dataset.mode;
    if(!next || mode===next) return;
    mode=next;
    if(target) history.replaceState(null,"",route(target)+(["review","notice"].includes(mode)?"/"+mode:""));
    change();refresh();
  };
  $("desk-turn").onchange=e=>{turn=e.target.value;change();refresh();};
  const scroller=$("desk-scroll");
  const bottom=()=>scroller.scrollHeight-scroller.clientHeight-scroller.scrollTop<60;
  const latest=()=>{scroller.scrollTop=scroller.scrollHeight;$("desk-latest").hidden=true;};
  scroller.onscroll=()=>{$("desk-latest").hidden=bottom();};
  $("desk-latest").onclick=latest;

  function events(data,older=false) {
    const replyFlags=[!!data.can_terminal,!!data.can_send,!!data.prompts?.length];
    const key=JSON.stringify([language,data.turn,data.items,data.before,data.unavailable,data.pictures,replyFlags,
      data.open_questions,data.reply_states,data.reply_tokens,data.reply_parts,data.answered_notice_count,data.queued_notice_count]);
    if(!older && key===itemsKey) return;
    const pinned=!itemsKey||bottom(), oldHeight=scroller.scrollHeight,oldY=scroller.scrollTop;
    const opened=new Set([...$("desk-events").querySelectorAll("details[open], article[data-expanded]")].map(x=>x.dataset.event));
    if(older) {
      const present=new Set(rows.map(r=>r.id));
      rows=[...data.items.filter(r=>!present.has(r.id)),...rows];
      before=data.before;
    } else {
      const overlap=rows.findIndex(r=>r.id===data.items[0]?.id);
      if(overlap>0 && data.before) rows=[...rows.slice(0,overlap),...data.items];
      else {rows=data.items;before=data.before;}
      itemsKey=key;
    }
    // Keep links from older pages as long as their source messages remain visible.
    const retained=new Set(rows.map(it=>it.id));
    for(const it of data.items)retained.delete(it.id);
    for(const [id,pic] of pictures)if(!retained.has(pic.event))pictures.delete(id);
    for(const pic of data.pictures||[])pictures.set(pic.id,pic);
    const linked=new Map();
    for(const pic of pictures.values()){
      if(!linked.has(pic.event))linked.set(pic.event,[]);
      linked.get(pic.event).push(pic);
    }
    $("desk-more").hidden=!before;
    // Reuse unchanged messages so expanding a command or selecting text survives a poll.
    const feed=$("desk-events");
    const old=new Map([...feed.children].map(n=>[n.dataset.event,n]));
    const nodes=rows.map(original=>{
      const it=questionView(original,data);
      const pics=linked.get(it.id)||[],agent=data.turn_agent || data.agent;
      const signature=JSON.stringify([language,it,pics,agent,data.turn,it.questions?.length&&replyFlags]);
      const prior=old.get(String(it.id));
      if(prior && rendered.get(prior)===signature){
        old.delete(String(it.id));
        return prior;
      }
      const node=it.kind==="terminal_batch"?terminalBatch(it,data.agent,opened,api,data,eventNode):eventNode(it,agent,opened,prior?.hasAttribute("data-raw"));
      for(const pic of pics)node.append(panel.download(data,pic));
      const action=panel.questionAction(it,!!turn);
      if(action)node.append(action);
      rendered.set(node,signature);
      return node;
    });
    if(mode==="notice" && rows.length && !noticeCount(data) && data.answered_notice_count && !data.queued_notice_count){
      nodes.unshift(el("p",{className:"questions-complete",role:"status",textContent:ui("No pending questions", "没有待回答的问题")}));
    }
    for(const node of old.values())node.remove();
    let cursor=feed.firstElementChild;
    for(const node of nodes){
      if(node===cursor)cursor=cursor.nextElementSibling;
      else feed.insertBefore(node,cursor);
    }
    $("desk-empty").hidden=!!rows.length || !!data.related?.length && mode==="review";
    $("desk-empty").textContent=data.unavailable?ui("Can’t load history right now.", "当前无法读取记录。"):mode==="notice"?ui("No alerts or questions in this history.", "这段记录里没有提醒或提问。"):mode==="review"?ui("No verified reviews found yet.", "尚未找到有明确来源的互审记录。"):
      mode==="terminal"?ui("No commands or output yet.", "暂无可显示的命令或输出。"):data.native && !data.history_matched?ui("PC window found. Conversation history will appear here when it can be matched.", "已识别电脑窗口。匹配到公开对话记录后，会在这里显示。"):ui("No history yet.", "暂时没有记录。");
    if(older) scroller.scrollTop=oldY+scroller.scrollHeight-oldHeight;
    else if(pinned) latest();
    else scroller.scrollTop=oldY;
  }
  $("desk-more").onclick=async()=>{
    if(paging || !before) return;
    paging=true;
    $("desk-more").disabled=true;
    const path=requestPath(target), cursor=before, serial=pageSerial;
    try {
      const data=await api(path+"&before="+encodeURIComponent(cursor));
      if(serial===pageSerial && !invalid && current?.version===data.version && path===requestPath(target) && cursor===before) events(data,true);
    } catch(e) {if(serial===pageSerial)error(e.message);}
    finally {if(serial===pageSerial){paging=false;$("desk-more").disabled=false;}}
  };

  const active=s=>!!s && !invalid && s.key===target && s.version===current?.version && viewing(s.key);
  const receiptView=item=>active({key:item.target,version:item.version})?"desk":"away";
  const panel=tools({api,active,perform,remember,stored,error,compose,questionView,redirect:()=>compose("redirect"),
    selectionChanged:composer,pictures:()=>[...pictures.values()]});
  async function perform(s,operation,params,legacyNotice){
    if(!active(s)||busy||pendingFor(s.key))throw new Error(ui("Check the session or look up the last receipt first.", "请先核对会话或查询上次回执。"));
    if(operation==="reply"&&draftHold(s))throw new Error(notices.draft);
    const stamp=epoch,item={target:s.key,version:s.version,ticket:crypto.randomUUID(),operation};
    if(legacyNotice)item.legacyNotice=legacyNotice;
    if(operation==="reply"&&params.reply_to)Object.assign(item,{reply_to:params.reply_to,reply_slots:params.reply_slots});
    if(operation==="answer")item.question=params.question;
    busy=true;track(item);composer();
    try{
      const reply=operation==="reply";
      const out=await api("pc/"+s.key+(reply?"":"/"+operation),{...params,
        version:reply&&s.native?s.input_token:s.version,ticket:item.ticket});
      if(stamp!==epoch)return;
      locateReceipt(out,item,active(s)?"desk":"away");
      if(!active(s))return;
      if(uncertain(out))throw new Error(ui("Result unconfirmed. Check the screen or look up the receipt.", "未能确认结果，请核对画面或查询回执。"));
      if(out.status==="rejected")throw new Error(ui("Action declined. Check whether the terminal or question changed.", "当前操作未被接受，请核对终端或问题是否已更新。"));
      return out;
    }catch(ex){
      if(stamp!==epoch)return;
      if(refused(ex)){clearTicket(item);keepNotice(item,"rejected",receiptView(item));}
      else if(active(s)&&pendingFor(s.key)){
        const msg=ui("Result unconfirmed. Close this panel and check the receipt before trying again.", "结果未确认。请关闭面板后查回执，避免重复操作。");
        error(msg);throw new Error(msg);
      }
      if(active(s))error(ex.message);
      throw ex;
    }finally{
      if(stamp===epoch){busy=false;controls();}
    }
  }
  const unlink=el("button",{id:"desk-unlink",type:"button",className:"desk-link",textContent:ui("Unlink", "取消关联"),
    onclick:()=>{
      if(!active(current)||pendingFor(target)||busy)return;
      remember("draft-"+target,{version:current.version,text:$("desk-text").value});
      showAnswerTag();
      error(ui("Unlinked. This text will be sent as a regular message.", "已取消关联，保留的文字会作为普通消息发送。"),true);
    }});
  const tagLabel=el("span");
  const answerTag=el("div",{id:"desk-answer-tag",hidden:true},tagLabel,unlink);
  onLanguageChange(() => {
    checked.textContent=ui("I checked the PC window", "已核对原窗口");
    checkDraft.firstElementChild.textContent=notices.draft;
    unlink.textContent=ui("Unlink", "取消关联");
  });
  $("desk-form").querySelector(".desk-input").before(answerTag);
  function showAnswerTag(){
    const draft=current&&!invalid&&stored("draft-"+target);
    answerTag.hidden=!draft?.reply_to||draft.version!==current?.version;
    unlink.disabled=busy||!!pendingFor(target);
    tagLabel.textContent=answerTag.hidden?"":current.reply_tokens&&!Object.values(current.reply_tokens).includes(draft.reply_to)?
      ui("Question updated. Check the original.", "问题已更新，请核对原题"):ui("Answer linked. Keep the question text.", "已关联回答，请保留题目");
  }
  function composer() {
    const s=current, pending=pendingFor(target);
    panel.draw(invalid?null:s,!!(busy||pending||invalid),!!turn);
    showAnswerTag();
    checkDraft.hidden=invalid||!draftHold(s);
    checked.disabled=busy||!!pending;
    $("desk-pending").hidden=!pending;
    $("desk-check").disabled=$("desk-forget").disabled=busy;
    $("desk-form").hidden=!s || !!pending || invalid || (!s.native && !s.can_send);
    showReadOnly(invalid ? null : s,pending);
    if(!s || invalid) return;
    $("desk-send").disabled=busy || !s.can_send;
    $("desk-text").readOnly=!!pending;
    $("desk-to").textContent=[s.project,name(s.agent),"#"+handle(s)].join(" · ");
    $("desk-send").textContent=(s.can_steer||s.can_redirect||s.status==="running"||(s.type==="session"&&s.can_send&&s.status==="working"))?ui("Queue", "排队"):s.type==="session"?ui("Send to thread", "发原线程"):ui("Send", "发送");
    const notes=pending ? ui("This only checks the receipt saved on the PC.", "查询只会读取电脑保存的回执。") :
      s.prompts?.[0]?.questions[0]?.kind==="permission" ? ui("agy is waiting for you to allow or deny one action. Tap Confirm to see it.", "agy 有一项操作等你允许或拒绝，点「待确认」查看。") :
      s.prompts?.length ? ui("Tap Questions to answer. The input below only queues regular messages.", "点「待答」回答问题。下面的输入框只会排队发送普通消息。") :
      s.status==="blocked" ? ui("Message saved but not run. Check Task & files for details and retry manually.", "指令已保留，尚未执行。请在「任务与文件」中查看原因并手动重试。") :
      s.primary ? ui("This task is managed by the original Workbench. Choose Reply in task to continue.", "原工作台管理的任务，点「在原任务回复」可继续。") :
      s.type==="archive" ? ui("Archived review. Read-only.", "已归档的互审记录，只供查阅。") :
      s.can_steer ? (s.waiting?s.waiting+ui(" queued.", " 条消息排队中。"):"") :
      s.type==="session" ? (s.can_send ? ui("Queue in the original thread without interrupting the current step.", "加入原线程队列，不打断当前步骤。") :
        "") :
      (s.waiting ? s.waiting+ui(" queued.", " 条消息排队中。") : s.status==="running"?ui("This will be sent after the current step.", "将在当前步骤结束后发送。"):"");
    $("desk-notice").textContent=turn&&s.can_send?ui("Viewing a past turn. Your message will go to the current ", "正在查看历史轮次，消息会发给当前的 ")+name(s.agent)+ui(". ", "。")+notes:notes;
    syncNative(s,busy);
    if(!checkDraft.hidden)$("desk-send").disabled=$("desk-steer").disabled=$("desk-redirect").disabled=true;
    if(s.can_terminal && !s.can_send)$("desk-notice").textContent=ui("Tap Terminal to view the PC screen, type or answer questions.", "点「终端」查看电脑画面、输入文字或回答问题。");
    if(s.can_terminal && s.native && !s.can_send)$("desk-form").hidden=true;
    $("desk-text").required=!panel.bundle();
    if(panel.bundle())$("desk-text").placeholder=ui("Add a note or send the files as they are", "附上说明，或直接发送文件");
  }
  $("desk-text").oninput=()=>{
    if(current && !invalid && current.native)syncNative(current,busy);
    if(!checkDraft.hidden)$("desk-send").disabled=true;
    if(current && !invalid){
      const key="draft-"+target,prev=stored(key),text=$("desk-text").value;
      const keep=prev?.version===current.version&&prev.reply_to&&text.trim();
      remember(key,{...(keep?prev:{}),version:current.version,text});
      showAnswerTag();
    }
    error("");
  };
  $("desk-form").onsubmit=async e=>{
    e.preventDefault();
    await compose("send");
  };
  async function compose(action){
    if(busy || !current || invalid || pendingFor(target) || current.key!==target || !viewing(target)) return;
    if(draftHold(current))return;
    if(!current.can_send) return;
    if(action==="steer"&&!current.can_steer || action==="redirect"&&!current.can_redirect)return;
    const bundle=panel.bundle();
    const stamp=epoch, id=target, text=$("desk-text").value.trim() || (bundle?ui("Please review the files I uploaded", "请查看我传的文件"):"");
    if(!text){$("desk-text").focus();return;}
    if (inputIssue(current,text) || (current.native && !current.input_token)) return;
    const inputVersion=current.native ? current.input_token : current.version;
    const item={target:id,version:current.version,ticket:crypto.randomUUID(),bundle};
    const turn_token=action!=="send"?current.turn_token:undefined;
    const draft=stored("draft-"+id);
    const reply_to=draft?.version===current.version?draft.reply_to:undefined;
    const reply_slots=reply_to?draft.reply_slots:undefined;
    if(reply_to){
      if(!hasAnswers(text,draft.markers))
        return error(ui("Keep each question and answer. To send a regular message, tap Unlink. Nothing has been sent.", "请保留每道题的题目和答案。想发普通消息可点“取消关联”。尚未发送。"));
      if(draft.text.trim()!==text||current.prompts?.length||
         (current.reply_tokens&&!Object.values(current.reply_tokens).includes(reply_to)))
        return error(ui("Question updated. Check the original and your draft. Nothing sent.", "问题已更新，请先核对原题和草稿。尚未发送。"));
      Object.assign(item,{reply_to,reply_slots});
    }
    track(item);busy=true;composer();error(ui("Checking…", "正在确认…"),true);
    try {
      const reply=await api("pc/"+id,{text,action,version:inputVersion,ticket:item.ticket,turn_token,bundle,reply_to,reply_slots});
      if(stamp===epoch)locateReceipt(reply,item,receiptView(item));
    } catch(ex) {
      if(stamp!==epoch)return;
      if(refused(ex)){clearTicket(item);keepNotice(item,"rejected",receiptView(item));}
      if(receiptView(item)==="desk")error(refused(ex)?ex.message:ui("Connection lost. Delivery unconfirmed. Tap Check receipt to verify.", "网络中断，发送未确认。点击「查回执」核对本次提交。"));
    } finally {
      if(stamp===epoch){busy=false;controls();}
    }
  }
  $("desk-reopen").onclick=async()=>{
    if(!current || busy || invalid)return;
    const stamp=epoch, id=target;
    $("desk-reopen").disabled=true;
    try{
      const reply=await api("pc/"+id+"/window",{version:current.version});
      if(stamp!==epoch || id!==target || invalid)return;
      error(WINDOWS[reply.window]||ui("Requested to open the window.", "已请求打开窗口。"),reply.window!=="failed");
      refresh();
    }catch(e){if(stamp===epoch && target===id)error(e.message);}
    finally{if(stamp===epoch && id===target)$("desk-reopen").disabled=false;}
  };


  function draw(data) {
    if(target!==data.key || invalid || (turn && Number(turn)!==data.turn))return;
    data=withFormReceipts(data);
    const changed=current && current.version!==data.version;
    if(changed){
      invalid=true;
      error(ui("Session changed. Reopen it before sending.", "会话身份已变更。请重新进入此会话后再发送。"));
      $("desk-notice").textContent="";
      $("desk-reopen").hidden=true;
      composer();
      return;
    }
    if(!current){
      const draft=stored("draft-"+target);
      if(draft?.version===data.version)$("desk-text").value=draft.text;
      else if(draft)remember("draft-"+target,null);
      const windowState=stored("opened-"+target);
      if(windowState) {error(WINDOWS[windowState]||ui("Started.", "已启动。"),windowState!=="failed");remember("opened-"+target,null);}
      const delayed=stored("return-notice-"+target);
      if(delayed){
        if(delayed.version===data.version&&Object.hasOwn(notices,delayed.status))error(notices[delayed.status]);
        remember("return-notice-"+target,null);
      }
      if(!draftHold(data))remember("check-draft-"+target,null);
      if(pendingFor(target))error(ui("One message is still unconfirmed. Check its receipt first.", "有一条发送尚未确认。请先查询原回执。"));
    }
    current=data;
    reviewCount(data);
    const n=noticeCount(data),chip=$("desk-notice-count");
    chip.hidden=!n||unsynced(data);
    chip.textContent=n>99?"99+":n?String(n):"";
    chip.parentElement.setAttribute("aria-label",n?ui("Alerts and open questions · ", "提醒和待答提问，共 ")+n+ui("", " 条"):data.answered_notice_count?ui("Alerts, no open questions", "提醒记录，没有待回答的问题"):ui("Alerts and questions", "提醒和提问"));
    for(const button of $("desk-mode").querySelectorAll("button")){
      const tab=button.dataset.mode;
      button.hidden=data.type==="archive" ? tab!=="review" : tab==="notice" && !data.notice_count && mode!=="notice";
      if(tab==="terminal")button.textContent=(data.notice_count||mode==="notice"||data.turns>1)?ui("Log", "命令"):ui("Logs", "命令记录");
    }
    if(mode==="notice" && data.last_notice?.id && data.items.some(e=>e.id===data.last_notice.id))
      remember("read-"+data.key,data.last_notice.id);
    if(data.type==="archive")mark($("desk-mode"),"review","mode");
    $("desk-job").hidden=!data.job_id;
    $("desk-job").href=(data.primary?"/":"")+"#/job/"+data.job_id;
    $("desk-job").textContent=data.primary?ui("Reply in task ›", "在原任务回复 ›"):ui("Task & files ›", "任务与文件 ›");
    $("desk-reopen").hidden=!!data.primary || !data.job_id || ["open","opening"].includes(data.window);
    $("desk-title").replaceChildren(badge(data.agent),el("div",{},
      el("div",{className:"desk-heading"},el("h1",{textContent:data.type==="job" ? data.title.split(/[。！？\n]/u)[0] || data.title : data.title}),
        el("span",{className:"desk-handle",textContent:"#"+handle(data)})),
      el("div",{className:"pc-meta"},label(data.status),el("span",{textContent:[data.project,name(data.agent),
        WINDOWS[data.window] || agency(data)].filter(Boolean).join(" · ")})),detailModel(data)));
    const select=$("desk-turn");
    select.hidden=!(data.turns>1);
    if(data.turns>1 && select.dataset.n!==String(data.turns)){
      select.replaceChildren(new Option(ui("Latest · ", "最新 · ")+data.turns,""),...Array.from({length:data.turns-1},(_,i)=>new Option(ui("Turn ", "第 ")+(i+1)+ui("", " 轮"),String(i+1))));
      select.dataset.n=String(data.turns);
    }
    select.value=turn;
    const links=["all","review"].includes(mode)?data.related||[]:[];
    $("desk-related").replaceChildren(...links.map(item=>el("a",{href:route(item.key),className:"related",textContent:
      item.type==="archive"?ui("Review history · ", "互审记录 · ")+item.title+" ›":ui("Reviews · ", "互审 · ")+name(item.lead)+" → "+name(item.agent)+"  /  "+item.title+" ›"})));
    composer();
    if(!paging) events(data);
  }
  function enter(id) {
    panel.reset();
    drawKey="";
    target=id||""; current=null; invalid=false;
    mode=id && location.hash.endsWith("/review")?"review":id && location.hash.endsWith("/notice")?"notice":"all";
    turn="";reviewCount({});change();error("");
    if($("pc-create").open) $("pc-create").close();
    $("desk-remote").open=false;
    launchConflict(index,"",null);
    $("desk-title").replaceChildren();$("desk-related").replaceChildren();
    for (const x of ["desk-job","desk-reopen","desk-form","desk-read-only","desk-turn"]) $(x).hidden=true;
    $("desk-reopen").disabled=false;
    $("desk-job").removeAttribute("href");
    $("desk-notice").textContent=$("desk-to").textContent=$("desk-text").value="";
    showReceipts();
    composer();
  }
  function lock() {
    ++epoch;busy=loadingFolders=false;closingMessage="";
    panel.forget();
    receipts=receipts.map(r=>({ticket:r.ticket,target:r.target==="launch"?"launch":""}));
    enter("");index={projects:[],agents:[]};drawKey="";folders=[];selected=forcedFolder="";
    for(const id of ["pc-list","pc-project","pc-provider","pc-outstanding","desk-turn"]) $(id).replaceChildren();
    delete $("desk-turn").dataset.n;
    for(const id of ["pc-prompt","pc-project-query","pc-search"]) $(id).value="";
    for(const id of ["pc-summary","pc-count","pc-empty","pc-review-note","pc-create-error","desk-empty"]) $(id).textContent="";
    try{for(const k of Object.keys(sessionStorage)) if(k.startsWith("wb-mobile-pc:"))sessionStorage.removeItem(k);}catch{}
    volatileState.clear();
    if(receipts.length)remember("receipts",receipts);
  }


  return {drawIndex,draw,enter,lock,requestPath,dirty:()=>busy||receipts.length>0||$("pc-create").open||$("desk-text").value};
}
