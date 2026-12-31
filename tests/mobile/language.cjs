// Run with Node and Playwright installed. Network requests are fulfilled from fixtures only.
const fs = require("node:fs"), path = require("node:path"), assert = require("node:assert/strict");
const engine = process.env.WB_ENGINE || "webkit";
const playwright = require(process.env.WORKBENCH_PLAYWRIGHT || "playwright");
const dir = process.env.WB_STATIC || path.resolve(__dirname, "../../workbench/static");
const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
const prefix = html.includes('"/mobile/app.js"') ? "/mobile/" : "/";
const root = "https://test.invalid" + prefix;
const project = "双语项目", words = "打开待答问题 / Settings / 学习 / Send / 失败";
const key = "job-123456789abc";
const job = { id:key.slice(4), title:words, agent:"codex", project, state:"done", updated:Date.now()/1000-300, turns:[], files:[] };
const session = {key, agent:"codex", project, title:words, type:"job",job_id:job.id,version:"test",turns:1,turn:1,
  status:"running", can_terminal:true, can_files:true, can_send:true, active:true, related:[],
  items:[{id:"m",kind:"chat",who:"assistant",text:words}], pictures:[], shared_files:[]};
const special = { "api/projects":[{name:project}], "api/jobs":[job], "api/sessions":[],
  "api/teach":{running:true,port:8765,repos:[{name:project,id:"demo"}]},["api/jobs/"+job.id]:job,
  "api/pc":{projects:[],live:0,agents:["codex","claude"],interactive:["codex","claude"]}, ["api/pc/"+key]:session,
  "api/pc-status":{cpu:24,uptime:7400,memory:{total:17179869184,available:8589934592,percent:50},
    network:{kind:"有线网络",down:120000,up:11000},gpu:{percent:52,used:4000,total:8100,temperature:65},
    volumes:[{label:"系统盘",drive:"C:",percent:40,free:1200000000,total:2000000000}]} ,
  ["api/pc/"+key+"/screen"]:{version:"test",frame:"only-a-fixture",pending:false,cursor:[2,4],
    question:true,rows:[words,"• Queued follow-up inputs","? 1 question","  shift+← to answer","› Ask Codex to do anything"],columns:120}};
// The choice is also copied to Cache Storage for the service worker. WebKit reports
// "Context is stopped" if a page is left mid-write. The next page repairs the copy.
const saved = (p, tag) => p.waitForFunction(async tag => {
  const copy = await (await caches.open("workbench-preferences")).match("/.workbench-language");
  return Boolean(copy) && await copy.text() === tag;
}, tag);
async function test(browser) {
  const ctx=await browser.newContext({serviceWorkers:"block",locale:"en-US",viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  const errors=[],writes=[];
  let signedIn=false, loginCount=0;
  const pending=[];
  await ctx.route("**/*", async route=>{
    const req=route.request(),u=new URL(req.url()),name=u.pathname.replace(/^\/(?:mobile\/)?/,"");
    if(u.origin!=="https://test.invalid")return route.abort();
    if(!name)return route.fulfill({body:html,contentType:"text/html; charset=utf-8"});
    if(/^[\w.-]+\.(js|css|html|png|json|svg|txt)$/.test(name))return route.fulfill({path:path.join(dir,name)});
    if(name==="api/login")return ++loginCount===1
      ? route.fulfill({status:401,json:{detail:"That passcode is not right."}})
      : route.fulfill({status:502,body:"no connection"});
    if(name==="api/jobs/"+job.id+"/reply"&&req.method()==="POST") {
      return new Promise(resolve=>pending.push(async status=>{
        await route.fulfill({status,json:status===200?{}:{detail:"Previous task failed"}});
        resolve();
      }));
    }
    if(name==="api/uploads")return u.searchParams.get("name")==="long.txt"
      ? route.fulfill({status:413,json:{detail:"That file is too big (over 10 MB)."}})
      : route.fulfill({json:{id:"mock-"+u.searchParams.get("name"),size:5}});
    if(name==="api/jobs/different")return route.fulfill({json:{...job,id:"different",text:"other"}});
    if(name==="api/teach"&&req.method()==="POST")return route.fulfill({status:409,json:{detail:"项目保护 · 同一项目已有电脑会话 Codex #test01。为避免同时改文件，未启动新任务。请回到原会话，或先关闭它。"}});
    if(req.method()!=="GET"&&!/\/options$/.test(name))writes.push(name);
    if(!signedIn&&name==="api/projects")return route.fulfill({status:401,json:{detail:"Login required"}});
    return route.fulfill({json:special[name]??{}});
  });
  const p=await ctx.newPage();
  p.setDefaultTimeout(7500);
  p.on("pageerror",err=>errors.push(String(err)));
  const q=s=>p.locator(s),show=s=>q(s).first().waitFor({state:"visible"});
  const lang=async (where,tag)=>{
    await q(where+' [data-language="'+tag+'"]').click();
    await p.waitForFunction(tag=>document.documentElement.lang===tag,tag);
    assert.equal(await q(where+' [data-language="'+tag+'"]').getAttribute("aria-pressed"),"true");
    await saved(p,tag);
  };
  const capture=async name=>{if(process.env.WB_QA_OUT)await p.screenshot({path:path.join(process.env.WB_QA_OUT,name+".png")})};
  const clean=async (sel,allowed=[])=>{
    const s=await q(sel).innerText();
    assert(!/\p{Script=Han}/u.test(allowed.reduce((v,w)=>v.replaceAll(w,""),s)),s);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"page too wide on "+sel);
  };
  try {
    await p.goto(root+"#/");await show("#login-form");
    assert.equal(await q("html").getAttribute("lang"),"en");
    await clean("#login",["中文"]);await capture("login");
    await q("#passcode").fill("test draft");await q("#login-form button").click();
    await q("#login-form .error").filter({hasText:/passcode/}).waitFor();
    assert(await q("button[data-language]").evaluateAll(buttons=>buttons.every(b=>b.type==="button")));
    await lang("#login","zh-CN");assert.equal(await q("#passcode").inputValue(),"test draft");
    assert.match(await q("#login").innerText(),/口令/);
    assert.match(await q("#login-form .error").innerText(),/口令/);
    await lang("#login","en");await q("#login-form button").click();
    await q("#login-form .error").filter({hasText:"Request failed (502)"}).waitFor();
    await lang("#login","zh-CN");
    assert.match(await q("#login-form .error").innerText(),/请求失败（502）/);
    assert.equal(loginCount,2);
    signedIn=true;await p.reload();await show("#job-list li");
    assert.match(await q("#job-list .state").innerText(),/已完成/);
    await q("#new-text").fill(words);
    await q("#new-project").selectOption(project);
    await q("#new-form input[type=file]").setInputFiles({name:"学习.txt",mimeType:"text/plain",buffer:Buffer.from("hello")});
    await q("#new-form .picked small").filter({hasText:"5 B"}).waitFor();
    await q('[data-tab=settings]').click();await show("#settings");
    await lang("#settings","en");await p.waitForTimeout(150);
    await clean("#settings",["中文"]);await capture("settings");
    await q('[data-tab=jobs]').click();await show("#job-list li");
    assert.equal(await q("#new-text").inputValue(),words);assert.equal(await q("#new-project").inputValue(),project);
    assert.equal(await q("#job-list strong").innerText(),words);
    assert.match(await q("#new-form .picked button").innerText(),/Remove/);
    await clean("#jobs",[project,words,"学习.txt"]);await capture("tasks");
    const openJob = async id => {
      // Two jobs share a form. Wait for hashchange, not the previous job’s
      // still-visible form in the animation frame before navigation.
      await p.evaluate(id=>new Promise(resolve=>{
        const url="#/job/"+id;
        if (location.hash===url) return resolve();
        addEventListener("hashchange",()=>resolve(),{once:true});
        location.hash=url;
      }),id);
      await show("#reply-form");
    };
    const returnTo = () => openJob(job.id);
    await returnTo();
    await q("#reply-text").fill(words);
    await q("#reply-form input[type=file]").setInputFiles([
      {name:"draft.txt",mimeType:"text/plain",buffer:Buffer.from("hello")},
      {name:"long.txt",mimeType:"text/plain",buffer:Buffer.from("123456")}
    ]);
    const failedUpload = q("#reply-form .picked small.error");
    await failedUpload.filter({hasText:"MB"}).waitFor();
    assert.match(await failedUpload.innerText(),/too big/);
    await q('[data-tab=settings]').click();await lang("#settings","zh-CN");
    await returnTo();
    assert.equal(await q("#reply-text").inputValue(),words);
    assert.equal(await q("#reply-form .picked button").count(),2);
    assert.match(await failedUpload.innerText(),/太大/);
    await q('[data-tab=settings]').click();await lang("#settings","en");
    await returnTo();
    assert.match(await failedUpload.innerText(),/too big/);
    await q('[data-tab=settings]').click();
    await p.evaluate(()=>location.hash="#/job/different");
    await show("#reply-form");
    assert.equal(await q("#reply-form .picked button").count(),0);
    assert.equal(await q("#reply-text").inputValue(),"");
    // A task can finish posting while Settings or a different task is open.
    // Only this intercepted fixture accepts writes. No live CLI is contacted.
    const draftB = "Do not lose this draft — 保留";
    const file = name => q("#reply-form input[type=file]").setInputFiles({name,mimeType:"text/plain",buffer:Buffer.from("hello")});
    const sendButton = q("#reply-form .primary");
    const startReply = async () => {
      const match = req=>req.url().endsWith("/api/jobs/"+job.id+"/reply");
      const started = p.waitForRequest(match);
      const finished = p.waitForEvent("requestfinished",{predicate:match});
      await sendButton.click();
      const req = await started;
      for(let i=0;!pending.length && i<150;i++) await p.waitForTimeout(10);
      assert.equal(req.postDataJSON().text, words);
      assert.equal(pending.length,1,"exactly one request in flight");
      const release = pending.shift();
      return async status => {
        await release(status);
        await finished;
        await p.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))));
      };
    };
    const otherJob = () => openJob("different");
    await returnTo();
    await file("first.txt");
    await q("#reply-form .picked small").filter({hasText:"5 B"}).waitFor();
    const fail = await startReply();
    await q("#reply-form .picked button").click();
    assert(await sendButton.isDisabled(),"removing a file must not unlock an in-flight send");
    assert(await q("#send-now").isDisabled(),"both submission paths must be blocked");
    await q('[data-tab=settings]').click();await lang("#settings","zh-CN");await otherJob();
    await q("#reply-text").fill(draftB);
    await fail(409);
    await q("#reply-form .primary:enabled").waitFor();
    assert.equal(await q("#reply-form > .error").textContent(),"");
    assert.equal(await q("#reply-text").inputValue(),draftB);
    await returnTo();
    assert.equal(await q("#reply-text").inputValue(),words);
    const success = await startReply();
    await q('[data-tab=settings]').click();await lang("#settings","en");await otherJob();
    await file("different.txt");
    await q("#reply-form .picked small").filter({hasText:"5 B"}).waitFor();
    await success(200);
    await p.waitForFunction(id=>!localStorage.getItem("workbench-mobile-draft-job-"+id),job.id);
    await q("#reply-form .primary:enabled").waitFor();
    assert.equal(await q("#reply-text").inputValue(),draftB);
    assert.match(await q("#reply-form .picked").innerText(),/different\.txt/);
    await returnTo();
    assert.equal(await q("#reply-text").inputValue(),"");
    await otherJob();
    assert.equal(await q("#reply-text").inputValue(),draftB);
    await returnTo();
    await q("#reply-text").fill(words);
    await file("original.txt");
    await q("#reply-form .picked small").filter({hasText:"5 B"}).waitFor();
    const sent = await startReply();
    await q("#reply-text").fill("next draft");
    await file("next.txt");
    await q("#reply-form .picked small").nth(1).filter({hasText:"5 B"}).waitFor();
    assert(await sendButton.isDisabled(),"another upload must not allow a duplicate send");
    await sent(200);
    await q("#reply-form .primary:enabled").waitFor();
    assert.equal(await q("#reply-text").inputValue(),"next draft");
    assert.equal(await q("#reply-form .picked li").count(),1);
    assert.match(await q("#reply-form .picked").innerText(),/next\.txt/);
    assert.equal(pending.length,0);
    await q('[data-tab=jobs]').click();await show("#jobs");
    if (await q("#pc-list").count()) {
      await q("#machine-summary").click();await show("#machine-panel");
      await q("#machine-panel").filter({hasText:"Ethernet"}).waitFor();
      await clean("#machine-panel");
      assert(!/Questions left/.test(await q("#machine-panel").innerText()));
      await capture("status");await q("#machine-close").click();
      await q('[data-tab=pc]').click();await show("#pc");await clean("#pc");await capture("projects");
      await q("#pc-new").click();await show("#pc-create");await q("#pc-provider button").first().waitFor();
      await clean("#pc-create",[project]);await capture("create");await q("#pc-close").click();
      await p.evaluate(k=>location.hash="#/desk/"+k,key);await show("#desk-terminal");
      await clean("#desk",[project,words]);await capture("desk");await q("#desk-terminal").click();await show("#pad-answer");
      assert.match(await q("#pad-answer").innerText(),/question/i);
      assert((await q("#pad-screen").innerText()).includes(words));
      await clean("#tool-content",[words]);await capture("terminal");
      await p.keyboard.press("Escape");
      await p.evaluate(()=>location.hash="#/settings");await show("#settings");
    }
    await q('[data-tab=learn]').click();await show("#lesson-list li");
    await clean("#learn",[project]);await capture("learn");
    await q("#learn-project").selectOption(project);
    await q("#learn-form button").click();
    await q("#learn-form .error").filter({hasText:/PC session.*test01/}).waitFor();
    await q('[data-tab=settings]').click();await lang("#settings","zh-CN");await capture("chinese");
    assert.match(await q("#new-form .picked button").textContent(),/移除/);
    assert.match(await q("#learn-form .error").textContent(),/同一项目.*test01/);
    assert.equal(await q("#learn-form button").textContent(),"打开项目");
    await lang("#settings","en");
    assert.match(await q("#learn-form .error").textContent(),/PC session.*test01/);
    await lang("#settings","zh-CN");
    await p.reload();await show("#settings");
    assert.equal(await q("html").getAttribute("lang"),"zh-CN");
    assert.match(await q("#settings").innerText(),/退出登录|立即锁定/);
    await q('[data-tab=jobs]').click();await show("#job-list li");assert.equal(await q("#job-list strong").innerText(),words);
    assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
    console.log("PASS",engine,"English, Chinese, reload, drafts, attachments, errors, delayed replies, no unintended sends");
  } catch (e) {
    await capture("failure");
    console.error(errors, await q("body").innerText().then(t=>t.slice(0,550)));
    throw e;
  } finally { await ctx.close(); }
}
(async()=>{
  const browser=await playwright[engine].launch({headless:true,executablePath:process.env.WB_BROWSER});
  try{await test(browser)}finally{await browser.close()}
})().catch(err=>{ console.error(err);process.exitCode=1; });
