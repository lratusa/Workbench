// Isolated screens that may be loaded without the dashboard. No live services.
const fs = require("node:fs"), path = require("node:path"), assert = require("node:assert/strict");
const engine = process.env.WB_ENGINE || "webkit";
const playwright = require(process.env.WORKBENCH_PLAYWRIGHT || "playwright");
const dir = process.env.WB_STATIC || path.resolve(__dirname, "../../workbench/static");
const root = "https://test.invalid", folder = process.env.WB_LEARN || path.resolve(__dirname, "../../teach_me/web");
const vendor = path.join(__dirname, "../../teach_me/web/vendor");
const legacy = !fs.readFileSync(path.join(folder, "index.html"), "utf8").includes("/learn/web/");
const target = legacy ? root + ":8765" : root + "/learn";
const project = "Learn 试验", content = "项目保护 · Settings / 题目 / Write";
const state = {repo:{name:project,path:"example"},cards:[],events:[],sessions:[],messages:[],probes:[],busy:false,learn:{has_map:false}};
const noChinese = text => assert(!/\p{Script=Han}/u.test(text.replaceAll("中文","").replaceAll(project,"").replaceAll(content,"")),text);
// The choice is also copied to Cache Storage for the service worker. WebKit reports
// "Context is stopped" if a page is left mid-write. The next page repairs the copy.
const saved = (p, tag) => p.waitForFunction(async tag => {
  const copy = await (await caches.open("workbench-preferences")).match("/.workbench-language");
  return Boolean(copy) && await copy.text() === tag;
}, tag);
async function run(browser) {
  const ctx = await browser.newContext({serviceWorkers:"block",locale:"zh-CN",viewport:{width:360,height:780},isMobile:true,hasTouch:true});
  const errors=[], sent=[];
  await ctx.addInitScript(()=>{
    window.EventSource = class extends EventTarget {
      constructor(url){super();window.streamUrl=url;queueMicrotask(()=>this.dispatchEvent(new Event("ready")));}
    };
  });
  await ctx.route("**/*", route=>{
    const r=route.request(), u=new URL(r.url()), name=u.pathname.split("/").at(-1);
    if (u.hostname!=="test.invalid")return route.abort();
    if (u.pathname==="/_door/login")return route.fulfill({status:401,json:{detail:"That passcode is not right."}});
    if (r.method()!=="GET")sent.push([u.pathname,r.headers()["x-workbench-language"],r.postData()]);
    if (u.pathname.endsWith("/state"))return route.fulfill({json:state});
    if (u.pathname.endsWith("/ask"))return route.fulfill({status:409,json:{detail:"上一个问题还在回答"}});
    if (u.pathname.endsWith("/api/repos"))return route.fulfill({json:[]});
    if (r.url()===target+"/r/demo")return route.fulfill({path:path.join(folder,"index.html")});
    if (u.pathname.endsWith("manifest.json")||name==="heartbeat.txt")return route.fulfill({status:503,body:""});
    if(!/^[\w.-]+\.(js|css|html|png|svg)$/.test(name))return route.abort();
    const base=u.pathname.includes("/vendor/")?vendor:u.pathname.includes("/web/")?folder:dir;
    return route.fulfill({path:path.join(base,name)});
  });
  const p=await ctx.newPage(), q=sel=>p.locator(sel);
  p.setDefaultTimeout(9000);
  p.on("pageerror",e=>errors.push({message:e.message,stack:e.stack?.slice(0,340),page:p.url()}));
  const locale=async tag=>assert.equal(await q("html").getAttribute("lang"),tag);
  const capture=async n=>{if(process.env.WB_QA_OUT)await p.screenshot({path:path.join(process.env.WB_QA_OUT,n+".png")});};
  const checkWidth=async ()=>{
    const issues=await p.evaluate(()=>[...document.querySelectorAll("button:not([hidden]),header,.tabs,body")].filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+2).map(n=>[n.className,n.innerText.slice(0,50),n.clientWidth,n.scrollWidth]));
    assert.deepEqual(issues,[]);
  };
  try {
    await p.goto(root+"/offline.html");
    await locale("en");noChinese(await q("body").innerText());await capture("offline");
    await q("[data-language=zh-CN]").click();await locale("zh-CN");await saved(p,"zh-CN");
    assert.match(await q("h1").innerText(),/电脑|断开|连接/);
    if(fs.existsSync(path.join(dir,"gate.html"))){
      await p.goto(root+"/gate.html");await locale("zh-CN");
      await q("#passcode").fill("fixture");await q("#door button").click();
      await q("#door .error").filter({hasText:/口令/}).waitFor();await capture("gate");
      await q("[data-language=en]").click();assert.equal(await q("#passcode").inputValue(),"fixture");
      noChinese(await q("body").innerText());await q("[data-language=zh-CN]").click();await saved(p,"zh-CN");
    }
    // The same secure host may run Learn on a separate port.
    await p.goto(target+"/r/demo");await q(".live.on").waitFor({state:"attached"});await locale("zh-CN");
    assert.match(await q(".tabs").innerText(),/学习/);await capture("learn-zh");
    assert.match(await p.evaluate(()=>window.streamUrl),/\/stream\?language=zh-CN$/);
    await q(".tabs [data-k=learn]").click();assert.match(await q(".intro").innerText(),/地图/);
    await p.goto(root+"/offline.html");await q("[data-language=en]").click();await saved(p,"en");
    await p.goto(target+"/r/demo");await q(".live.on").waitFor({state:"attached"});await locale("en");
    assert.match(await q(".tabs").innerText(),/Learn/);await capture("learn-en");
    assert.match(await p.evaluate(()=>window.streamUrl),/\/stream\?language=en$/);
    for(const tab of ["learn","timeline","panel","chat"]){
      await q('.tabs [data-k="'+tab+'"]').click();
      noChinese(await q("body").innerText());
      await capture("learn-"+tab);
      for(const width of [320,360,430]){
        await p.setViewportSize({width,height:780});await p.waitForTimeout(60);
        await checkWidth();
      }
    }
    await q(".composer textarea").fill(content);await q(".composer button.primary").click();
    await q(".toast").waitFor();
    assert.match(await q(".toast").innerText(),/previous answer/i);
    assert.equal(await q(".composer textarea").inputValue(),content);
    assert.equal(sent.length,1);assert.equal(JSON.parse(sent[0][2]).text,content);
    assert.equal(sent[0][1],"en");
    assert.deepEqual(errors,[]);
    console.log("PASS",engine,"offline, sign-in, Learn, cross-port preference, narrow layouts, error and draft");
  } catch(e) {
    await capture("failure");
    console.error(errors, (await q("body").innerText()).slice(0,240));
    throw e;
  } finally { await ctx.close(); }
}
(async()=>{
  const browser=await playwright[engine].launch({headless:true,executablePath:process.env.WB_BROWSER});
  try{await run(browser)}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
