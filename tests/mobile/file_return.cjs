/* Isolated iPhone/desktop regression test. Run with Playwright on NODE_PATH:
   node tests/mobile/file_return.cjs [desktop|ipad|ipad-desktop|unsupported|lock|job|history|slow|offline|large|auth|quick|layout|switch|loading|media|late|range|replaced]
   Uses intercepted fixtures and a loopback-only desktop download. No account or real share target. */
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const { webkit, chromium } = require(process.env.WORKBENCH_PLAYWRIGHT || "playwright");
const dir = process.env.WB_STATIC || path.resolve(__dirname, "../../workbench/static");
const index = fs.readFileSync(path.join(dir, "index.html"), "utf8");
const prefix = index.includes('"/mobile/app.js"') ? "/mobile/" : "/";
const icon = fs.readFileSync(path.join(dir, "icon.png"));
const scenario = process.argv[2] || "iphone", desktop = scenario === "desktop";
const key = "job-123456789abc", name = (scenario==="layout"?"很长的图片名".repeat(10):"")+"项目 示意图 #1.png", job = {
  id:key.slice(4), title:"文件测试", agent:"codex", project:"demo", state:"done", updated:42, turns:[],
  files:[{name:"图表/"+name, view:"image", time:42, size:icon.length}, {name:"数据.zip", size:3, time:42}]
};
if(scenario==="media")job.files.push({name:"视频.mp4",view:"video",time:42,size:317});
const file = {name,size:icon.length,image:true};
const session = {
  key, agent:"codex", project:"demo", title:"文件测试", type:"job", job_id:job.id,
  version:"test", turns:1, turn:1, status:"running", can_files:true, can_send:true,
  active:true, related:[], items:[{id:"m",kind:"chat",who:"assistant",text:"看看示意图。"}],
  pictures:[{...file,id:"photo1",picture:true,event:"m"}],
  shared_files:[{...file,id:"upload1",bundle:"0123456789abcdef"},{name:"数据.zip",size:scenario==="large"?500*1024*1024:3,id:"zip1",bundle:"0123456789abcdef"}]
};
const downloadPath=prefix+"api/pc/"+key+"/pictures/photo1";
async function exercise(browser,origin) {
  const root=origin+prefix;
  const apple = scenario.startsWith("ipad") ? "Macintosh; Intel Mac OS X 10_15" : "iPhone; CPU iPhone OS 18_0 like Mac OS X";
  const suffix = scenario==="ipad-desktop" ? "Safari/605.1.15" : "Mobile/15E148 Safari/604.1";
  const context = await browser.newContext({serviceWorkers:"block", locale:"zh-CN",
    viewport:desktop?{width:1100,height:800}:{width:390,height:844},hasTouch:!desktop, isMobile:!desktop,
    ...desktop?{}:{userAgent:"Mozilla/5.0 ("+apple+") AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 "+suffix}});
  // This suite checks the Chinese controls. The language suite covers a fresh English install.
  await context.addInitScript(()=>localStorage.setItem("workbench-language","zh-CN"));
  const errors = [], escaped = [], downloads = [], requests = [];
  let locked=false, release, delayShare=false, delayPhoto=false, failImage=false;
  await context.route("**/*", async route=>{
    const request=route.request(), url=new URL(request.url()), filePath=url.pathname.replace(/^\/(?:mobile\/)?/,"");
    const json=body=>route.fulfill({json:body});
    if (url.origin===origin && /^api\/(passkeys|login\/passkey)\/options$/.test(filePath)) return json({});
    if (url.origin!==origin || request.method()!=="GET") {
      errors.push(request.method()+" "+url.pathname);return route.abort();
    }
    if (desktop && url.pathname===downloadPath && !url.search) return route.continue();
    if (!filePath) return route.fulfill({contentType:"text/html; charset=utf-8",body:index});
    if (/^[\w.-]+\.(js|css|json|txt|html|png|svg)$/.test(filePath)) return route.fulfill({path:path.join(dir,filePath)});
    if (filePath==="api/projects") return json([{name:"demo"}]);
    if (filePath==="api/pc/"+key) return locked?route.fulfill({status:401,json:{}}):json(session);
    if (filePath==="api/jobs/"+job.id) return json(job);
    if (filePath==="api/sessions") return json([]);
    if (/^api\/(?:pc|jobs)\/[^/]+\/(?:files|pictures|preview)\//.test(filePath)) {
      requests.push(url.href);
      if (request.isNavigationRequest()) escaped.push(url.pathname);
      if (scenario==="auth" && !url.search) return route.fulfill({status:401,json:{detail:"locked"}});
      if (failImage && !url.searchParams.has("thumb")) return route.abort();
      if (delayPhoto && url.searchParams.has("view")) await new Promise(resolve=>{release=resolve;});
      if (delayShare && !url.search) await new Promise(resolve=>{release=resolve;});
      const binary=/(?:zip1|\.zip)$/.test(filePath);
      return route.fulfill({body:binary?Buffer.from("zip"):icon, contentType:binary?"application/octet-stream":"image/png",
        headers:{"Cache-Control":"no-store","Content-Disposition":(url.search?"inline":"attachment")+"; filename*=utf-8''"+encodeURIComponent(binary?"数据.zip":name)}});
    }
    return json({});
  });
  const page = await context.newPage(), q=s=>page.locator(s);
  page.on("pageerror",err=>errors.push(err.message));
  page.on("popup",p=>escaped.push(p.url()));
  page.on("download",d=>downloads.push(d.suggestedFilename()));
  page.setDefaultTimeout(4500);
  if (!desktop) await page.addInitScript(which=>{
    if(which==="ipad-desktop"){
      Object.defineProperty(navigator,"maxTouchPoints",{value:5});
      Object.defineProperty(navigator,"platform",{value:"MacIntel"});
    } else if(which!=="ipad")Object.defineProperty(navigator,"standalone",{value:which!=="layout"});
    if(which==="history")history.back=()=>{};
    Object.defineProperty(navigator,"clipboard",{value:{writeText:async text=>{window.copied=text;}}});
    window.shared=[];
    Object.defineProperty(navigator,"canShare",{value:which==="unsupported"?undefined:({files})=>files.every(f=>f.type==="image/png")});
    Object.defineProperty(navigator,"share",{value:which==="unsupported"?undefined:async ({files})=>{
      window.shared.push(files.map(f=>({name:f.name,type:f.type,size:f.size})));
      if (window.retry) { window.retry=false; throw new DOMException("Tap again","NotAllowedError"); }
      throw new DOMException("Cancelled","AbortError");
    }});
  },scenario);
  const tap=sel=>desktop?q(sel).first().click():q(sel).first().tap();
  let entry = root+(scenario==="job"?"#/job/"+job.id:"#/desk/"+key);
  await page.goto(entry);
  const first=scenario==="job"?"#job-body .files li":"#desk-events .tool-file";
  await q(first).first().waitFor().catch(async e=>{
    console.error("Page errors",errors, (await q("body").innerText()).slice(0,300)); throw e;
  });
  if(!desktop){
    const platform=await page.evaluate(()=>[navigator.userAgent,navigator.platform,navigator.maxTouchPoints,navigator.standalone]);
    assert.equal(await q(first+" a[href]").count(),0,"Phone must not hand an attachment to another document "+JSON.stringify(platform));
  }
  if (scenario!=="job")await q("#desk-text").fill("未发送的草稿");
  const shot=async label=>{
    if(process.env.WB_QA_OUT){
      const file=path.join(process.env.WB_QA_OUT,label);
      await page.screenshot({path:file+".png"});
      const metrics=await page.evaluate(()=>{
        const m={innerWidth,innerHeight,vv:["offsetLeft","offsetTop","width","height","scale"].map(k=>visualViewport[k])};
        for(const id of ["html","body","#viewer","#viewer header","#viewer .sheets","#viewer .sheet"]){
          const el=document.querySelector(id);
          if(!el)continue;
          const {x,y,width,height}=el.getBoundingClientRect();
          m[id]=[x,y,width,height,el.scrollLeft,el.scrollTop,el.scrollWidth,el.scrollHeight];
        }
        return m;
      });
      fs.writeFileSync(file+".json",JSON.stringify(metrics));
    }
  };
  const header=async()=>{
    const rect=await q("#viewer header button").first().boundingBox();
    assert(rect && rect.y>=0 && rect.x>=0 && rect.width>=44 && rect.height>=44 && rect.y+rect.height<=page.viewportSize().height,
      "Unreachable Return button: "+JSON.stringify({rect,viewport:page.viewportSize()}));
    assert(await q("#viewer").evaluate(el=>el.scrollWidth<=el.clientWidth+1),"viewer overflow");
  };
  const open=async selector=>{
    await tap(selector+" img");
    await q("#viewer[open] img.sheet").first().waitFor();
    await page.waitForFunction(()=>document.querySelector("#viewer img")?.naturalWidth>0);
    assert.equal(page.url(),entry);
    assert.equal(await q("#viewer header strong").textContent(),name);
    assert.equal(await q("#viewer header button").first().isVisible(),true);
    await header();
    if(!desktop)assert.equal(await q("#viewer a[download]").count(),0);
  };
  const close=async()=>{
    await tap("#viewer header button");
    assert.equal(await q("#viewer[open]").count(),0);
    assert.equal(page.url(),entry);
    if(scenario!=="history")await page.waitForFunction(()=>!history.state?.wbFile);
  };
  await shot("before");
  await open(first);
  await shot("preview");
  await tap("#viewer img.sheet");
  await q("#viewer .large").waitFor();
  await header();
  await close();
  if (scenario!=="job")assert.equal(await q("#desk-text").inputValue(),"未发送的草稿");
  const share="#viewer header button:last-child";
  const action=scenario==="job"?first+" > button.act":first+" .file-save";
  const sent=async n=>{
    await page.waitForFunction(n=>window.shared.length===n,n);
    assert.deepEqual(await page.evaluate(()=>window.shared.at(-1)),[{name,type:"image/png",size:icon.length}]);
    assert.equal(await q("#viewer[open]").count(),1);
  };
  if (scenario==="loading") {
    await tap("#desk-files");
    delayPhoto=true;
    await tap("#tool-content .file-group .file-open");
    await q("#viewer img").waitFor({state:"attached"});
    await q("#viewer .sheets").getByText("加载中…",{exact:true}).waitFor({timeout:1200});
    await header();await close();
    assert(await q("#tool-sheet").isVisible());
    release();await page.waitForTimeout(120);
    assert.equal(await q("#viewer img").count(),0);
  } else if (scenario==="media") {
    await tap("#desk-files");
    await tap("#tool-sheet .file-open:has-text('视频.mp4')");
    await q("#viewer .sheets .error").waitFor();
    await header();await close();await tap("#tool-dismiss");
  } else if (scenario==="layout") {
    await page.setViewportSize({width:320,height:568});
    await page.evaluate(()=>{document.documentElement.style.fontSize="200%";});
    await open(first);
    await shot("large-font");
    const area=await q(share).boundingBox();
    assert(area && area.x>=0 && area.x+area.width<=321,"Save must fit the screen with large text");
    await page.setViewportSize({width:844,height:390});
    await shot("rotate");
    await tap("#viewer img.sheet");
    await shot("landscape");
    await header();await close();
    assert.equal(await q("#desk-text").inputValue(),"未发送的草稿");
  } else if (scenario==="switch") {
    delayShare=true;
    await tap(action);
    await q("#viewer[open] button:disabled").waitFor();
    await page.evaluate(()=>{location.hash="#/job/123456789abc";});
    await q("#job-body .files").waitFor();
    entry = root+"#/job/"+job.id;
    assert.equal(await q("#viewer[open]").count(),0);
    release();await page.waitForTimeout(100);
    assert.equal(await page.evaluate(()=>window.shared.length),0);
    await open("#job-body .files li");await close();
  } else if (scenario==="late") {
    // Simulate delayed WebKit history traversal after the close watchdog ran.
    for(const closeSecond of [false,true]){
      await open(first);
      await page.evaluate(()=>{
        window.traversals=0;
        window.ack=history.back.bind(history);
        history.back=()=>{window.traversals++};
      });
      await tap("#viewer header button");
      await page.waitForTimeout(410);
      await open(first);
      if(closeSecond)await tap("#viewer header button");
      assert.equal(await page.evaluate(()=>window.traversals),1,"Only one outstanding history traversal");
      await page.evaluate(()=>new Promise(resolve=>{
        addEventListener("popstate",()=>resolve(),{once:true});
        history.back=window.ack;
        history.back();
      }));
      assert.equal(await q("#viewer").isVisible(),!closeSecond,"Late back must not close the new preview");
      if(!closeSecond)await close();
      assert.equal(page.url(),entry);
      assert.equal(await q("#desk-text").inputValue(),"未发送的草稿");
    }
  } else if (scenario==="range") {
    const reads = await page.evaluate(async()=>{
      const {view}=await import("./viewer.js");
      let reads=0,cancelled=false;
      const original=window.fetch;
      window.fetch=(url,options)=>{
        if(!String(url).includes("large-log"))return original(url,options);
        const stream=new ReadableStream({
          pull(controller){
            if(reads>=38)return controller.close();
            reads++;controller.enqueue(new Uint8Array(100000).fill(65));
          },
          cancel(){cancelled=true;}
        });
        return Promise.resolve(new Response(stream,{status:200}));
      };
      try{
        view({name:"large-log.txt",size:500*1024*1024,url:"api/jobs/example/files/large-log",view:"text"});
        for(let i=0;i<60&&!document.querySelector("#viewer pre");i++)await new Promise(r=>setTimeout(r,35));
        return [reads,cancelled,document.querySelector("#viewer pre")?.textContent.length];
      }finally{window.fetch=original;}
    });
    assert.equal(reads[2],400000);
    assert(reads[1]&&reads[0]<=18,"Ignoring Range must not buffer the full file: "+JSON.stringify(reads));
    await q("#viewer .notice").waitFor();
    await close();
  } else if (scenario==="replaced") {
    delayShare=true;
    await page.evaluate(async()=>{
      const {shareButton}=await import("./share.js");
      const b=shareButton("group",[{name:"file.png",url:"api/jobs/demo/files/first.png",size:42}],()=>{});
      document.body.append(b);b.click();b.remove();
    });
    for(let i=0;i<30&&!release;i++)await page.waitForTimeout(35);
    assert(release);release();await page.waitForTimeout(330);
    assert.equal(await page.evaluate(()=>window.shared.length),0,"A stale file list must not open Share");
  } else if (scenario==="quick") {
    for(let i=0;i<3;i++){
      await open(first);
      await page.evaluate(()=>{
        document.querySelector("#viewer header button").click();
        document.querySelector("#desk-events .file-open").click();
      });
      await page.waitForTimeout(400);
      assert(await q("#viewer").isVisible(),"A delayed back action closed the next image");
      await close();
    }
    await open(first);
    await page.evaluate(()=>document.getElementById("viewer").close());
    await page.waitForFunction(()=>!history.state?.wbFile && !document.querySelector("#viewer img"));
  } else if(scenario==="auth"){
    await tap(action);
    await q("#login").waitFor({timeout:1600});
    assert.equal(await q("dialog[open]").count(),0);
  } else if(scenario==="large"){
    await tap("#desk-files");
    await tap("#tool-sheet .file-group .tool-file:nth-child(2) .file-save");
    await tap("#viewer .copy-download");
    assert.equal(await page.evaluate(()=>window.copied),root+"api/pc/"+key+"/files/zip1");
    assert(!requests.some(url=>url.includes("/files/zip1")));
    assert.equal(await q("#viewer a").count(),0);
    await close();
  } else if (desktop) {
    assert.equal(await q(action).first().getAttribute("download"),name);
    const [saved]=await Promise.all([page.waitForEvent("download"),tap(action)]).catch(err=>{
      console.error({requests,errors,escaped,downloads,page:page.url()});throw err;
    });
    assert.equal(saved.suggestedFilename(),name);
    assert.equal(await saved.failure(),null);
    assert.deepEqual(fs.readFileSync(await saved.path()),icon);
  } else if (scenario==="unsupported") {
    await tap(action);await q("#viewer[open] .save-hint").waitFor();
    assert.match(await q("#viewer .save-hint").textContent(),/长按/);
    await close();
  } else if (scenario==="lock" || scenario==="slow") {
    delayShare=true;
    await tap("#desk-files");await tap("#tool-sheet .file-save");
    await q("#viewer[open] button:disabled").waitFor();
    assert(release);
    if(scenario==="lock"){
      locked=true;
      await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
      await q("#login").waitFor();
      assert.equal(await q("dialog[open]").count(),0);
    }else{
      await close();
      await tap("#tool-dismiss");
      await open(first);
    }
    release();await page.waitForTimeout(120);
    assert.equal(await page.evaluate(()=>window.shared.length),0,"no late share");
    if(scenario==="slow")await close();
  } else if (scenario==="history") {
    for(let i=0;i<3;i++){await open(first);await close();}
    await page.evaluate(()=>{history.pushState=()=>{throw new DOMException("Unavailable","SecurityError");};});
    await open(first);await close();
  } else if (scenario==="offline") {
    failImage=true;
    await tap("#desk-files");
    await tap("#tool-sheet .file-group .file-save");
    await q("#viewer[open] > .error:not(:empty)").waitFor();
    await q("#viewer .sheets .error").waitFor();
    await header();await close();
    failImage=false;
    await tap("#tool-dismiss");
    await open(first);await close();
  } else {
    // The first tap may lose activation. Retry without fetching twice.
    await page.evaluate(()=>{window.retry=true;});
    await tap(action);await sent(1);
    await page.getByText("再点一次",{exact:true}).waitFor();
    const count=requests.length;
    await tap(share);await sent(2);assert.equal(requests.length,count);
    await close();
    if (scenario==="job") {
      assert(requests.some(url=>decodeURIComponent(url).includes("/files/图表/"+name)));
      await tap("#job-body .files li:last-child button.act");
      await q("#viewer > .error:not(:empty)").waitFor();
      assert.equal(await q("#viewer .sheets pre").count(),0);
      await q("#viewer .copy-download").waitFor();
      await close();
    } else {
      await tap("#desk-files");
      const sheet="#tool-sheet .tool-file";
      await q(sheet).nth(4).waitFor();
      assert.equal(await q(sheet+" a").count(),0);
      await shot("files");
      await open(sheet);
      await page.goBack();
      await q("#viewer").waitFor({state:"hidden"});
      assert(await q("#tool-sheet").isVisible());
      await tap("#tool-sheet .file-group .file-open strong");
      await q("#viewer[open] img.sheet").waitFor();
      assert.match(await q("#viewer img").getAttribute("src"),/\/files\/upload1\?view=1$/);
      await page.keyboard.press("Escape");await q("#viewer").waitFor({state:"hidden"});
      assert(await q("#tool-sheet").isVisible());
      await tap("#tool-sheet .tool-file:nth-of-type(1) .file-save");
      await sent(3);await close();
      await tap("#tool-dismiss");
      await page.setViewportSize({width:320,height:570});
      await open(first);await shot("small");await close();
      assert.equal(await q("#desk-text").inputValue(),"未发送的草稿");
    }
  }
  assert.deepEqual(escaped,[]);
  assert.deepEqual(downloads,desktop?[name]:[]);
  assert.deepEqual(errors,[]);
  console.log("PASS",scenario,"inline and close");
}
(async()=>{
  const browser=await (process.env.WB_ENGINE==="chromium"?chromium:webkit).launch({headless:true,executablePath:process.env.WB_BROWSER});
  let server;
  try {
    let origin="https://example.invalid";
    if(desktop){
      // Native download managers do not necessarily pass through context.route().
      server=require("node:http").createServer((req,res)=>{
        if(req.method!=="GET" || req.url!==downloadPath) return res.writeHead(404).end();
        res.writeHead(200,{"Content-Type":"image/png","Content-Length":icon.length,
          "Content-Disposition":"attachment; filename*=utf-8''"+encodeURIComponent(name)}).end(icon);
      });
      await new Promise((resolve,reject)=>server.once("error",reject).listen(0,"127.0.0.1",resolve));
      origin="http://127.0.0.1:"+server.address().port;
    }
    await exercise(browser,origin);
  } finally {server?.close();await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
