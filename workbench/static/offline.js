import { ui, onLanguageChange } from "./locale.js";
// Only this public marker can trigger a return to the page. A Wi-Fi sign-in
// portal returning 200 is not a response from the user's Workbench.
const title=document.querySelector("h1"),advice=document.getElementById("advice");
const again=document.getElementById("again"),hint=document.querySelector(".hint");
let pending=null;
function describe(){
  const offline=navigator.onLine===false;
  title.textContent=offline?ui("Your phone is offline", "手机已离线"):ui("Can’t reach the PC", "暂时连不上电脑");
  if(advice)advice.textContent=offline?ui("Check your phone’s Wi-Fi or mobile data connection.", "请检查手机的 Wi-Fi 或蜂窝网络。"):
    ui("Check that Tailscale is connected on your phone and that your PC is online with Workbench running.", "检查手机上的 Tailscale 是否已连接，再确认电脑已开机、能联网，工作台正在运行。");
  hint.textContent=offline?ui("Workbench will retry when your phone is online.", "手机联网后会自动重试。"):ui("Retrying every 5 seconds. You’ll return to Workbench as soon as it connects.", "每 5 秒重试一次，恢复连接后自动返回。");
}
async function check(manual=false){
  if(document.hidden||pending||(!manual&&navigator.onLine===false))return;
  const attempt=new AbortController();
  pending=attempt;
  again.disabled=true;
  const timer=setTimeout(()=>attempt.abort(),4000);
  try{
    const response=await fetch("heartbeat.txt",{cache:"no-store",signal:attempt.signal});
    if(response.ok&&(await response.text()).trim()==="wb-phone-1"&&
       !attempt.signal.aborted&&!document.hidden&&(manual||navigator.onLine!==false))location.reload();
  }catch{/* Wait until the next check. */}
  finally{
    clearTimeout(timer);
    if(pending===attempt){pending=null;again.disabled=false;}
  }
}
function changed(){
  describe();
  if(document.hidden||navigator.onLine===false){
    pending?.abort();pending=null;again.disabled=false;
  }else check();
}
again.addEventListener("click",()=>check(true));
document.addEventListener("visibilitychange",changed);
window.addEventListener("online",changed);
window.addEventListener("offline",changed);
describe();
setInterval(check,5000);

onLanguageChange(describe);
