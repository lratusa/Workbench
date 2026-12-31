import { $, el, size } from "./dom.js";
import { markdown, plain } from "./markdown.js";
import { AGENTS } from "./pair.js";
import { inputIssue } from "./native.js";
import { saveAction, view } from "./viewer.js";

const caption=s=>s.project+" · "+(s.agent==="gemini"?"agy":AGENTS[s.agent]||s.agent)+" · #"+s.key.slice(-6);
const button=(text,onclick,id="",className="")=>el("button",{type:"button",textContent:text,onclick,id,className});
const hint=textContent=>el("p",{className:"tool-hint",textContent});
const title=textContent=>el("h3",{textContent});
const chip=(text,fn)=>button(text,fn,"","tool-chip");
const validBundle=b=>/^[a-f0-9]{16}$/.test(b);
const LIMIT=500*1024*1024;

export function tools({api,active,perform,remember,stored,error,compose,questionView,redirect,selectionChanged,pictures}){
  const shell=el("dialog",{id:"tool-sheet",className:"workspace"});
  shell.setAttribute("aria-labelledby","tool-title");
  const content=el("div",{id:"tool-content"}),message=el("p",{role:"status",id:"tool-status"});
  const dismiss=button("完成",()=>shell.close(),"tool-dismiss","desk-link");
  shell.append(el("div",{className:"tool-head"},el("div",{},el("h2",{id:"tool-title"}),el("span",{id:"tool-peer"})),dismiss),message,content);
  document.body.append(shell);
  const bar=el("div",{id:"desk-tools"});
  const files=button("文件",()=>openFiles(),"desk-files");
  const terminal=button("终端",()=>openPad(),"desk-terminal");
  const questions=button("待回答",()=>chooseQuestion(),"desk-questions");
  const close=button("关闭 CLI",()=>confirmClose(),"desk-close");
  const interrupt=button("停止本轮",()=>confirmClose(true),"desk-interrupt");
  const selected=el("div",{id:"desk-attached",hidden:true});
  const alert=button("",()=>notice(),"desk-alert");
  const latest=$("desk-latest");
  latest.textContent="↓ 最新";
  latest.setAttribute("aria-label","跳到最新记录");
  bar.append(files,terminal,questions,interrupt,close);
  $("desk-back").parentElement.append(alert);
  $("desk-bottom").prepend(bar,selected);
  const steer=button("立即插话",()=>compose("steer"),"desk-steer","solid");
  const change=button("中断续发",()=>confirmRedirect(),"desk-redirect");
  const actions=el("div",{className:"desk-actions"});
  const send=$("desk-send");
  send.before(actions);actions.append(steer,change,send);

  let session=null,frozen=true,kind="",generation=0,clean=null,batch=null,uploading=false;
  let checkQuestion=null;
  // Edits are scoped to a window, group and original question number. Keep
  // them in memory through a turn change, never in a URL or a receipt.
  const edits=new Map();
  function pruneEdits(s){
    for(const [id,e] of edits){
      if(e.key!==s.key)continue;
      if(e.version!==s.version || (e.prompt ? !s.prompts?.some(p=>p.id===e.prompt) :
        s.open_questions!=null&&!s.open_questions[e.group]?.includes(e.slot)))edits.delete(id);
    }
  }
  const isCurrent=(s,g)=>g===generation && shell.open && active(s);
  function tell(msg,bad=false){
    message.textContent=msg;
    message.classList.toggle("tool-bad",bad);
  }
  function clear(){
    ++generation;
    if(clean)clean();
    checkQuestion=null;clean=null;kind="";content.replaceChildren();tell("");
    $("tool-title").textContent=$("tool-peer").textContent="";
    shell.className="workspace";
  }
  shell.addEventListener("close",()=>{if(!shell.open)clear();});
  shell.addEventListener("cancel",e=>{if(uploading)e.preventDefault();});
  function show(name,heading,s){
    clear();kind=name;
    dismiss.textContent=["questions","pending"].includes(name)?"取消":"完成";
    $("tool-title").textContent=heading;
    $("tool-peer").textContent=caption(s);
    shell.classList.add("tool-"+name);
    if(!shell.open)shell.showModal();
    shell.scrollTop=0;
    return generation;
  }
  function reset(){
    if(shell.open)shell.close();
    clear();uploading=false;dismiss.disabled=false;
    session=null;batch=null;alert.hidden=bar.hidden=selected.hidden=true;
    selected.replaceChildren();
  }
  const scope=(s)=>"batch-"+s.key;
  function attach(s,b){
    if(!s || !active(s))return;
    batch=b;remember(scope(s),b);
    selectionChanged();
  }
  function renderBatch(){
    selected.replaceChildren();
    selected.hidden=!batch;
    if(batch)selected.append(el("span",{textContent:batch.count+" 个文件 · "+(session.can_send?"随下一条消息发送":"打开终端可带入路径")}),
                button("移除",()=>attach(session,null),"","desk-link"));
  }

  function draw(s,disabled,historical=false){
    if(!s){
      if(session || shell.open)reset();
      bar.hidden=alert.hidden=selected.hidden=steer.hidden=change.hidden=true;
      return;
    }
    const first=session?.key!==s.key || session?.version!==s.version;
    session=s;frozen=disabled;
    if(!historical)pruneEdits(s);
    if(shell.open && checkQuestion && !checkQuestion(s)){
      shell.close();
      error("问题或发送方式已更新，重新打开待答题可接着填。");
    }
    if(first){
      const saved=stored(scope(s));
      batch=saved && saved.version===s.version && validBundle(saved.bundle)?saved:null;
    }
    files.hidden=!s.can_files && !(s.job_id&&!s.primary) && !s.pictures?.length && !s.shared_files?.length;
    terminal.hidden=!s.can_terminal;
    const count=s.prompts?.reduce((n,p)=>n+p.questions.length,0)||s.pending_question_count||0;
    terminal.textContent=s.agent==="codex"&&!count&&!s.open_questions?"终端 · 答题":"终端";
    questions.hidden=!count||historical||(!s.can_send&&!s.can_terminal&&!s.prompts?.length);
    questions.textContent="待答 "+count;
    interrupt.hidden=!s.can_interrupt || historical;
    close.hidden=!s.can_close || historical;
    close.textContent=s.closing?"关闭中":"关闭 CLI";
    steer.hidden=!s.can_steer || historical;
    change.hidden=!s.can_redirect || historical;
    for(const b of [terminal,files,questions,close,interrupt,steer,change])b.disabled=disabled;
    if(s.closing)close.disabled=true;
    bar.hidden=[files,terminal,questions,close,interrupt].every(b=>b.hidden);
    // Keep the jump control out of the text, including read-only histories.
    if(bar.hidden && latest.parentNode===bar)$("desk-bottom").before(latest);
    if(!bar.hidden && latest.parentNode!==bar)bar.insertBefore(latest,close);
    actions.classList.toggle("with-alternate",!steer.hidden || !change.hidden);
    const note=s.last_notice;
    alert.hidden=!note || !note.id || stored("read-"+s.key)===note.id || historical ||
      !!s.reply_states?.[note.id] || !!(note.question&&s.open_questions!=null&&!s.open_questions[note.id]?.length);
    const when=note?.time?new Date(note.time*1000):null;
    const clock=when?.toLocaleString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false,
      ...(when.toDateString()===new Date().toDateString()?{}:{month:"numeric",day:"numeric"})});
    alert.textContent=alert.hidden?"":[clock,note.question?"提问":"提醒",plain(note.text.slice(0,300)).replace(/\s+/g," ").slice(0,100)].filter(Boolean).join(" · ");
    renderBatch();
  }

  function notice(){
    const s=session,n=s?.last_notice;
    if(!n)return;
    const item=[...$("desk-events").querySelectorAll("[data-event]")].find(x=>x.dataset.event===n.id);
    remember("read-"+s.key,n.id);alert.hidden=true;
    if(item){
      item.scrollIntoView({block:"center"});
      item.classList.add("notice-focus");
      setTimeout(()=>item.classList.remove("notice-focus"),2000);
    }else if(s.notice_count){
      $("desk-mode").querySelector('[data-mode="notice"]').click();
    }else{
      show("notice","Codex 提醒",s);
      content.append(el("div",{className:"desk-body"},markdown(n.text)));
      if(n.time)content.append(hint(new Date(n.time*1000).toLocaleString("zh-CN")));
      if(s.can_terminal)content.append(button("打开原终端",()=>openPad(),"","solid"));
    }
  }
  function result(item,data){
    if(!item.target||!item.version||data.key!==item.target)return;
    if(["steered","queued","redirecting","submitted","accepted","answered"].includes(data.status)){
      for(const [id,e] of edits){
        if(e.key!==item.target||e.version!==item.version)continue;
        if((item.question&&e.prompt===item.question) ||
          (item.reply_to&&item.reply_to===e.token&&(!item.reply_slots||item.reply_slots.includes(e.slot))))
          edits.delete(id);
      }
    }
    const shown=session?.key===item.target && session.version===item.version && active(session);
    const key=scope({key:item.target});
    const previous=shown?batch:stored(key);
    const update=value=>shown?attach(session,value):remember(key,value);
    if(data.status==="stored" && validBundle(data.bundle)){
      update({bundle:data.bundle,count:data.count,version:item.version});
    }
    if(item.bundle && item.bundle===previous?.bundle && previous.version===item.version &&
       ["steered","queued","redirecting","submitted","accepted"].includes(data.status))update(null);
  }

  function confirmation(s,heading,explain,label,action){
    if(!s || frozen || !active(s))return;
    const g=show("confirm",heading,s);
    const go=button(label,async()=>{
      if(frozen || !isCurrent(s,g))return;
      go.disabled=true;
      try{
        const ok=await action();
        if(isCurrent(s,g) && ok)shell.close();
      }catch(e){if(isCurrent(s,g))tell(e.message,true);}
      finally{go.disabled=false;}
    },"tool-confirm","tool-danger");
    content.append(el("p",{textContent:s.title,className:"tool-strong"}),hint(explain),
      el("div",{className:"tool-buttons"},button("取消",()=>shell.close()),go));
  }
  function confirmClose(onlyTurn=false){
    const s=session;
    const text=onlyTurn?"只中断当前这一轮。原会话和电脑窗口保留。":
      s.job_id?"停止这个任务并关闭它的显示窗口。保留历史、排队消息和已经写出的文件。":
      "结束这个 CLI 进程。未保存的输入和正在执行的步骤可能丢失。其他终端和项目保持运行。";
    confirmation(s,onlyTurn?"停止当前一轮？":"关闭这个 CLI？",text,onlyTurn?"停止本轮":"确认关闭",async()=>{
      return perform(s,onlyTurn?"interrupt":"close",{confirm:onlyTurn?s.interrupt_token:s.close_token});
    });
  }
  function confirmRedirect(){
    const s=session;
    if(!$("desk-text").value.trim()&&!batch){$("desk-text").focus();return;}
    confirmation(s,"中断后继续？","当前步骤会停止。已有改动会保留，接着在原会话发送这条消息。","中断续发",async()=>{
      if(s.turn_token!==session?.turn_token)throw new Error("轮次已变化，请重新核对。");
      shell.close();await redirect();return true;
    });
  }

  function chooseQuestion(){
    const s=session;
    if(!s||frozen||!active(s))return;
    if(s.prompts?.length)return openQuestions();
    const ids=Object.keys(s.open_questions||{}).reverse();
    if(!ids.length)return;
    const g=show("pending","待回答的问题",s);
    checkQuestion=now=>!now.prompts?.length&&JSON.stringify(now.open_questions)===JSON.stringify(s.open_questions);
    const select=async id=>{
      if(!isCurrent(s,g)||frozen)return;
      try{
        let data=session,item=data.items.find(it=>it.id===id);
        if(!item){
          const cursor=/^(\d+)\.(\d+)$/.exec(id);
          if(!cursor&&!s.job_id)throw new Error("请在「提醒」查看这条提问。");
          tell("正在读取原题…");
          let before=cursor?cursor[1]+"."+(Number(cursor[2])+1):"";
          do{
            data=await api("pc/"+s.key+"?mode=notice"+(before?"&before="+encodeURIComponent(before):""));
            if(!isCurrent(s,g))return;
            if(data.version!==s.version||data.key!==s.key||data.turn!==s.turn)throw new Error("会话已变化，请重新打开。");
            item=data.items.find(it=>it.id===id);
            if(item||cursor||before===data.before)break;
            before=data.before;
          }while(before);
        }
        if(!item?.questions?.length||!data.open_questions?.[id]?.length)throw new Error("问题已更新，请返回核对。");
        openQuestions(questionView(item,data));
      }catch(e){if(isCurrent(s,g))tell(e.message,true);}
    };
    if(ids.length===1)return select(ids[0]);
    for(const id of ids){
      const n=s.open_questions[id].length;
      const label=(s.question_titles?.[id]||"查看原题")+(n>1?" （"+n+" 题）":"");
      content.append(button(label,()=>select(id),"","question-entry"));
    }
  }
  function questionAction(item,historical){
    if(historical||!session||!item.notice||!item.questions?.length)return null;
    if(!["open","partial","record"].includes(item.question_state))return null;
    const open=fn=>()=>{
      if(frozen||!session||!active(session))return;
      if(session.last_notice?.id===item.id){remember("read-"+session.key,item.id);alert.hidden=true;}
      fn();
    };
    if(!session.can_send&&!session.can_terminal || session.prompts?.length)return null;
    return button(item.question_state==="partial"?"回答剩余 "+item.remaining.length+" 题":"填写回复",
      open(()=>openQuestions(item)),"","tool-chip reply-notice");
  }
  function openQuestions(note=null){
    const s=session,prompt=note?{questions:note.remaining.map(i=>{
      const q=note.questions[i];
      return {question:q.title,options:(q.options||[]).map(label=>({label})),isOther:true,number:i+1};
    })}:s?.prompts?.[0];
    if(!prompt||frozen||!active(s))return;
    const direct=!!s.can_steer;
    const split=!!(note?.reply_token&&s.reply_parts&&s.can_send&&prompt.questions.length>1);
    const valid=now=>note?(!now.prompts?.length && !now.reply_states?.[note.id] &&
      !!now.can_send===!!s.can_send && !!now.can_steer===direct && (!direct||now.turn_token===s.turn_token) &&
      (now.open_questions==null || JSON.stringify(now.open_questions[note.id])===JSON.stringify(note.remaining)) &&
      (!now.reply_tokens||now.reply_tokens[note.id]===note.reply_token)):
      now.prompts?.[0]?.id===prompt.id;
    if(!valid(s)){
      if(shell.open)shell.close();
      return error("问题已更新，请重新打开。");
    }
    const g=show("questions",note?"回复提问":"回答 Codex",s);
    checkQuestion=valid;
    if(note?.question_turn)content.append(hint("第 "+note.question_turn+" 轮的未答问题，将回复到同一会话。"));
    if(note)content.append(hint(!s.can_send?"可在这里选答案，再带到终端核对。不会自动按键。":
      direct?"提交后直接插话到当前这一轮。草稿和附件会保留。":
      s.native?"提交到原窗口，保留当前草稿和附件。":"回答会发到原会话的队列，草稿和附件会保留。"));
    if(split)content.append(hint("可以分次回答，留空的题会继续提醒。"));
    const count=split&&el("span",{id:"question-count",role:"status"});
    const getters=[],preview=note&&s.native&&s.can_send?el("p",{id:"question-preview",className:"tool-hint",hidden:true}):null;
    let previewValue="";
    function formText(answers,markers=[]){
      const full=prompt.questions.flatMap((q,i)=>answers[i]?[q.question+" "+answers[i]]:[]);
      const original=full.join(s.native?"  ":"\n");
      if(!preview||!inputIssue(session,original)){
        prompt.questions.forEach((q,i)=>{if(answers[i])markers.push(q.question);});
        return original;
      }
      const line=v=>v.replace(/[\r\n\t\u2028\u2029]+/gu," ");
      // An original window accepts a single line. Keep the answer verbatim
      // apart from the line breaks, and preview any substitution before sending.
      prompt.questions.forEach((q,i)=>{if(answers[i])markers.push("第"+q.number+"题");});
      return prompt.questions.flatMap((q,i)=>answers[i]?["第"+q.number+"题 "+line(answers[i])]:[]).join("  ");
    }
    function showPreview(){
      const answers=getters.map(fn=>fn());
      if(count)count.textContent="已填 "+answers.filter(Boolean).length+" / "+answers.length+" 题";
      if(!preview)return;
      preview.hidden=split?!answers.some(Boolean):answers.some(x=>!x);
      if(preview.hidden)return;
      const value=previewValue=formText(answers);
      preview.textContent="原窗口将收到「"+value+"」"+(inputIssue(session,value)?"。可改用简短的文字或填写选项编号。":"");
    }
    prompt.questions.forEach((q,i)=>{
      const slot=note?note.remaining[i]:i;
      const editKey=JSON.stringify([s.key,s.version,note?.id,prompt.id,slot,q.question]);
      const saved=edits.get(editKey);
      const group=el("fieldset",{},el("legend",{textContent:q.header||"问题 "+(q.number||i+1)}),
                             el("p",{className:"tool-strong",textContent:q.question}));
      const options=q.options||[];
      const radios=options.map(opt=>{
        const radio=el("input",{type:"radio",name:"answer-"+i,value:opt.label});
        group.append(el("label",{className:"question-option"},radio,
          el("span",{},el("strong",{textContent:opt.label}),opt.description&&hint(opt.description))));
        return radio;
      });
      let other,skipped=!!(split&&saved?.skipped);
      if(q.isOther || !radios.length){
        other=el("textarea",{id:"tool-answer-"+i,rows:2,maxLength:4096,placeholder:radios.length?"或直接输入回答":"输入你的回答"});
        other.value=saved?.text||"";
        other.oninput=()=>{skipped=false;uncheck();update();};
        group.append(other);
      }
      const uncheck=()=>radios.forEach(r=>r.checked=false);
      const choice=()=>radios.find(x=>x.checked)?.value;
      const value=()=>choice()||other?.value.trim()||"";
      const read=()=>skipped?"":value();
      const useText=button("改用文字",()=>{skipped=false;uncheck();update();other.focus();},"","desk-link use-text");
      const skip=button("本次不答",()=>{skipped=!skipped;update();},"","desk-link skip-question");
      const legend=group.firstChild,label=legend.textContent;
      const update=(save=true)=>{
        useText.hidden=!(choice()&&other?.value.trim());
        skip.hidden=!split||!value();
        skip.textContent=skipped?"恢复作答":"本次不答";
        group.classList.toggle("skipped",skipped);
        legend.textContent=label+(skipped?" · 本次跳过":"");
        if(!save||!isCurrent(s,g))return;
        if(!value())edits.delete(editKey);
        else{
          edits.set(editKey,{key:s.key,version:s.version,group:note?.id,prompt:prompt.id,token:note?.reply_token,
            slot,choice:choice(),text:other?.value,skipped});
          if(edits.size>64)edits.delete(edits.keys().next().value);
        }
        showPreview();
      };
      for(const r of radios){
        r.checked=r.value===saved?.choice;
        r.onchange=()=>{skipped=false;update();};
      }
      if(saved)saved.token=note?.reply_token;
      getters.push(read);
      if(other)group.append(el("div",{className:"question-edit"},useText,split&&skip));
      update(false);
      content.append(group);
    });
    showPreview();
    const respond=async draft=>{
      if(frozen || !isCurrent(s,g) || !valid(session))return;
      const answers=getters.map(fn=>fn());
      if(!split&&answers.some(x=>!x))return tell("请回答每一个问题。",true);
      if(!answers.some(Boolean))return tell("请至少回答一道题。",true);
      const reply_slots=split&&answers.some(x=>!x)?note.remaining.filter((_,i)=>answers[i]):undefined;
      const markers=[],reply=note?formText(answers,markers):"";
      const prior=stored("draft-"+s.key);
      const bound=prior?.version===s.version&&prior.reply_to;
      if(note&&draft){
        if(!s.can_send && session.can_terminal){
          if(reply.length>1500)return tell("答案太长，请缩短后再带入终端。",true);
          return openPad(reply.replace(/[\r\n]+/g," "));
        }
        const field=$("desk-text");
        if(!session?.can_send || session.prompts?.length || field.readOnly || $("desk-form").hidden)
          return tell("会话状态已变化，请返回查看当前的提问。",true);
        if(bound)return tell("草稿里已有一份回答。请先发送或取消关联，也可直接提交另一题。",true);
        const combined=[field.value,reply].filter(Boolean).join(s.native?"  ":"\n");
        const issue=inputIssue(session,combined);
        if(issue)return tell(issue+" 也可直接提交回答，保留原草稿。",true);
        if(field.maxLength>0&&combined.length>field.maxLength)return tell("加上原草稿后内容太长，请先缩短。",true);
        field.value=combined;
        field.dispatchEvent(new Event("input",{bubbles:true}));
        if(note.reply_token){
          remember("draft-"+s.key,{version:s.version,text:combined,reply_to:note.reply_token,reply_slots,formText:reply,markers});
          selectionChanged();
        }
        shell.close();field.focus();
        error("已填入消息，尚未发送。",true);
        return;
      }
      if(note){
        if(bound&&bound===note.reply_token&&(!prior.text.includes(prior.formText)||
           JSON.stringify(prior.reply_slots)!==JSON.stringify(reply_slots)))
          return tell("消息里已编辑这组回答。请先发送草稿或取消关联。",true);
        if(!session.can_send || direct!==!!session.can_steer || (direct&&session.turn_token!==s.turn_token))
          return tell("发送方式或当前轮次已变更，请重新打开问题。",true);
        if(preview&&previewValue!==reply){
          showPreview();return tell("请核对原窗口将收到的单行消息，再提交。",true);
        }
        const reason=inputIssue(session,reply);
        if(reason)return tell(reason,true);
      }
      submit.disabled=true;
      try{
        const out=note?await perform(session,"reply",{text:reply,action:direct?"steer":"send",
          turn_token:direct?s.turn_token:undefined,reply_to:note.reply_token,reply_slots},note.reply_token?undefined:note.id):
          await perform(s,"answer",{question:prompt.id,answers});
        if(!isCurrent(s,g))return;
        if(["steered","accepted","submitted","queued","answered","blocked","draft"].includes(out?.status))shell.close();
        else tell("未确认提交。请先核对原会话和回执，避免重复发送。",true);
      }catch(e){if(isCurrent(s,g))tell(e.message,true);}
      finally{submit.disabled=false;}
    };
    const submit=button(note&&!direct&&!s.native?"排队发送":"提交回答",()=>respond(false),note?"question-send":"question-submit","solid");
    const fill=note&&button(s.can_send?"填入消息":"带入终端",()=>respond(true),"question-draft","tool-chip");
    if(preview)content.append(preview);
    content.append(el("div",{className:"tool-buttons question-actions"},count,fill,(!note||s.can_send)&&submit));
  }

  function download(s,file,managed=false){
    const path=managed?file.name.split("/").map(encodeURIComponent).join("/"):encodeURIComponent(file.id);
    const base=managed?"api/jobs/"+s.job_id:"api/pc/"+s.key;
    const url=base+(file.picture?"/pictures/":"/files/")+path;
    const photo=managed?file.view==="image":file.image;
    const preview=managed?base+"/preview/"+path:url;
    const info={name:file.name.split("/").pop(),size:file.size,url,preview,
      view:managed?file.view:photo?"image":null};
    const icon=photo?el("img",{src:preview+"?thumb=1",alt:"",loading:"lazy"}):
      el("span",{className:"file-ext",textContent:(file.name.split(".").pop()||"FILE").slice(0,4).toUpperCase()});
    const label=el("span",{},el("strong",{textContent:file.name}),el("small",{textContent:size(file.size)}));
    const open=info.view?el("button",{type:"button",className:"file-open",ariaLabel:"预览 "+file.name,
      onclick:()=>view(info)},icon,label):el("div",{className:"file-open"},icon,label);
    return el("div",{className:"tool-file"},open,saveAction(info,"desk-link file-save","保存"));
  }
  function openFiles(){
    const s=session;
    if(!s || frozen)return;
    const g=show("files","会话文件",s);
    const here=()=>isCurrent(s,g);
    let picked=[],temp=[];
    const drop=()=>{temp.forEach(x=>URL.revokeObjectURL(x));temp=[];};
    clean=drop;
    const list=el("div",{className:"file-list"});
    const storedFiles=el("div"),receipt=el("div");
    let history=s.shared_files||[];
    const render=()=>{
      storedFiles.replaceChildren();
      const packs=new Map();
      for(const file of history){
        if(!packs.has(file.bundle))packs.set(file.bundle,[]);
        packs.get(file.bundle).push(file);
      }
      if(packs.size)storedFiles.append(title("已传到电脑"));
      for(const [id,items] of packs){
        const box=el("div",{className:"file-group"},...items.map(file=>download(s,file)));
        if(validBundle(id)){
          const ref=".wb-inbox/"+id;
          const copy=chip("复制路径",async()=>{
            try{await navigator.clipboard.writeText(ref);if(here())tell("已复制 "+ref);}
            catch{if(here())tell("长按下方路径复制。");}
          });
          box.append(el("code",{textContent:ref}),el("div",{className:"tool-buttons"},copy,
            (s.can_send||s.can_terminal)&&chip(s.can_send?"随消息发送":"带到终端",()=>{
              attach(s,{bundle:id,count:items.length,version:s.version});
              if(s.can_send)shell.close();else openPad();
            })));
        }
        storedFiles.append(box);
      }
    };
    if(s.can_files){
      const pick=el("input",{id:"file-pick",type:"file",multiple:true,hidden:true});
      const choose=button("＋  选择照片或文件",()=>pick.click(),"file-select");
      const store=button("传到此会话",async()=>{
        if(frozen || uploading || !here() || !picked.length)return;
        const files=picked.slice();
        uploading=dismiss.disabled=choose.disabled=store.disabled=true;
        list.querySelectorAll("button").forEach(b=>b.disabled=true);
        try{
          const attachments=[];
          for(const file of files){
            if(!here())return;
            tell("正在上传 "+(attachments.length+1)+" / "+files.length+" · "+file.name);
            const uploaded=await api("uploads?name="+encodeURIComponent(file.name),file);
            if(!uploaded?.id)throw new Error("电脑未确认文件，未发送到任务。");
            attachments.push(uploaded.id);
          }
          if(!here())return;
          const out=await perform(s,"files",{attachments});
          if(!here() || !out || out.status!=="stored")return;
          picked=[];drawFiles();
          tell("已存到电脑 · "+out.count+" 个文件");
          receipt.replaceChildren(hint(s.can_send?"附件已选中，关闭后发消息或立即插话即可通知 AI。":
            s.can_terminal?"打开终端带入文件路径，核对后按回车。":"文件已保存。该窗口没有消息通道，需要在电脑上告诉 AI 文件路径。"),
            el("code",{textContent:out.reference}));
          const fresh=await api("pc/"+s.key);
          if(here() && fresh.version===s.version){
            history=fresh.shared_files||[];render();
          }
        }catch(e){if(here())tell(e.message,true);}
        finally{
          if(here()){
            uploading=dismiss.disabled=choose.disabled=false;
            drawFiles();
          }
        }
      },"file-store","solid");
      function drawFiles(){
        drop();list.replaceChildren();
        picked.forEach((file,i)=>{
          let preview;
          if(/^image\/(jpeg|png|gif|webp)$/i.test(file.type)){
            const url=URL.createObjectURL(file);temp.push(url);
            preview=el("img",{src:url,alt:"已选图片"});
          }
          list.append(el("div",{className:"tool-file"},preview||el("span",{textContent:"文件"}),
            el("div",{},el("strong",{textContent:file.name}),hint(size(file.size))),chip("移除",()=>{picked.splice(i,1);drawFiles();})));
        });
        store.hidden=!picked.length;store.disabled=uploading;
        store.textContent="传到此会话"+(picked.length?" · "+picked.length:"");
      }
      pick.onchange=()=>{
        const files=[...pick.files];pick.value="";
        if(!here()||uploading)return;
        if(picked.length+files.length>20 || files.some(x=>x.size>LIMIT || !x.size))
          return tell("一次最多 20 个文件，每个文件需大于 0 B 且不超过 500 MB。",true);
        picked.push(...files);tell("");drawFiles();
      };
      content.append(pick,choose,hint("先存入当前项目，再选择是否通知 AI。"),list,store,receipt);
      drawFiles();
    }
    const output=el("div");
    const photos=pictures();
    if(photos.length)content.append(title("对话中的图片"),...photos.map(f=>download(s,f)));
    content.append(output,storedFiles);
    render();
    if(s.job_id&&!s.primary)api("jobs/"+s.job_id).then(job=>{
      if(here())output.replaceChildren(title("任务产出"),...(job.files?.length?job.files.map(f=>download(s,f,true)):[hint("暂时没有输出文件。")]));
    }).catch(()=>{if(here())output.replaceChildren(hint("暂时读不到任务产出。"));});
  }

  function openPad(prepared=""){
    const s=session;
    if(!s?.can_terminal || frozen)return;
    const g=show("pad","原终端",s);
    const here=()=>isCurrent(s,g);
    let frame=null,sending=false,serial=0,timer=0,previous="",paused=false,follow=null;
    const screen=el("div",{id:"pad-screen",tabIndex:0});
    screen.setAttribute("aria-label","电脑当前终端画面");
    const status=el("span",{id:"pad-state",textContent:"正在读取…"});
    const wrap=button("换行",()=>{screen.classList.toggle("wrap");wrap.textContent=screen.classList.contains("wrap")?"原宽":"换行";},"","desk-link");
    screen.classList.add("wrap");wrap.textContent="原宽";
    const pause=button("暂停刷新",()=>{
      paused=!paused;pause.textContent=paused?"继续刷新":"暂停刷新";
      if(!paused)sync();else if(!follow){clearTimeout(timer);status.textContent="已暂停刷新";}
    },"","desk-link");
    const refresh=button("刷新",()=>sync(true),"","desk-link");
    const field=el("input",{id:"pad-text",type:"text",placeholder:"输入到当前终端，回车另按",maxLength:1500,autocomplete:"off",spellcheck:false});
    if(prepared){field.value=prepared;tell("答案已带入，请核对终端画面。尚未输入或提交。");}
    field.setAttribute("autocapitalize","off");
    field.setAttribute("aria-label","原终端输入");
    const keys=[];
    function key(text,code,id=""){
      const node=button(text,()=>press(code),id);
      node.dataset.padKey=code;
      keys.push(node);return node;
    }
    const answer=key("打开待答问题  ⇧ ←","shift_left","pad-answer");
    const prompt=key("回到输入框  ⇧ →","shift_right","pad-prompt");
    const now=key("立即发送排队消息","claude_send_now","pad-now");
    let requested=false;
    answer.hidden=prompt.hidden=now.hidden=true;
    const type=key("输入","type","pad-type");
    const nav=el("div",{className:"pad-keys"},
         key("Esc","escape"),key("↑","up"),key("Tab","tab"),key("回车 ↵","enter"),
         key("←","left"),key("↓","down"),key("→","right"),key("空格","space"));
    const more=el("details",{className:"pad-extra"},el("summary",{textContent:"更多快捷键"}),
      el("div",{className:"pad-keys"},
        ...[["⇧ Tab","shift_tab"],["⇧ ←","shift_left"],["⇧ →","shift_right"],["⇧ ↵","shift_enter"],
           ["退格","backspace"],["删除","delete"],["Home","home"],["End","end"],["PgUp","page_up"],["PgDn","page_down"],
           ...Array.from("acdeghijklnoprtuwxy",k=>["Ctrl "+k.toUpperCase(),"ctrl_"+k])].map(([label,k])=>key(label,k))));
    const fill=button("带入刚传的文件",()=>{
      if(batch)field.value=(field.value.trim()||"请查看我传的文件")+" .wb-inbox/"+batch.bundle+"/";
      enable();field.focus();
    },"pad-attach","desk-link");
    fill.hidden=!batch;
    content.append(el("div",{className:"pad-top"},status,wrap,pause,refresh),screen,answer,prompt,now,nav,
       el("div",{className:"pad-write"},field,type),fill,more,
       hint(s.agent==="codex"?"这里显示当前画面。之前的问题请回「提醒」查看。只有终端提供选项时，用方向键选择，回车确认。":
                               "所有按键只发给当前 CLI。文字输入后请查看回显，再按回车提交。"));
    const enable=()=>{
      for(const btn of keys)btn.disabled=sending||frozen||!frame||frame.pending||(btn===type&&!field.value)
        ||(btn===now&&(!!field.value||requested));
      field.readOnly=sending;
    };
    field.oninput=enable;
    field.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing){e.preventDefault();if(!type.disabled)press("type");}};
    function paint(data){
      const sig=JSON.stringify([data.rows,data.highlights,data.cursor]);
      if(previous===sig)return;
      const reveal=data.answering&&(!previous||follow?.kind==="question");
      const bottom=!previous||reveal||screen.scrollHeight-screen.clientHeight-screen.scrollTop<35;
      previous=sig;
      const rows=data.rows.slice();
      while(rows.length>data.cursor[1]+1&&!rows.at(-1)?.trim())rows.pop();
      const cut=rows.findIndex(x=>x.trim());
      let choice=null;
      const frag=document.createDocumentFragment();
      rows.forEach((row,i)=>{
        if(i<cut && i<data.cursor[1])return;
        const selected=data.highlights?.includes(i)||/^\s*[›❯▶▸]/.test(row);
        const line=el("div",{textContent:row||" ",className:(selected?"choice ":"")+(data.cursor[1]===i?"cursor":"")});
        if(reveal&&/^\s*[›❯▶▸]/.test(row))choice=line;
        frag.append(line);
      });
      screen.replaceChildren(frag);
      if(bottom)screen.scrollTop=screen.scrollHeight;
      if(reveal){
        // Keep the page still. Reveal only the terminal's active choice,
        // even if the phone was reading older output when it asked to open.
        screen.scrollLeft=0;
        if(choice){
          const item=choice.getBoundingClientRect(),box=screen.getBoundingClientRect();
          if(item.top<box.top||item.bottom>box.bottom)
            screen.scrollTop+=item.top-box.top-Math.max(0,(box.height-item.height)/2);
        }
      }
    }
    function echoes(data,text){
      // Count new occurrences near the cursor, not matches in chat history.
      const y=data.cursor[1],span=Math.ceil(2*text.length/data.columns);
      return data.rows.slice(Math.max(0,y-span),y+1).join("").replace(/\s/g,"").split(text).length-1;
    }
    function plan(){
      clearTimeout(timer);
      if(here()&&!sending&&!document.hidden){
        if(follow)timer=setTimeout(sync,280);
        else if(!paused)timer=setTimeout(sync,frame?1000:2400);
      }
    }
    async function sync(manual=false){
      if(!here()||sending||document.hidden)return;
      const request=++serial;
      clearTimeout(timer);
      try{
        const data=await api("pc/"+s.key+"/screen");
        if(!here()||request!==serial)return;
        if(data.version!==s.version || !Array.isArray(data.rows) || !data.frame)throw new Error("目标已变化，请重新打开会话。");
        frame=data;paint(data);
        answer.hidden=s.agent!=="codex"||!data.question||!!data.answering;
        prompt.hidden=s.agent!=="codex"||!data.can_return_to_prompt;
        if(manual===true||(!data.pending&&!data.can_send_queued))requested=false;
        now.hidden=s.agent!=="claude"||!data.can_send_queued||requested;
        answer.classList.toggle("highlight",!answer.hidden);
        // Bounded reads only. Never replay a key, even if the first redraw
        // is incomplete or the user paused periodic refresh.
        if(follow){
          const reading=follow.kind==="question";
          // A key can be consumed before the TUI repaints. Keep keys usable
          // between reads, but collect more than the first, possibly stale frame.
          const fastKey=follow.kind==="key";
          const shown=!data.pending&&(reading
            ? data.answer_ready
            : fastKey ? ++follow.reads>=3
            : echoes(data,follow.echo)>follow.before&&(follow.echo.length>3||++follow.reads>=2));
          if(shown)follow=null;
          else if(performance.now()>=follow.until){
            if(reading&&!data.answering)tell("已按 ⇧ ←，还没看到题目。请刷新并核对终端。");
            if(follow.kind==="echo")tell("已输入，暂未看到完整回显。请刷新核对，避免重复输入。");
            follow=null;
          }else if(!fastKey)frame=null;
        }
        status.textContent=follow?(follow.kind==="question"?"正在打开问题…":"等待回显…"):
          data.pending?"暂不可输入，请刷新":data.answering?"正在答题":paused?"已暂停刷新":data.question?"有待答问题":"已连接";
        if(message.dataset.network==="1"){tell("");delete message.dataset.network;}
      }catch(e){
        if(!here()||request!==serial)return;
        frame=null;follow=null;previous="";screen.replaceChildren();answer.hidden=prompt.hidden=now.hidden=true;
        status.textContent="未连接";tell(e.message,true);message.dataset.network="1";
      }finally{
        if(here()&&request===serial){enable();plan();}
      }
    }
    async function press(code){
      if(!here()||!frame||frozen||frame.pending||sending)return;
      if(code==="ctrl_c"&&!confirm("向 "+caption(s)+" 发送 Ctrl+C？这可能停止任务或退出 CLI。"))return;
      if(code==="claude_send_now"&&(s.agent!=="claude"||!frame.can_send_queued||requested||field.value||
        !confirm(caption(s)+" 将立即处理已排队的消息，可能打断当前工作。继续吗？")))return;
      const text=code==="type"?field.value:"";
      if(code==="type"&&!text)return;
      const token=frame.frame,opening=code==="shift_left"&&frame.question&&s.agent==="codex";
      const echo=text.replace(/\s/g,""),before=echo?echoes(frame,echo):0;
      ++serial;follow=null;sending=true;clearTimeout(timer);enable();tell("");
      try{
        const out=await perform(s,"key",{key:code,frame:token,...(text?{text}:{})});
        if(!here())return;
        if(code==="enter"&&out?.status==="pressed")tell("已按回车，请核对终端。");
        if(out?.status==="typed"){
          field.value="";tell("已输入。请检查回显，再按回车。");
          if(paused)follow={kind:echo?"echo":"key",echo,before,reads:0,until:performance.now()+2600};
          if(batch&&text.includes(batch.bundle)){attach(s,null);fill.hidden=true;}
        }else if(code==="claude_send_now"&&out?.status==="pressed"){
          requested=now.hidden=true;
          tell("已按立即发送快捷键。若还有排队消息，点「刷新」核对。");
          if(paused)follow={kind:"key",reads:0,until:performance.now()+2600};
        }else if(opening&&out?.status==="pressed"){
          follow={kind:"question",until:performance.now()+2600};
          status.textContent="正在打开问题…";
        }else if(paused&&out?.status==="pressed"){
          follow={kind:"key",reads:0,until:performance.now()+2600};
        }else if(!out)tell("按键未确认，请先核对终端。",true);
      }catch(e){
        if(here())tell(e.message+(text&&e.status===409?" 文字已保留。":""),true);
      }
      finally{
        if(here()){
          frame=null;sending=false;enable();
          timer=setTimeout(sync,110);
        }
      }
    }
    function visibility(){
      if(document.hidden){
        clearTimeout(timer);frame=null;follow=null;previous="";screen.replaceChildren();++serial;enable();
      }else if(here())sync();
    }
    clean=()=>{clearTimeout(timer);++serial;document.removeEventListener("visibilitychange",visibility);};
    document.addEventListener("visibilitychange",visibility);
    enable();sync();
  }
  reset();
  return {draw,reset,result,download,questionAction,forget:()=>edits.clear(),bundle:()=>batch?.bundle,open:()=>shell.open};
}
