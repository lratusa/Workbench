//! Out-of-process, read-only prompt verifier. Never attach to an arbitrary old CLI.
//! The host performs all input via its own pipe. Only a small state is returned.
use std::{io::Read,ptr::null_mut};
use windows_sys::Win32::{Foundation::*,Storage::FileSystem::*,System::{Console::*,Threading::GetCurrentProcessId}};
use crate::pty::wide;
#[derive(Clone,Debug)]
pub struct Page {pub x:usize,pub y:usize,pub width:usize,pub rows:Vec<String>,pub mode:u32,pub alone:bool,pub pending:bool,pub first:[u16;5]}
struct Console;
impl Drop for Console{fn drop(&mut self){unsafe{FreeConsole();}}}
struct Io(HANDLE);
impl Io {
    unsafe fn open(name:&str)->Option<Self>{
        let h=CreateFileW(wide(name).as_ptr(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_WRITE,
            null_mut(),OPEN_EXISTING,0,null_mut());
        (h!=INVALID_HANDLE_VALUE).then_some(Self(h))
    }
}
impl Drop for Io{fn drop(&mut self){unsafe{CloseHandle(self.0);}}}
impl Page{
    pub fn read(pid:u32)->Option<Self>{
        unsafe{
            FreeConsole();
            if AttachConsole(pid)==0{return None;}
            let _c=Console;
            let mut members=[0u32;64];
            let count=GetConsoleProcessList(members.as_mut_ptr(),64) as usize;
            if !(2..=64).contains(&count) || !members[..count].contains(&pid){return None;}
            let alone=members[..count].iter().all(|&p|p==pid || p==GetCurrentProcessId());
            let input=Io::open("CONIN$")?;
            let output=Io::open("CONOUT$")?;
            let (mut mode,mut queued)=(0,0);
            if GetConsoleMode(input.0,&mut mode)==0 || GetNumberOfConsoleInputEvents(input.0,&mut queued)==0{return None;}
            let mut info=CONSOLE_SCREEN_BUFFER_INFO::default();
            if GetConsoleScreenBufferInfo(output.0,&mut info)==0{return None;}
            let (w,h)=(info.dwSize.X,info.dwSize.Y);
            let (x,y)=(info.dwCursorPosition.X,info.dwCursorPosition.Y);
            if !(20..=600).contains(&w)||!(6..=300).contains(&h)||x<0||y<0||x>=w||y>=h{return None;}
            let mut rect=SMALL_RECT{Left:0,Top:0,Right:w-1,Bottom:h-1};
            let mut cells=vec![CHAR_INFO::default();w as usize*h as usize];
            if ReadConsoleOutputW(output.0,cells.as_mut_ptr(),info.dwSize,COORD::default(),&mut rect)==0
                || rect.Right!=w-1 || rect.Bottom!=h-1{return None;}
            let rows=cells.chunks_exact(w as usize).map(|row|{
                let words=row.iter().filter(|c|c.Attributes&0x200==0)
                    .map(|c|match c.Char.UnicodeChar{0=>32,c=>c}).collect::<Vec<_>>();
                String::from_utf16_lossy(&words).trim_end().to_string()
            }).collect();
            let first=std::array::from_fn(|n|cells[y as usize*w as usize+n].Attributes&0xff);
            let mut events=[INPUT_RECORD::default();16]; let mut n=0;
            let pending=queued>0 && (queued>16 || PeekConsoleInputW(input.0,events.as_mut_ptr(),16,&mut n)==0 ||
                 events[..n as usize].iter().any(|r|r.EventType==KEY_EVENT as u16 && r.Event.KeyEvent.bKeyDown!=0));
            let mut selection=CONSOLE_SELECTION_INFO::default();
            let selected=GetConsoleSelectionInfo(&mut selection)!=0 && selection.dwFlags&CONSOLE_SELECTION_NOT_EMPTY!=0;
            Some(Page{x:x as usize,y:y as usize,width:w as usize,rows,mode,alone,pending:pending||selected,first})
        }
    }
    #[cfg(debug_assertions)]
    pub fn sketch(&self)->String{
        let f=self.rows[self.y.saturating_sub(2)..].join(" ").to_lowercase();
        let words=["auto mode","shift+tab","? for","esc to","confirm","submit","accept","claude","gemini",
                   "ask codex","kimi","shortcuts","enter","trust","permission","type a","folder","authorize","login",
                   "ask anything","message","↑","/model","tab to","for agents","ctrl+","continue","try ","type ","ask ","prompt","queue","press","gpt-","∞","persistent","send","session","help","model","accept","approve"];
        let placeholder=self.rows[self.y].trim();
        let hint=placeholder.chars().count();
        let lines=self.rows.iter().enumerate().skip(self.y.saturating_sub(3)).take(9).map(|(n,s)|{
            let st=s.trim();
            format!("{n}/{}:{}:{}",s.len()-s.trim_start().len(),st.chars().next().filter(|c|!c.is_alphanumeric()).unwrap_or('_'),st.chars().count())
        }).collect::<Vec<_>>();
        format!("{}x{} {},{} {:x} alone={} pending={} {:?} {:?} {:?} {:?}",self.width,self.rows.len(),self.x,self.y,self.mode,self.alone,self.pending,self.first,hint,lines,words.iter().filter(|s|f.contains(**s)).collect::<Vec<_>>())
    }
}

pub fn inspect(pid:u32,agent:&str){
    let mut expect=String::new();
    let _=std::io::stdin().take(4096).read_to_string(&mut expect);
    let Some(page)=Page::read(pid) else{print!("unavailable");return;};
    #[cfg(debug_assertions)]
    if agent=="sketch"{print!("{}",page.sketch());return;}
    let state=page.check(agent,&expect);
    if state=="ready"{
        let sample=page.rows[page.y].trim().chars().count()>1 && matches!(agent,"claude"|"codex");
        let code=if sample{"hint"}else{"ready"};
        print!("{code}/{}/{:016x}",page.width.saturating_sub(10),page.frame());
    }
    else if state=="echo"{print!("echo/{:016x}",page.frame());}
    else{print!("{state}");}
}
impl Page {
    pub fn frame(&self)->u64{
        // Local equality of the two screens, excluding the prompt and its changing shortcut hints.
        use std::hash::{DefaultHasher,Hash,Hasher};
        let mut hash=DefaultHasher::new();
        (self.width,self.rows.len(),self.y,self.mode,&self.rows[..self.y],
         &self.rows[self.y+1],self.first[0],self.first[1]).hash(&mut hash);
        hash.finish()
    }
    pub fn check(&self,agent:&str,expected:&str)->&'static str{
        if !self.alone || self.pending {return "occupied";}
        let (y,x)=(self.y,self.x);
        if self.width<44 || y==0 || y+2>=self.rows.len(){return "wait";}
        let top=&self.rows[y-1];
        let current=&self.rows[y];
        let bottom=&self.rows[y+1];
        let footer=self.rows[y+2..].join(" ").to_lowercase();
        let near=self.rows[y.saturating_sub(6)..y].join(" ").to_lowercase();
        let tail=self.rows[y+2..].iter().filter(|s|!s.is_empty()).count();
        if self.rows[(y+4).min(self.rows.len())..].iter().any(|s|!s.is_empty()) || tail==0{return "wait";}
        let boundary=|s:&str|s.chars().filter(|c|*c=='─').count()>=self.width.saturating_sub(8);
        let any=|hay:&str,keys:&[&str]| keys.iter().any(|s|hay.contains(s));
        if any(&footer,&["esc to","interrupt","cancel","approve","reject","allow once","continue?","confirm",
            "waiting for","type yes","accept changes","press enter","queued","busy","processing","running…"])
            || any(&near,&["esc to","ctrl+c to","interrupt","allow once","approve?","permission required",
                "would you like to proceed","yes, allow","working…","working...","enter to confirm",
                "do you trust","approve this","press enter to","waiting for approval","确认操作","允许执行"]){return "busy";}
        let rule=boundary(top)&&boundary(bottom);
        let uniform=self.first.iter().all(|a|*a==7);
        let (offset,line,empty)=match agent{
            "claude" if self.mode==0x208 && rule && uniform && current.starts_with('❯')
                && any(&footer,&["auto mode","shift+tab","? for shortcuts","plan mode","accept edits"])=>{
                let inner=current.trim_start_matches('❯').trim();
                (2,inner,inner.is_empty() || (inner.starts_with("Try \"") && inner.ends_with('"')) || (inner.starts_with("Try “") && inner.ends_with('”')))
            }
            "codex" if self.mode==0x298 && self.first==[15,7,7,7,7] && current.starts_with('›') && rule &&
                (any(&footer,&["? for shortcuts","for agents","context left","/ for commands"]) ||
                    (!expected.is_empty() && ((footer.contains("tab to queue") && footer.contains("message")) ||
                        (self.rows[y+2].trim_start().to_lowercase().starts_with("gpt-") && tail<=2 &&
                            self.rows.get(y+3).is_none_or(|s|s.is_empty()||s.trim_start().starts_with('∞'))))))=>{
                let inner=current.trim_start_matches('›').trim();
                (2,inner,inner.is_empty() || inner=="Ask Codex to do anything")
            }
            "gemini" if self.mode==0x288 && uniform && rule && current.starts_with('>') &&
                tail==1 && footer.contains("gemini") && (!expected.is_empty() || footer.contains("? for shortcuts"))=>{
                let inner=current.trim_start_matches('>').trim();
                (2,inner,inner.is_empty())
            }
            "kimi" if self.mode==0x208 && uniform && rule && top.trim_start().starts_with('╭')
                && bottom.trim_start().starts_with('╰') && current.starts_with(" │ > ") && current.ends_with('│')
                && any(&footer,&["ask ","model","/help","shortcuts"])=>{
                let inner=current.trim().strip_prefix("│ > ").and_then(|s|s.strip_suffix('│')).unwrap_or("-").trim();
                (5,inner,inner.is_empty())
            }
            _=>return "wait"
        };
        if expected.is_empty(){
            if x==offset && empty{"ready"}else{"draft"}
        }else if line==expected && x==offset+crate::bridge::columns(expected) {"echo"}else{"changed"}
    }
}
