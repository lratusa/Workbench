//! A mobile message has two distinct stages. Local keyboard activity cancels
//! a submission. Never delete user input, replay a draft or combine paste+Enter.
use std::{collections::VecDeque,fs::File,io::Write,thread,time::Duration,
    sync::{Arc,Mutex,atomic::{AtomicU64,AtomicBool,AtomicU32,Ordering::SeqCst}}};
use serde_json::{json,Value};
use windows_sys::Win32::System::SystemInformation::GetTickCount64;
use crate::{pty,guard};
pub fn tick()->u64{unsafe{GetTickCount64()}}
pub struct Activity{pub serial:AtomicU64,changed:AtomicU64}
impl Activity{
    pub fn new()->Self{Self{serial:0.into(),changed:tick().into()}}
    pub fn event(&self){self.serial.fetch_add(1,SeqCst);self.changed.store(tick(),SeqCst);}
    pub fn quiet(&self,ms:u64)->bool{tick().saturating_sub(self.changed.load(SeqCst))>=ms}
}
pub struct Session{
    pub agent:String,pub known:AtomicBool,pub child:pty::Child,pub typing:Arc<AtomicBool>,
    pub input:Activity,pub output:Arc<Activity>,pipe:Mutex<File>,
    tickets:Mutex<VecDeque<String>>,cooldown:AtomicU64,package:crate::Package,edited:AtomicU32,
}
fn safe(s:&str)->bool{
    let bad=|c:char|c.is_control() || matches!(c,'\u{ad}'|'\u{61c}'|'\u{200b}'..='\u{200f}'|'\u{2028}'..='\u{202e}'|'\u{2060}'..='\u{206f}'|'\u{feff}'|'\u{fffd}');
    !s.is_empty() && s.len()<=2048 && s==s.trim() && !s.contains(bad) &&
    !s.starts_with(['/','!','@','#','?','\\',':','>','\u{60}','-','+','&','$','<','|']) &&
    !matches!(s.to_ascii_lowercase().as_str(),"y"|"n"|"yes"|"no"|"ok"|"1"|"2"|"3"|"4"|"确认"|"同意"|"批准"|"允许"|"拒绝")
}
pub fn columns(s:&str)->usize{s.chars().map(|c|if c.is_ascii(){1}else{2}).sum()}
// Only remember the count of editing characters, never their text. Cursor
// movement makes that count ambiguous until an explicit reset by the PC.
fn edit_count(mut n:u32,bytes:&[u8])->u32{
    if bytes.starts_with(b"\x1b[") && !bytes.starts_with(b"\x1b[200~"){
        if n>0 && matches!(bytes.last(),Some(b'H'|b'F'|b'C'|b'D'|b'A'|b'B'|b'~')){return u32::MAX;}
        return n;
    }
    let data=bytes.strip_prefix(b"\x1b[200~").unwrap_or(bytes);
    let data=data.strip_suffix(b"\x1b[201~").unwrap_or(data);
    if let Ok(text)=std::str::from_utf8(data){
        for c in text.chars(){
            match c{
                '\r'|'\u{3}'|'\u{15}'=>n=0,
                '\u{8}'|'\u{7f}' if n!=u32::MAX=>n=n.saturating_sub(1),
                '\u{1}'|'\u{2}' if n>0=>n=u32::MAX,
                _ if !c.is_control()=>n=n.saturating_add(1),
                _=>{}
            }
        }
    }else{return u32::MAX;}
    n
}
impl Session{
    pub fn new(agent:String,known:bool,child:pty::Child,pipe:File,output:Arc<Activity>,package:crate::Package)->Self{
        Self{agent,known:known.into(),child,typing:Arc::new(false.into()),pipe:Mutex::new(pipe),input:Activity::new(),output,tickets:Mutex::new(VecDeque::new()),cooldown:0.into(),package,edited:0.into()}
    }
    pub fn local(&self,bytes:&[u8])->bool{
        self.input.event();
        // A local draft moved to Home can look exactly like a placeholder.
        // Never retain a copy of any keystroke or try to erase the draft.
        self.edited.store(edit_count(self.edited.load(SeqCst),bytes),SeqCst);
        self.pipe.lock().is_ok_and(|mut p|self.child.alive() && p.write_all(bytes).is_ok())
    }
    fn supported(&self)->bool{
        if self.known.load(SeqCst) && self.package.iter().all(|(path,n,when)|
            path.metadata().is_ok_and(|info|info.len()==*n && info.modified().ok()==Some(*when))){return true;}
        self.known.store(false,SeqCst);
        false
    }
    fn inspect(&self,expected:&str)->String{
        if !self.supported(){return "version".into();}
        if !self.child.alive(){return "closed".into();}
        if !self.input.quiet(550) || self.typing.load(SeqCst) || pty::keyboard_pending() || tick()<self.cooldown.load(SeqCst){return "occupied".into();}
        let snapshot=guard(self.child.pid,&self.agent,expected).unwrap_or_else(|_|"unavailable".into());
        if let Some(mark)=snapshot.strip_prefix("hint/"){
            if self.edited.load(SeqCst)!=0 {return "draft".into();}
            return format!("ready/{mark}");
        }
        snapshot
    }
    fn unchanged(&self,epoch:u64,display:u64,due:u64)->bool{
        tick()<due && self.child.alive() && !pty::keyboard_pending() && !self.typing.load(SeqCst) &&
            self.input.serial.load(SeqCst)==epoch && self.output.serial.load(SeqCst)==display
    }
    fn send(&self,req:&Value,text:&str,epoch:u64)->&'static str{
        if !self.supported() || !safe(text){return "invalid";}
        let due=req["expires"].as_u64().unwrap_or(0);
        let id=req["ticket"].as_str().unwrap_or("");
        if !(16..=64).contains(&id.len()) || !id.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'_'||b==b'-')
            || req["epoch"]!=epoch || due<=tick() || due>tick()+9000{return "changed";}
        if !self.output.quiet(150){return "busy";}
        let Ok(mut used)=self.tickets.lock() else{return "occupied";};
        if used.iter().any(|k|k==id){return "duplicate";}
        let page=self.output.serial.load(SeqCst);
        let mut frame=String::new();
        for pass in 0..2 {
            let check=self.inspect("");
            let Some(raw)=check.strip_prefix("ready/")else{return "occupied";};
            let Some((width,mark))=raw.split_once('/') else{return "occupied";};
            if pass==0 {frame=mark.to_string();}
            else if mark!=frame {return "changed";}
            if columns(text)>width.parse::<usize>().unwrap_or(0){return "too_long";}
            if !self.unchanged(epoch,page,due){return "changed";}
            if pass==0{thread::sleep(Duration::from_millis(95));}
        }
        let payload=format!("\x1b[200~{text}\x1b[201~");
        {
            let Ok(mut pipe)=self.pipe.try_lock()else{return "occupied";};
            if !self.unchanged(epoch,page,due){return "changed";}
            if used.len()>=128{used.pop_front();}
            used.push_back(id.into());
            if pipe.write_all(payload.as_bytes()).is_err(){return "unknown";}
        }
        let expected=format!("echo/{frame}");
        let mut first=None;
        for _ in 0..12{
            thread::sleep(Duration::from_millis(75));
            if self.input.serial.load(SeqCst)!=epoch || !self.child.alive() || tick()>=due{return "draft";}
            let stamp=self.output.serial.load(SeqCst);
            let observed=self.inspect(text);
            #[cfg(debug_assertions)]
            if let Some(folder)=std::env::var_os("WB_FIXTURE_HOME"){
                let _=std::fs::write(std::path::Path::new(&folder).join("state"),
                    format!("{} same_frame={} quiet={} unchanged={}",observed.split('/').next().unwrap_or(""),observed==expected,self.output.quiet(80),self.unchanged(epoch,stamp,due)));
            }
            if observed!=expected || !self.unchanged(epoch,stamp,due){first=None;continue;}
            if first==Some(stamp) && self.output.quiet(80){
                let Ok(mut pipe)=self.pipe.try_lock()else{return "draft";};
                if !self.unchanged(epoch,stamp,due){return "draft";}
                #[cfg(debug_assertions)]
                if let Some(folder)=std::env::var_os("WB_FIXTURE_HOME"){
                    if std::env::var_os("WB_FIXTURE_DRAFT_ONLY").is_some(){
                        let _=std::fs::write(std::path::Path::new(&folder).join("echo-verified"),b"OK");
                        return "draft";
                    }
                }
                self.cooldown.store(tick()+1500,SeqCst);
                self.input.event();
                return if pipe.write_all(b"\r").is_ok(){"submitted"}else{"unknown"};
            }
            first=Some(stamp);
        }
        "draft"
    }
    pub fn handle(&self,req:&Value)->Value{
        let epoch=self.input.serial.load(SeqCst);
        match req["op"].as_str(){
            Some("check")=>{
                let result=self.inspect("");
                let (status,width)=result.split_once('/').unwrap_or((&result,"0"));
                let max=width.split('/').next().unwrap_or("").parse::<usize>().unwrap_or(0);
                let code=if self.input.serial.load(SeqCst)!=epoch || (status=="ready" && !self.output.quiet(150)){"occupied"}else{status};
                json!({"state":code,"epoch":epoch,"capacity":max})
            }
            Some("send")=>json!({"state":self.send(req,req["text"].as_str().unwrap_or(""),epoch)}),
            _=>json!({"state":"invalid"})
        }
    }
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn local_input_recovery(){
        let mut n=edit_count(0,"中a".as_bytes());
        assert_eq!(n,2);
        n=edit_count(n,b"\x7f");
        assert_eq!(n,1);
        assert_eq!(edit_count(n,b"\x08"),0);
        assert_eq!(edit_count(0,b"\x7f"),0);
        assert_eq!(edit_count(0,b"abc\x7f\x7f\x7f"),0);
        let moved=edit_count(n,b"\x1b[H");
        assert_ne!(edit_count(moved,b"\x7f"),0);
        assert_eq!(edit_count(moved,b"\r"),0);
    }
    #[test]fn safe_chat_only(){
        for s in ["/exit","!dir","y","no","1","确认","x\ny","x\r"," \t","\u{1b}[A","hidden\u{202e}x","@src","hello\u{85}","?","/approve"]{assert!(!safe(s),"{s}");}
        for s in ["请检查刚才的测试","Review the diff in src/","先读一下 README.md"]{assert!(safe(s));}
        assert_eq!(columns("测试 AB"),7);
    }
}
